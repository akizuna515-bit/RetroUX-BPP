"""HSP-BS のセーブから 1 球団を BP00（ベストプレープロ野球'00）互換のチームテキストへ書き出す（Phase B）。

    python -X utf8 -I scripts/bp00_export.py <.sav または .fc0> --team C --out <出力フォルダ>
        [--header-from <BP00 のチームテキスト>]  [--dummy-pitcher-at 5]
    python -X utf8 -I scripts/bp00_export.py <.sav または .fc0> --all --out <出力フォルダ>
        [--speed-format modern|internal]   球速の形式（既定 modern＝現代球速形式。WI-0094）

球速の形式（WI-0094、2026-12-07。scripts/bp00_velocity.py）：テキストの先頭に `;RETROUX-VELOCITY format=… offset=…` の行を書く。
modern は投手の球速の欄を「内部の球速＋補正値」にする。補正値は scripts/velocity_param.py の設定（work/settings/velocity.json）。
ゲームの画面の現代球速表示の ON／OFF（display.txt）は読まないので、Export の結果に影響しない。
build() / build_all() が返すのは、これまでどおり内部球速形式（メタデータなし）のテキスト（Import の読み直しの検査が使う）。

--all は 12 球団を 1 つのテキスト（all.bp00.txt）にまとめ、sidecar・report も 1 つにする（bp00_import.py がそのまま読む）。

出力（すべて <出力フォルダ> に。既存のファイルは上書きしない）:
  <球団>.bp00.txt     BP00 のチームブロック（Shift_JIS / CRLF / 野手 68 バイト・投手 56 バイトの固定長）
  <球団>.sidecar.json 変換のメタデータの正本（選手 ID・元の位置・元の値・BP00 に無い情報・警告）
  <球団>.report.json  書式と値の検証結果
  all.team-display.json （--all のときだけ）球団の表示の文字（見出し +1）とユニフォームの色（+2 の color1＝地・color2＝帽子など）。
                      形式 bpp-team-display/3（2026-12-06、WI-0080：モード・球場・延長の上限も。/2 は色まで、/1 は表示の文字だけの前の形式）。
                      bp00_import.py --team-display にそのまま渡せる（BP00 テキストには欄が無いので別のファイル。2026-12-02）。
                      ただし +1 が 27 以上（未確認の値）の球団は letter が null になり、そのままでは Import で拒否される
                      テキストの球団名（Ｗチームなど）は枠の ID のままで、表示の文字では変えない（Import の照合が枠の ID のため）

書式の根拠: output/phase1/bp2000-compat.md §2（DIX-004・DIX-005 の実サンプルの実測）、BD2make の説明書（CRLF・大文字・
投手タイプの 2 文字目が小文字）。BP00 本体・既存ツールで読めることは、この CLI では確かめていない（report に「未実証」と書く）。

HSP-BS に無い項目の扱い:
- 球場・UNIFORM・SYMBOL・BGM：--header-from に、利用者の手元の BP00 チームテキスト（例：DIX-004）を渡すと、
  同じチーム名の見出しを写す。無ければ「-」を入れ、report に「BP00 で読むには手で埋める必要がある」と書く。
- 投手 12 人目：FC は 11 人なので、--dummy-pitcher-at の位置（既定 5＝先発 6 人目。DIX-004 の先例）に
  投げない投手を 1 行入れる。sidecar に入れた位置を残す。
- 行末の `;` 以降の付加情報は書かない（既存ツールが保持する保証がないため。sidecar を正本にする）。
"""

from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import pathlib
import sys
import uuid

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import hspbs  # noqa: E402
import bp00_velocity  # noqa: E402
import io_eventlog  # noqa: E402
import team_display  # noqa: E402
import velocity_param  # noqa: E402

EXPORTER_VERSION = "bp00-export/0.1"
ID_NAMESPACE = uuid.UUID("6f1d3c9e-6c1a-4f0e-9a8e-2b7d5e0c4a11")
FIELDER_LEN = 68
PITCHER_LEN = 56
# 球速（km/h）の値域。FC の取扱説明書の書き起こし（output/phase1/bp2000-compat.md の M1）の 120〜158、2 刻み。
# 保存値は 120＋内部値×2 なので 0〜255 まで表せるが、ROM の初期データは 130〜152、手元のセーブ 853 個は 130〜158 で、
# 159 以上をゲームで動かしたことは無い（2026-11-30、WI-0065 の集計 work/io5fix/speed_survey.py）。Import と Export で同じ値を使う。
SPEED_MIN = 120
SPEED_MAX = 158
TEAM_NAMES = {"C": ("Ｃチーム", "Ｃ", "Ｃ"), "D": ("Ｄチーム", "Ｄ", "Ｄ"), "S": ("Ｓチーム", "Ｓ", "Ｓ"),
              "G": ("Ｇチーム", "Ｇ", "Ｇ"), "W": ("Ｗチーム", "Ｗ", "Ｗ"), "T": ("Ｔチーム", "Ｔ", "Ｔ"),
              "L": ("Ｌチーム", "Ｌ", "Ｌ"), "Bu": ("Buチーム", "Bu", "Bu"), "B": ("Ｂチーム", "Ｂ", "Ｂ"),
              "F": ("Ｆチーム", "Ｆ", "Ｆ"), "H": ("Ｈチーム", "Ｈ", "Ｈ"), "M": ("Ｍチーム", "Ｍ", "Ｍ")}
DUMMY_PITCHER = {"name": "-", "throw": "R", "type": "C", "speed": 120, "kire": "E", "control": "E", "stability": "E",
                 "quality": "E", "technique": "E", "stamina": "E", "recovery": 0, "stamina_index": 0}


class ExportError(Exception):
    pass


def enc(text: str) -> bytes:
    try:
        return text.encode("cp932")
    except UnicodeEncodeError as exc:
        raise ExportError(f"Shift_JIS で表せない文字: {text!r}") from exc


def put(buf: bytearray, pos: int, text: str) -> None:
    data = enc(text)
    if len(buf) < pos + len(data):
        buf.extend(b" " * (pos + len(data) - len(buf)))
    if any(b != 0x20 for b in buf[pos:pos + len(data)]):
        raise ExportError(f"列が重なります: {text!r} at {pos}")
    buf[pos:pos + len(data)] = data


def put_right(buf: bytearray, end: int, text: str) -> None:
    """end（その位置を含む）で右寄せにする。"""
    put(buf, end - len(enc(text)) + 1, text)


def signed(v: int) -> str:
    return f"+{v}" if v > 0 else str(v)


def name_field(name: str) -> str:
    if len(enc(name)) > 16:
        raise ExportError(f"名前が欄（16 バイト）に入りません: {name}")
    return name


def fielder_line(first: str, f: dict) -> bytes:
    b = bytearray()
    put(b, 0, first)
    put(b, 2, name_field(f["name"]))
    put(b, 19, f["bats"])
    put(b, 22, f["type"])
    for k, pos in enumerate(["C", "1", "2", "3", "S", "O"]):
        put(b, 25 + 2 * k, f["defense"][pos])
    for col, key in zip((38, 41, 44, 47, 50, 53, 56), ("arm", "run", "eye", "record", "stamina", "contact", "power")):
        put(b, col, f[key])
    put_right(b, 59, signed(f["clutch"]))
    put_right(b, 62, signed(f["vs_left"]))
    put_right(b, 67, str(f["index_current"]))
    if len(b) != FIELDER_LEN:
        raise ExportError(f"野手の行が {len(b)} バイト（{FIELDER_LEN} のはず）: {f['name']}")
    return bytes(b)


def pitcher_line(p: dict) -> bytes:
    b = bytearray()
    put(b, 0, "P")
    put(b, 2, name_field(p["name"]))
    put(b, 19, p["throw"])
    put(b, 22, p["type"])
    put_right(b, 28, str(p["speed"]))
    for col, key in zip((31, 34, 37, 40, 43, 46), ("kire", "control", "stability", "quality", "technique", "stamina")):
        put(b, col, p[key])
    put_right(b, 50, str(p["recovery"]))
    put_right(b, 55, str(p["stamina_index"]))
    if len(b) != PITCHER_LEN:
        raise ExportError(f"投手の行が {len(b)} バイト（{PITCHER_LEN} のはず）: {p['name']}")
    return bytes(b)


def header_from(path: pathlib.Path | None, team_name: str) -> tuple[str, list[str]] | None:
    """利用者の BP00 テキストから、同じチーム名の球場と UNIFORM/SYMBOL/BGM の行を取り出す。"""
    if path is None:
        return None
    lines = path.read_bytes().decode("cp932").splitlines()
    for i, line in enumerate(lines):
        if line.startswith("  ") and line.split() and line.split()[0] == team_name:
            stadium = line.split()[3] if len(line.split()) > 3 else "-"
            for j in range(i + 1, min(i + 6, len(lines))):
                if lines[j].startswith("  ") and lines[j].strip():
                    return stadium, lines[j].split()[:4]
    return None


def ordered_fielders(team: dict, warnings: list[str]) -> list[tuple[str, dict]]:
    """BP00 の野手の並び（打順の先発 → 控え）と先頭の記号。

    名前欄の 0〜8 は打順 1〜9 に当たる（lineup_raw[i] がその守備位置−1、0 はパ・リーグでは DH）。
    セ・リーグでは 9 番が投手なので、野手の枠 8 は先発ではなく、ゲーム画面では控えの最後に出る
    （C チームの画面と、セ 6 球団の DIX-004 の並びで確認）。BP00 でも画面と同じ並びにする。
    """
    fielders = team["fielders"]
    lineup = team["lineup_raw"]
    out: list[tuple[str, dict]] = []
    if team["league"] == "central":
        if lineup[8] != 0 or 0 in lineup[:8]:
            warnings.append("セ・リーグで投手の打順が 9 番以外。野手の枠との対応は未確認なので、並びをそのまま出した")
            return [(str(v + 1) if i < 9 and v else "-", f) for i, (v, f) in enumerate(zip(lineup + [0] * 7, fielders))]
        out += [(str(lineup[i] + 1), fielders[i]) for i in range(8)]
        out += [("-", f) for f in fielders[9:]] + [("-", fielders[8])]
    else:
        out += [("D" if lineup[i] == 0 else str(lineup[i] + 1), fielders[i]) for i in range(9)]
        out += [("-", f) for f in fielders[9:]]
    return out


def build(model: dict, team_code: str, header_path: pathlib.Path | None, dummy_at: int, input_info: dict) -> tuple[bytes, dict, dict]:
    team = next((t for t in model["teams"] if t["code"] == team_code), None)
    if team is None:
        raise ExportError(f"球団 {team_code} がありません")
    warnings = list(model["warnings"])
    tname, abbr, mark = TEAM_NAMES[team_code]
    head = header_from(header_path, tname)
    if head is None:
        stadium, look = "-", ["-", "-", "-", "-"]
        warnings.append("球場・UNIFORM・SYMBOL・BGM は HSP-BS に無いので「-」にした。BP00 で読むには実在するファイル名を入れる必要がある")
    else:
        stadium, look = head
    lines: list[bytes] = []

    def add(text: str | bytes) -> None:
        lines.append(text if isinstance(text, bytes) else enc(text))

    add(";--------------------------------------------------------------------")
    add("; チーム名                  略称         記    球場")
    b = bytearray()
    put(b, 2, tname); put(b, 28, abbr); put(b, 41, mark); put(b, 47, stadium)
    add(bytes(b))
    add("")
    add("; UNIFORM                   SYMBOL       BGM")
    b = bytearray()
    for col, val in zip((2, 15, 28, 41), look):
        put(b, col, val)
    add(bytes(b))
    add("")
    add("; 監督             タ 投 選 打 バ エ 盗 Ａ 抑")
    b = bytearray()
    put(b, 2, name_field(team["manager"]["name"]))
    for k, item in enumerate(["タ", "投", "選", "打", "バ", "エ", "盗", "Ａ", "抑"]):
        put_right(b, 20 + 3 * k, signed(team["manager"]["flags"][item]["bp00"]))
    add(bytes(b))
    add("")
    add("; 野手             席 タ C 1 2 3 S O 肩 走 眼 実 ス 巧 長 信 左 指数")
    ordered = ordered_fielders(team, warnings)
    for m, f in ordered:
        add(fielder_line(m, f))
    add("")
    add("; 投手             投 タ 球速 切 制 安 質 術 ス  回 指数")
    pitchers = list(team["pitchers"])
    pitchers.insert(dummy_at, dict(DUMMY_PITCHER))
    for p in pitchers:
        add(pitcher_line(p))
    text = b"\r\n".join(lines) + b"\r\n"

    wram_sha = input_info["wram_sha256"]
    players = []
    for line_no, (m, f) in enumerate(ordered):
        players.append({"retroux_id": str(uuid.uuid5(ID_NAMESPACE, f"{wram_sha}:{team_code}:{f['slot']}")), "role": "fielder",
                        "slot": f["slot"], "bp00_fielder_row": line_no, "bp00_mark": m, "name": f["name"], "source": f["source"], "raw": f["raw"],
                        "not_in_bp00": {"index_base": f["index_base"], "unknown": f["unknown"]}})
    for k, p in enumerate(team["pitchers"]):
        players.append({"retroux_id": str(uuid.uuid5(ID_NAMESPACE, f"{wram_sha}:{team_code}:{p['slot']}")), "role": "pitcher",
                        "slot": p["slot"], "bp00_pitcher_row": k if k < dummy_at else k + 1, "name": p["name"],
                        "source": p["source"], "raw": p["raw"], "not_in_bp00": {}})
    sidecar = {
        "schema": "retroux-bpb-sidecar/0.1", "exporter": EXPORTER_VERSION, "model": model["model_version"],
        "created_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
        "input": {k: input_info[k] for k in ("format", "size", "sha256", "wram_sha256")} | {"file_name": pathlib.Path(input_info["path"]).name},
        "rom": {"version": "PRG0", "prg_crc32": "B8747ABF"},
        "layout": "scripts/hspbs_layout.json#PRG0",
        "team": {"code": team_code, "league": team["league"], "source": team["source"], "lineup_raw": team["lineup_raw"],
                 "manager": team["manager"], "header_unknown": team["header_unknown"],
                 "standing": next((s for s in model["standings"] if s["team"] == team_code), None)},
        "conventions": {
            "dummy_pitcher_inserted_at": dummy_at,
            "bp00_index_column": "fielders: index_current (×10)、pitchers: stamina_index（現在値）",
            "retroux_id": "初回の採番は（WRAM の SHA-256・球団・位置）から決定的に作った UUIDv5。以後はこの sidecar を正本として引き継ぎ、"
                          "位置や名前から作り直さない（入替え・移籍で位置は変わるため）",
            "trailing_semicolon_extras": "書いていない（既存ツールが保持する保証がないため）"},
        "players": players,
        "unconverted": ["球場・UNIFORM・SYMBOL・BGM（HSP-BS に無い）" if head is None else "球場・UNIFORM・SYMBOL・BGM は --header-from から写した",
                        "野手の index_base と未解読の b13・b15", "球団見出しの未解読部分（header_unknown）", "シーズン成績（BP00 のチームデータに欄が無い）"],
        "warnings": warnings,
    }
    report = validate(text, team_code)
    report["warnings"] = warnings
    return text, sidecar, report


def validate(text: bytes, team_code: str) -> dict:
    checks = []

    def check(name: str, ok: bool, detail: str = "") -> None:
        checks.append({"check": name, "ok": bool(ok), "detail": detail})

    check("CRLF のみ（単独の LF・CR が無い）", text.count(b"\r\n") == text.count(b"\n") == text.count(b"\r"))
    try:
        decoded = text.decode("cp932")
        check("Shift_JIS（cp932）で全体を復号できる", True)
    except UnicodeDecodeError as exc:
        decoded = ""
        check("Shift_JIS（cp932）で全体を復号できる", False, str(exc))
    raw_lines = text.split(b"\r\n")[:-1]
    fl = [l for l in raw_lines if l[:1] in (b"-",) or (l[:1].isdigit() or l[:1] == b"D") and len(l) == FIELDER_LEN]
    pl = [l for l in raw_lines if l[:2] == b"P "]
    check("野手の行が 16", len(fl) == 16, str(len(fl)))
    check("投手の行が 12", len(pl) == 12, str(len(pl)))
    check("野手の行がすべて 68 バイト", all(len(l) == FIELDER_LEN for l in fl))
    check("投手の行がすべて 56 バイト", all(len(l) == PITCHER_LEN for l in pl))
    check("行末に空白が無い", all(not l.endswith(b" ") for l in raw_lines))
    check("タブが無い", b"\t" not in text)
    check("未解読の文字（{XX}・?）が無い", "{" not in decoded and "?" not in decoded)
    starters = [l for l in fl if l[:1] != b"-"]
    check("先発（守備位置のある野手）が 8 または 9", len(starters) in (8, 9), str(len(starters)))
    grades = set("SABCDE")
    ok = all(chr(l[c]) in grades for l in fl for c in (38, 41, 44, 47, 50, 53, 56)) and \
        all(chr(l[c]) in grades | {"-"} for l in fl for c in (25, 27, 29, 31, 33, 35))
    check("野手の能力が S〜E（守備は - も可）", ok)
    ok = all(chr(l[c]) in grades for l in pl for c in (31, 34, 37, 40, 43, 46)) and \
        all(chr(l[20]) in " us" and chr(l[19]) in "RL" for l in pl)
    check("投手の能力が S〜E、投法が R/L と小文字の 2 文字目", ok)
    ok = all(l[26:29].strip().isdigit() and SPEED_MIN <= int(l[26:29]) <= SPEED_MAX and int(l[26:29]) % 2 == 0 for l in pl)
    check(f"球速が {SPEED_MIN}〜{SPEED_MAX} の偶数", ok)
    return {"team": team_code, "checks": checks, "passed": all(c["ok"] for c in checks),
            "not_verified": ["BP00 本体での読込み", "既存ツール（The Stove League など）での読込み", "ゲーム画面との全選手の照合（C チームの名前と並びのみ確認）"]}


def build_all(wram: bytes, header_path: pathlib.Path | None, dummy_at: int, info: dict) -> tuple[bytes, dict, dict]:
    """12 球団を上から FC の枠の順に 1 つのテキストへ連結する。"""
    layout = hspbs.load_layout("PRG0")
    parts = [build(hspbs.decode(wram, layout), m["code"], header_path, dummy_at, info) for m in layout["teams"]["order"]]
    sidecar = {k: v for k, v in parts[0][1].items() if k not in ("team", "players", "warnings")}
    sidecar["teams"] = [{"team": p[1]["team"], "players": p[1]["players"], "warnings": p[1]["warnings"]} for p in parts]
    report = {"teams": [p[2] for p in parts], "passed": all(p[2]["passed"] for p in parts), "checks": [c for p in parts for c in p[2]["checks"]]}
    return b"".join(p[0] for p in parts), sidecar, report


def speed_info(fmt: str, offset: int) -> dict:
    """sidecar・report に書く球速の形式（メタデータの行と同じ内容）。"""
    return {"format": fmt, "offset": offset, "metadata": bp00_velocity.meta_line(fmt, offset).decode("ascii"),
            "note": "modern は投手の球速＝内部の球速＋offset。検査（球速が 120〜158 の偶数）は形式を変える前の内部の値に対するもの。"
                    "現代球速表示の ON／OFF（display.txt）は Export に影響しない"}


def _log(args: argparse.Namespace, event_type: str, result: str, body: "io_eventlog.Payload", save_sha256: str | None = None) -> None:
    """Export の結果をイベントログ（work/iolog/）に残す。書けなくても終了コードは変えず、そのことだけを知らせる。"""
    io_eventlog.log_export("bp00-export", "bp00_export", event_type, result, args.save, args.out, body, save_sha256)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("save", type=pathlib.Path)
    ap.add_argument("--team")
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--out", type=pathlib.Path, required=True)
    ap.add_argument("--header-from", type=pathlib.Path)
    ap.add_argument("--dummy-pitcher-at", type=int, default=5)
    ap.add_argument("--speed-format", choices=bp00_velocity.FORMATS, default="modern",
                    help="球速の形式（modern＝内部＋補正値、既定／internal＝内部の値）。補正値は velocity_param の設定")
    args = ap.parse_args()
    if bool(args.team) == args.all:
        ap.error("--team か --all のどちらか 1 つを指定してください")
    label = "all" if args.all else args.team
    try:
        return _export(args, label)
    except Exception as exc:
        # 想定していない例外（読み書きの OSError など）も、失敗として記録してから、これまでどおり外へ出す
        _log(args, "system.export_failed", "failed", {"reason": type(exc).__name__})
        raise


def _export(args: argparse.Namespace, label: str) -> int:
    try:
        wram, info = hspbs.load_wram(args.save)
        if args.all:
            text, sidecar, report = build_all(wram, args.header_from, args.dummy_pitcher_at, info)
            again, _, _ = build_all(wram, args.header_from, args.dummy_pitcher_at, info)
        else:
            model = hspbs.decode(wram, hspbs.load_layout("PRG0"))
            text, sidecar, report = build(model, args.team, args.header_from, args.dummy_pitcher_at, info)
            again, _, _ = build(hspbs.decode(wram, hspbs.load_layout("PRG0")), args.team, args.header_from, args.dummy_pitcher_at, info)
        report["checks"].append({"check": "同じ入力から 2 回作って同じバイト列", "ok": text == again, "detail": ""})
        offset = velocity_param.load_offset()
        internal = text
        text = bp00_velocity.render(internal, args.speed_format, offset)
        speed = speed_info(args.speed_format, offset)
        report["speed"] = speed
        sidecar.setdefault("conventions", {})["speed"] = speed
        report["checks"].append({"check": "球速の形式を戻すと内部球速形式のテキストとバイト単位で同じ", "ok": bp00_velocity.roundtrip_ok(text, internal),
                                 "detail": f"{speed['format']}, offset={offset}"})
        report["passed"] = all(c["ok"] for c in report["checks"])
    except (hspbs.DecodeError, ExportError, bp00_velocity.VelocityError, velocity_param.VelocityParamError) as exc:
        print(f"書き出せません: {exc}", file=sys.stderr)
        _log(args, "system.export_failed", "failed", {"reason": type(exc).__name__})
        return 2
    args.out.mkdir(parents=True, exist_ok=True)
    targets = {f"{label}.bp00.txt": text,
               f"{label}.sidecar.json": json.dumps(sidecar, ensure_ascii=False, indent=1).encode("utf-8") + b"\n",
               f"{label}.report.json": json.dumps(report, ensure_ascii=False, indent=1).encode("utf-8") + b"\n"}
    if args.all:
        lay = hspbs.load_layout("PRG0")
        rows = team_display.read(wram, lay)
        lg_ok, lg_bad = team_display.export_leagues(wram, lay)
        doc = team_display.to_document(rows, {"save_sha256": info.get("sha256")}, lg_ok)
        if lg_bad:
            doc["unconfirmed_leagues"] = lg_bad  # 9〜18 の外の値は leagues に書かない（Import できる形を保つ）
        targets[f"{label}.team-display.json"] = team_display.encode(doc)
    for name in targets:
        if (args.out / name).exists():
            print(f"既にあります（上書きしない）: {args.out / name}", file=sys.stderr)
            _log(args, "system.export_failed", "refused", {"reason": "exists"})
            return 3
    for name, data in targets.items():
        (args.out / name).write_bytes(data)
    print(json.dumps({"out": str(args.out), "passed": report["passed"],
                      "failed": [c["check"] for c in report["checks"] if not c["ok"]],
                      "bp00_sha256": hashlib.sha256(text).hexdigest()}, ensure_ascii=False))
    # 検査が通らなければ終了コード 1 なので、イベントも失敗（export_failed・checks_failed）にする（ファイルは書いてある）
    _log(args, "system.export_finished" if report["passed"] else "system.export_failed", "ok" if report["passed"] else "failed",
         lambda: {"files": [io_eventlog.file_ref(args.out / n, hashlib.sha256(d).hexdigest()) for n, d in targets.items()],
                  "label": label, "passed": report["passed"], "failed_checks": sum(not c["ok"] for c in report["checks"])}
         | ({} if report["passed"] else {"reason": "checks_failed"}),
         save_sha256=info.get("sha256"))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
