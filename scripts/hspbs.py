"""HSP-BS のセーブ（.sav またはステート）から、球団・選手のデータを共通データモデルへ読み出す（WI-0005 / Phase B）。

    python -X utf8 -I scripts/hspbs.py <.sav または .fc0 等> [--team C] [--json 出力.json]

- 構造は scripts/hspbs_layout.json（ROM の版ごと）、文字表は scripts/hspbs_charset.json。読むだけで書き込みはしない。
- 入力の検査: 大きさ（.sav は 32768 バイト、ステートは FCSX で WRAM チャンクが 32768 バイト）、
  WRAM バンク 0 の署名（$62E0-$62E3 が ROM 00:$8085 と同じ "SONO"）。満たさなければ読まずに止める。
- 能力は、HSP-BS の内部の値（raw）と、BP00 と同じ記号への言い換え（grade 等）の両方を持つ。
  言い換えの根拠は、ROM 初期データ 12 球団の全選手で DIX-004（KEEF の BP00 変換データ）と一致したこと。
- 名前に表に無い文字コードがあれば {XX} のまま残し、警告に載せる。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import fc_name  # noqa: E402
import fcs  # noqa: E402

MODEL_VERSION = "hspbs-model/0.2"  # 0.2（2026-11-21、WI-0063）：順位表の自責点を u16 で読む（0.1 は 1 バイトで、256 以上を誤読）
SIGNATURE = b"SONO"


class DecodeError(Exception):
    pass


def load_layout(version: str = "PRG0") -> dict:
    layouts = json.loads((HERE / "hspbs_layout.json").read_text(encoding="utf-8"))
    if version not in layouts:
        raise DecodeError(f"この ROM の版（{version}）の構造定義はまだありません")
    return layouts[version]


def load_charset() -> tuple[dict[int, str], int]:
    """観測した文字に、派生・推定の文字を足した表。Import で書いた名前を Export で読み戻せるように 3 段すべて使う（確度は fc_name.py）。"""
    data = json.loads((HERE / "hspbs_charset.json").read_text(encoding="utf-8"))
    table = {int(k, 16): v for k, v in data["table"].items()}
    _, derived, inferred = fc_name.load_tables()
    for extra in (derived, inferred):
        for ch, code in extra.items():
            table.setdefault(code, ch)
    return table, int(data["pad"], 16)


def load_wram(path: pathlib.Path) -> tuple[bytes, dict]:
    raw = path.read_bytes()
    info = {"path": str(path), "size": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
    if raw[:4] == b"FCSX":
        _, body = fcs.load(path)
        wram = fcs.get(body, fcs.chunks(body), "WRAM")
        info["format"] = "fceux-state"
    elif len(raw) == 32768:
        wram = raw
        info["format"] = "battery-sav"
    else:
        raise DecodeError(f"形式が分かりません（{len(raw)} バイト）: {path}")
    if len(wram) != 32768:
        raise DecodeError(f"WRAM が 32768 バイトではありません（{len(wram)}）")
    if wram[0x2E0:0x2E4] != SIGNATURE:
        raise DecodeError("WRAM バンク 0 の署名（$62E0）が一致しません。初期化前か、別のゲームのセーブです")
    info["wram_sha256"] = hashlib.sha256(wram).hexdigest()
    return wram, info


def _cpu(value: str) -> int:
    return int(value, 16)


def wram_offset(layout: dict, bank: int, cpu: int, length: int = 1) -> int:
    """WRAM の（バンク, CPU アドレス）→ .sav（WRAM 32KB、バンク 0〜3 の連結）の中の位置（WI-0065）。

    バンクが定義の数を超える、または CPU アドレスが $6000〜$7FFF（length バイト分）に収まらなければ DecodeError。
    構造定義のバンクを読み落として別の領域を読む・書く誤りを、ここ 1 か所で止める。"""
    w = layout["wram"]
    banks = w["size"] // w["bank_size"]
    if type(bank) is not int or not 0 <= bank < banks:
        raise DecodeError(f"WRAM のバンク {bank!r} は範囲外です（0〜{banks - 1}）")
    if type(cpu) is not int or length < 1 or cpu < 0x6000 or cpu + length > 0x6000 + w["bank_size"]:
        raise DecodeError(f"WRAM の CPU アドレス {cpu!r}（{length} バイト）が $6000〜$7FFF に収まりません")
    return bank * w["bank_size"] + cpu - 0x6000


def team_offset(layout: dict, team_index: int) -> int:
    """球団 team_index の 512 バイトのブロックの、.sav の中の位置（構造定義の teams.bank を使う）。"""
    tl = layout["teams"]
    if type(team_index) is not int or not 0 <= team_index < tl["count"]:
        raise DecodeError(f"球団の番号 {team_index!r} は範囲外です")
    return wram_offset(layout, tl["bank"], _cpu(tl["base_cpu"]) + team_index * tl["stride"], tl["stride"])


def decode(wram: bytes, layout: dict) -> dict:
    charset, pad = load_charset()
    grade = layout["grades"]["grade"]
    pos_grade = layout["grades"]["pos_grade"]
    tl = layout["teams"]
    warnings: list[str] = []

    def g(v: int, table: list[str], what: str) -> str:
        if 0 <= v < len(table):
            return table[v]
        warnings.append(f"{what}: 範囲外の値 {v}")
        return "?"

    def name(raw: bytes, where: str) -> str:
        text = "".join(charset.get(c, "{%02X}" % c) for c in raw.rstrip(bytes([pad])))
        if "{" in text:
            warnings.append(f"{where}: 文字表に無いコードを含む名前 {text}")
        return text

    teams = []
    for ti, meta in enumerate(tl["order"]):
        base_cpu = _cpu(tl["base_cpu"]) + ti * tl["stride"]
        base = team_offset(layout, ti)
        blk = wram[base: base + tl["stride"]]
        nm = tl["names"]
        names = [name(blk[nm["offset"] + i * 5: nm["offset"] + i * 5 + 5], f"{meta['code']} slot{i}") for i in range(nm["slots"])]
        hd = tl["header"]
        lineup = list(blk[hd["lineup_positions"]["offset"]: hd["lineup_positions"]["offset"] + 9])
        mf = hd["manager_flags"]
        flags = {}
        for k, item in enumerate(mf["items"]):
            v = blk[mf["offset"] + k]
            if v not in (0, 1):
                warnings.append(f"{meta['code']} 監督 {item}: 0/1 以外の値 {v}")
            plus = (v == 1) == mf["polarity_one_means_plus"][k]
            flags[item] = {"raw": v, "bp00": 1 if plus else -1}
        fl = tl["fielders"]
        fielders = []
        for i in range(fl["count"]):
            off = fl["offset"] + i * fl["record_length"]
            r = blk[off: off + fl["record_length"]]
            bats, ftype = divmod(r[0], 2)
            fielders.append({
                "slot": i, "name": names[i],
                "source": {"wram_bank": tl["bank"], "cpu": f"${base_cpu + off:04X}", "length": fl["record_length"], "name_cpu": f"${base_cpu + nm['offset'] + i * 5:04X}"},
                "raw": r.hex(" "),
                "bats": g(bats, ["B", "R", "L"], f"{meta['code']} F{i} 席"), "type": g(ftype, ["S", "P"], f"{meta['code']} F{i} タ"),
                "defense": {pos: g(r[1 + k], pos_grade, f"{meta['code']} F{i} 守備{pos}") for k, pos in enumerate(["C", "1", "2", "3", "S", "O"])},
                "arm": g(r[7], grade, f"{meta['code']} F{i} 肩"),
                "run": g(r[8] >> 3, grade, "走"), "eye": g(r[8] & 7, grade, "眼"),
                "record": g(r[9] >> 3, grade, "実"), "stamina": g(r[9] & 7, grade, "ス"),
                "contact": g(r[10] >> 3, grade, "巧"), "power": g(r[10] & 7, grade, "長"),
                "clutch": (r[11] >> 3) - 2, "vs_left": (r[11] & 7) - 2,
                "index_current": r[12] * 10 + r[13] // 10, "index_base": r[14] * 10,
                "index_fraction_raw": r[13], "unknown": {"b15": r[15]},
            })
        pl = tl["pitchers"]
        pitchers = []
        for i in range(pl["count"]):
            off = pl["offset"] + i * pl["record_length"]
            r = blk[off: off + pl["record_length"]]
            pitchers.append({
                "slot": 16 + i, "name": names[16 + i],
                "source": {"wram_bank": tl["bank"], "cpu": f"${base_cpu + off:04X}", "length": pl["record_length"], "name_cpu": f"${base_cpu + nm['offset'] + (16 + i) * 5:04X}"},
                "raw": r.hex(" "),
                "throw": g(r[0], ["R", "Ru", "L", "Lu"], f"{meta['code']} P{i} 投"),
                "type": g(r[1], ["A", "A+", "B", "B+", "C", "D"], f"{meta['code']} P{i} タ"),
                "speed": 120 + r[2] * 2,
                "kire": g(r[3] >> 3, grade, "切"), "control": g(r[3] & 7, grade, "制"),
                "stability": g(r[4] >> 3, grade, "安"), "quality": g(r[4] & 7, grade, "質"),
                "technique": g(r[5] >> 3, grade, "術"), "stamina": g(r[5] & 7, grade, "ス"),
                "recovery": r[6], "stamina_index": r[7],
            })
        teams.append({
            "index": ti, "code": meta["code"], "league": meta["league"],
            "source": {"wram_bank": tl["bank"], "cpu": f"${base_cpu:04X}", "length": tl["stride"]},
            "lineup_raw": lineup, "manager": {"name": names[27], "flags": flags},
            "fielders": fielders, "pitchers": pitchers,
            "header_unknown": blk[0:5].hex(" "),
            "header_reserved_raw": blk[23:28].hex(" "),  # +17〜+1B（意味は未解読。初期値はすべて 0。WI-0062 で追加）
        })
    st = layout["standings"]
    standings = []
    for ti in range(st["count"]):
        o = wram_offset(layout, st["bank"], _cpu(st["base_cpu"]) + ti * st["stride"], st["stride"])
        r = wram[o: o + st["stride"]]
        f = st["fields"]
        standings.append({
            "team": tl["order"][ti]["code"], "games": r[f["games"]], "wins": r[f["wins"]], "losses": r[f["losses"]],
            "draws": r[f["draws"]], "home_runs": r[f["home_runs"]], "stolen_bases": r[f["stolen_bases"]],
            "at_bats": r[f["at_bats_u16"]] | r[f["at_bats_u16"] + 1] << 8, "hits": r[f["hits_u16"]] | r[f["hits_u16"] + 1] << 8,
            "outs_pitched": r[f["outs_pitched_u16"]] | r[f["outs_pitched_u16"] + 1] << 8,
            "earned_runs": r[f["earned_runs_u16"]] | r[f["earned_runs_u16"] + 1] << 8,
        })
    ss = layout["season_stats"]
    for ti in range(ss["count"]):
        o = wram_offset(layout, ss["bank"], _cpu(ss["base_cpu"]) + ti * ss["stride"], ss["stride"])
        standings[ti]["runs_scored"] = wram[o] | wram[o + 1] << 8
        standings[ti]["runs_allowed"] = wram[o + 2] | wram[o + 3] << 8
    return {"model_version": MODEL_VERSION, "teams": teams, "standings": standings, "warnings": warnings}


def _u16(b: bytes, i: int) -> int:
    return b[i] | b[i + 1] << 8


def _read_fields(rec: bytes, fields: dict[str, int]) -> dict[str, int]:
    """名前が _u16 で終わる項目は 2 バイト（下位が先）、ほかは 1 バイトで読み、_u16 を外した名前で返す。"""
    out = {}
    for key, off in fields.items():
        if key.endswith("_u16"):
            out[key[:-4]] = _u16(rec, off)
        else:
            out[key] = rec[off]
    return out


def decode_player_stats(wram: bytes, layout: dict) -> list[dict]:
    """WRAM バンク 1 の選手ごとの成績の記録を読む（WI-0063。読むだけ）。

    返すのは確度の確かめられた記録だけ：記録 1〜16（野手の打撃＝名前の欄 0〜15）と 28〜38（投手の投球＝名前の欄 16〜26）。
    記録 0（球団全体の何か、unresolved）と 17〜27（投手の打撃、inferred）は値を返さず、生のバイトだけを返す。
    個人成績は球団の中の位置（枠）で持つ。枠の選手を入れ替えても成績が移るとは限らない（sram-map.md §3.2、HYPOTHESIS）。
    """
    ss = layout["season_stats"]
    pr = ss["player_records"]
    order = layout["teams"]["order"]
    out = []
    for ti in range(ss["count"]):
        base = wram_offset(layout, ss["bank"], _cpu(ss["base_cpu"]) + ti * ss["stride"], ss["stride"])
        recs = [wram[base + pr["offset"] + k * pr["record_length"]: base + pr["offset"] + (k + 1) * pr["record_length"]]
                for k in range(pr["count"])]
        src = lambda k: {"wram_bank": ss["bank"], "cpu": f"${_cpu(ss['base_cpu']) + ti * ss['stride'] + pr['offset'] + k * pr['record_length']:04X}",  # noqa: E731
                         "length": pr["record_length"], "record": k}
        out.append({
            "team": order[ti]["code"],
            "batting": [{"slot": k - 1, "source": src(k), "raw": recs[k].hex(" "), **_read_fields(recs[k], pr["batting_fields"])}
                        for k in range(1, 17)],
            "pitching": [{"slot": 16 + (k - 28), "source": src(k), "raw": recs[k].hex(" "), **_read_fields(recs[k], pr["pitching_fields"])}
                         for k in range(28, 39)],
            "unverified_raw": {"record_0": recs[0].hex(" "), "records_17_27": [recs[k].hex(" ") for k in range(17, 28)]},
        })
    return out


def decode_season_state(wram: bytes, layout: dict) -> dict:
    """シーズンの状態の値を読む（WI-0063。読むだけ）。確度は hspbs_layout.json の season_state。年度・日付はゲームに無い（unresolved）。"""
    f = layout["season_state"]["fields"]
    bank = layout["season_state"]["bank"]
    at = lambda key: wram[wram_offset(layout, bank, _cpu(f[key]["cpu"]))]  # noqa: E731
    order = [t["code"] for t in layout["teams"]["order"]]
    flags = at("series_flags")
    in_series = bool(flags & 0x80)
    winners = [at("pennant_winner_central"), at("pennant_winner_pacific")]
    return {
        "series_flags_raw": flags,
        "in_japan_series": in_series,
        "scheduled_games": at("scheduled_games"),
        "completed_games": at("completed_games"),
        # 優勝球団の値は、シリーズ中だけ意味を持つとみなす（公式戦中の値は意味が確かめられていない）
        "pennant_winners": [order[w] if w < len(order) else None for w in winners] if in_series else None,
        "pennant_winners_raw": winners,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("save", type=pathlib.Path)
    ap.add_argument("--team")
    ap.add_argument("--json", type=pathlib.Path)
    args = ap.parse_args()
    try:
        wram, info = load_wram(args.save)
        model = decode(wram, load_layout("PRG0"))
    except DecodeError as exc:
        print(f"読めません: {exc}", file=sys.stderr)
        return 2
    model["input"] = info
    if args.team:
        model["teams"] = [t for t in model["teams"] if t["code"] == args.team]
    text = json.dumps(model, ensure_ascii=False, indent=1)
    if args.json:
        args.json.write_text(text + "\n", encoding="utf-8", newline="")
    else:
        print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
