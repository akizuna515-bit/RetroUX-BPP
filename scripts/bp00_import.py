"""BP00 互換のテキスト（bp00_export.py の 12 球団の出力と同じ形式）を HSP-BS のセーブの複製へ取り込む（WI-0013・WI-0014）。

    python -X utf8 -I scripts/bp00_import.py <テキスト> --base <土台の .sav>                      差分を見るだけ（書かない）
    python -X utf8 -I scripts/bp00_import.py <テキスト> --base <土台の .sav> --out <新しい .sav>  複製を作って書く
    ... --team-display <表示の設定.json>   球団の表示の文字（見出し +1）と、/2 に色があればユニフォームの色（+2）も書く
                                          （任意。形式は scripts/team_display.py と output/io/20261205-team-display-spec.md）

書き込みの決まり:
- 土台は読むだけ。--out は新しいファイルだけで、既存のファイル・実プレイと原本の場所へは書かない
- テキスト全体を検査し、問題が 1 件でもあれば何も書かない（問題は行番号つきで全部出す）
- 書くのは選手・監督の値、名前、打順の守備位置だけ。成績・順位表・日程・未解読の領域は書かない
- 値が変わる場所だけを書く。同じ内容のテキストを取り込むと、バイト単位で土台と同じになる
- 一時ファイルに書いて読み戻し、テキストと一致したら置き換える。土台の控えと差分の記録を --out の隣に残す
  （3 つはそろって置くか、1 つも置かない。失敗の後も同じ --out で再実行できる。WI-0065）
- 書くのは構造定義の球団データ（WRAM バンク 0）の中だけ。構造定義が別のバンクを指したら書かない（WI-0065）
- 球速は 120〜158 km/h（FC の取扱説明書の値域。2 刻み）。範囲外は拒否する（WI-0065）
- 打撃指数（WI-0118、2026-12-23。output/io/20261223-wi0118-import-index-spec.md）：
  開幕前は、野手の今の指数（byte 12・13）を基準（byte 14・15）と同じにする。基準は、同じ選手の sidecar の値（欄が未編集のとき）→
  書き換えた欄の値 → 土台の同じ選手の基準 → 欄の値の順に決める。投手のスタミナ指数は 200。
  シーズン途中は、欄の値が土台と違う野手の今だけを書き、基準は書かない（同じなら端数を含めて生のバイトのまま）。
  sidecar はテキストの隣の <名前>.sidecar.json（--sidecar で指定、--no-sidecar で使わない）。選手の照合は名前と能力（retroux_id は使わない）
- 球団の表示の文字（見出し +1）は、--team-display を渡したときだけ書く。渡さなければ土台の値のまま（2026-12-02）。
  球団の照合はいつも枠の ID（C…M）で行い、表示の文字では行わない
- ユニフォームの色（見出し +2）は、--team-display の JSON（bpp-team-display/2）に color1・color2 がある球団だけ書く。
  省いた色・/1 の JSON・--team-display なしでは土台の値のまま（2026-12-05、WI-0077）
- モード（+3）・球場のタイプ（+4）・延長の上限（$62F2・$62F3）は、/3 の JSON に書いたものだけ書く（2026-12-06、WI-0080）。
  延長の上限は球団のブロックの外（WRAM バンク 0 の 2 バイト）で、書いてよい場所はこの 2 バイトだけ

球速の形式（WI-0094、2026-12-07。scripts/bp00_velocity.py）:
- 先頭のメタデータの行 `;RETROUX-VELOCITY format=modern|internal offset=<補正値>` で形式を決める。--speed-format の指定が
  メタデータと違えば拒否（二重変換の防止）。メタデータの無い旧データは --speed-format が必須（従来のデータは通常 internal）
- 現代球速形式は、補正値で内部の球速へ戻してから、これまでと同じ検査をする。テキストの補正値 ≠ いまの設定
  （scripts/velocity_param.py）のときは --offset-mismatch keep-internal（既定。テキストの補正値で戻す）か keep-modern
  （いまの補正値で戻す。内部の範囲に入らなければ拒否）

FC で表せない値の変換（2026-10-28 の利用者の決定、output/npb-recent/import-inventory.md §6）は、警告を出して変換する:
Rs・Ls → Ru・Lu、奇数の球速 → 切り捨て、監督の値 → +1・+2 は「+」側、0・−1・−2 は「−」側。投手の 6 行目は取り込まない（U-07）。
"""

from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import pathlib
import sys
from dataclasses import dataclass, field

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
import bp00_export  # noqa: E402
import bp00_velocity  # noqa: E402
import hspbs  # noqa: E402
import import_output  # noqa: E402
import io_eventlog  # noqa: E402
import import_safety  # noqa: E402
import team_display  # noqa: E402
import velocity_param  # noqa: E402

IMPORTER_VERSION = "bp00-import/0.10"  # 0.10（2026-12-23、WI-0118）：打撃指数を開幕前とシーズン途中で分ける・sidecar の基準・byte 15
# 0.9（2026-12-07、WI-0094）：球速の形式（現代／内部）とメタデータ
# 0.8（2026-12-06、WI-0080）：/3 でモード・球場・延長の上限
# 0.7（2026-12-05、WI-0077）：--team-display の /2 でユニフォームの色（+2）
# 0.6（2026-12-02、BPP-000045 への回答）：--team-display（球団の表示の文字）
# 0.5（2026-12-01、WI-0065・BPP-000026）：出力先の予約・上書きしない置き方・--recover
# 0.4（2026-11-30、WI-0065・BPP-000024）：シーズン開始に限った byte 14 の正規化
# 0.3（2026-11-30、WI-0065）：バンクの検査、失敗後の再実行、球速 120〜158、打撃指数の不可逆な変更の拒否
# 0.2（2026-11-30、WI-0065）：安全チェック（案 A・B）と、打撃指数の精度の保持・警告
WRITE_BANK = 0  # 書き込みを確かめた球団データの WRAM バンク。構造定義がこれ以外を指したら書かない（WI-0065）
SKIP_PITCHER_ROW = 5
PROTECTED = (ROOT / "input", ROOT / "tools", ROOT / "work/rom", ROOT / "work/saves", ROOT / "work/research/save0-analysis/pristine")
MANAGER_ITEMS = ("タ", "投", "選", "打", "バ", "エ", "盗", "Ａ", "抑")
DEF_COLS = dict(zip(("C", "1", "2", "3", "S", "O"), (25, 27, 29, 31, 33, 35)))
FIELDER_GAPS = (1, 18, 20, 21, 23, 24, 26, 28, 30, 32, 34, 36, 37, 39, 40, 42, 43, 45, 46, 48, 49, 51, 52, 54, 55)
PITCHER_GAPS = (1, 18, 21, 24, 29, 30, 32, 33, 35, 36, 38, 39, 41, 42, 44, 45, 47)
# 利用者に見せる能力の名前（FC 版スペシャルの取扱説明書の名前。BP00 の列の略号は見せない）。監督の 9 項目は原作の名前が未確認なので略号のまま
ABILITY_NAMES = {"arm": "肩", "run": "足", "eye": "眼", "record": "実績", "stamina": "スタミナ", "contact": "巧打", "power": "長打",
                 "clutch": "信頼", "vs_left": "対左", "kire": "切れ", "control": "制球", "stability": "安定", "quality": "球質",
                 "technique": "投球術", "recovery": "回復", "stamina_index": "スタミナ指数"}
DEF_NAMES = {"C": "捕", "1": "一", "2": "二", "3": "三", "S": "遊", "O": "外"}
ENCODING_PROBLEM = "文字コードが違います（Shift_JIS で保存してください）"
SPACE_PROBLEM = "タブ・全角の空白があると読めません。半角の空白で揃えてください"


class ImportFailed(Exception):
    def __init__(self, problems: list[str]) -> None:
        super().__init__(f"{len(problems)} 件の問題")
        self.problems = problems


def stopped(reason: str) -> ImportFailed:
    """書き込みの内部の安全確認で止めたときの利用者向けの 1 文（通常は出ない。理由は報告用に括弧の中へ）。"""
    return ImportFailed([f"安全のため保存を中止しました（内部の検査：{reason}）。セーブは変わっていません。報告してください"])


@dataclass
class Team:
    code: str
    line: int
    manager: tuple[int, bytes] | None = None
    fielders: list[tuple[int, bytes]] = field(default_factory=list)
    pitchers: list[tuple[int, bytes]] = field(default_factory=list)


@dataclass
class Result:
    teams: dict[str, dict]
    problems: list[str]
    warnings: list[str]


def strip_extra(line: bytes) -> bytes:
    """行末の `;` 以降（付加情報）を除く。Shift_JIS の 2 バイト目に `;` は現れない。"""
    return line.split(b";", 1)[0].rstrip(b" ")


def split_teams(data: bytes, problems: list[str], warnings: list[str]) -> list[Team]:
    if data[:3] == b"\xef\xbb\xbf":
        problems.append(ENCODING_PROBLEM)
        return []
    try:
        data.decode("cp932")
    except UnicodeDecodeError:
        problems.append(ENCODING_PROBLEM)
        return []
    if b"\t" in data:
        problems.append(SPACE_PROBLEM)
    teams: list[Team] = []
    codes = {v[0]: k for k, v in bp00_export.TEAM_NAMES.items()}
    section = ""
    for no, raw in enumerate(data.replace(b"\r\n", b"\n").split(b"\n"), 1):
        text = raw.decode("cp932")
        if "　" in text and not text.startswith(";"):
            problems.append(f"{no} 行目：{SPACE_PROBLEM}")
            continue
        if text.startswith(";"):
            head = text[1:].split()
            section = head[0] if head and head[0] in ("チーム名", "UNIFORM", "監督", "野手", "投手") else section
            continue
        if not text.strip():
            continue
        line = strip_extra(raw)
        if section == "チーム名":
            name = text.split()[0]
            if name not in codes:
                problems.append(f"{no} 行目：球団名 {name} が分かりません（{'・'.join(codes)} のどれか）")
                teams.append(Team("?", no))
            else:
                teams.append(Team(codes[name], no))
            section = ""
        elif not teams:
            problems.append(f"{no} 行目：球団の見出しより前にデータがあります")
        elif section == "監督":
            teams[-1].manager = (no, line)
        elif section == "野手":
            teams[-1].fielders.append((no, line))
        elif section == "投手":
            teams[-1].pitchers.append((no, line))
    return teams


def bad_value(where: str, item: str, value: object, allowed: str) -> str:
    return f"{where}：{item} の値「{value}」は使えません（{allowed}）"


def grade_value(ch: str, table: list[str], where: str, item: str, problems: list[str]) -> int:
    if ch in table:
        return table.index(ch)
    problems.append(bad_value(where, item, ch, '・'.join(table)))
    return 0


def to_int(text: str, where: str, item: str, allowed: str, problems: list[str]) -> int:
    try:
        return int(text)
    except ValueError:
        problems.append(bad_value(where, item, text.strip(), allowed))
        return 0


def encode_name(name: str, where: str, reverse: dict[str, int], pad: int, problems: list[str]) -> bytes:
    if not name or len(name) > 5:
        problems.append(f"{where}：選手名は 5 文字までです（{name}）")
        return bytes([pad]) * 5
    bad = [c for c in name if c not in reverse]
    if bad:
        problems.append(f"{where}：ゲームで使えない文字があります：{''.join(bad)}（{name}）")
        return bytes([pad]) * 5
    return bytes(reverse[c] for c in name).ljust(5, bytes([pad]))


def col(line: bytes, start: int, end: int | None = None) -> str:
    return line[start:(start + 1 if end is None else end)].decode("cp932", "replace").strip()


def check_gaps(line: bytes, gaps: tuple[int, ...], where: str, problems: list[str]) -> None:
    """項目の間が空白でなければ、値の桁がずれている。"""
    bad = [c for c in gaps if line[c] != 0x20]
    if bad:
        problems.append(f"{where}：列の位置がずれています（{bad[0] + 1} 文字目付近）")


def parse_fielder(no: int, code: str, line: bytes, grades: dict, reverse: dict, pad: int, problems: list[str]) -> dict:
    where = f"{no} 行目（{code} 野手）"
    if len(line) != bp00_export.FIELDER_LEN:
        problems.append(f"{where}：列の位置がずれています（行の長さ {len(line)}、正しくは {bp00_export.FIELDER_LEN}）")
        return {}
    check_gaps(line, FIELDER_GAPS, where, problems)
    g, pg = grades["grade"], grades["pos_grade"]
    bats = col(line, 19)
    ftype = col(line, 22)
    if bats not in ("B", "R", "L"):
        problems.append(bad_value(where, "打席", bats, "B・R・L"))
    if ftype not in ("S", "P"):
        problems.append(bad_value(where, "タイプ", ftype, "S・P"))
    out = {"mark": col(line, 0), "name_raw": encode_name(col(line, 2, 18), where, reverse, pad, problems), "name": col(line, 2, 18),
           "b0": (("B", "R", "L").index(bats) if bats in ("B", "R", "L") else 0) * 2 + (ftype == "P"),
           "defense": [grade_value(col(line, c), pg, where, f"守備力（{DEF_NAMES[k]}）", problems) for k, c in DEF_COLS.items()]}
    for key, c in zip(("arm", "run", "eye", "record", "stamina", "contact", "power"), (38, 41, 44, 47, 50, 53, 56)):
        out[key] = grade_value(col(line, c), g, where, ABILITY_NAMES[key], problems)
    for key, (a, b) in (("clutch", (57, 60)), ("vs_left", (60, 63))):
        out[key] = to_int(col(line, a, b), where, ABILITY_NAMES[key], "−2〜+5", problems)
        if not -2 <= out[key] <= 5:
            problems.append(bad_value(where, ABILITY_NAMES[key], out[key], "−2〜+5"))
    out["index"] = to_int(col(line, 63, 68), where, "打撃指数", "0〜2559", problems)
    if not 0 <= out["index"] <= 2559:
        problems.append(bad_value(where, "打撃指数", out["index"], "0〜2559"))
    return out


def parse_pitcher(no: int, code: str, line: bytes, grades: dict, reverse: dict, pad: int, problems: list[str], warnings: list[str]) -> dict:
    where = f"{no} 行目（{code} 投手）"
    if len(line) != bp00_export.PITCHER_LEN:
        problems.append(f"{where}：列の位置がずれています（行の長さ {len(line)}、正しくは {bp00_export.PITCHER_LEN}）")
        return {}
    check_gaps(line, PITCHER_GAPS, where, problems)
    if line[:1] != b"P":
        problems.append(f"{where}：行頭が P ではありません")
    throw = col(line, 19, 21)
    if throw in ("Rs", "Ls"):
        warnings.append(f"{where}：{throw} はゲームに無いため {throw[0]}u（下手投げ）にします")
        throw = throw[0] + "u"
    if throw not in ("R", "Ru", "L", "Lu"):
        problems.append(bad_value(where, "投法", throw, "R・Ru・L・Lu"))
        throw = "R"
    ptype = col(line, 22, 24)
    if ptype not in ("A", "A+", "B", "B+", "C", "D"):
        problems.append(bad_value(where, "タイプ", ptype, "A・A+・B・B+・C・D"))
        ptype = "C"
    speed_range = f"{bp00_export.SPEED_MIN}〜{bp00_export.SPEED_MAX}"
    speed = to_int(col(line, 25, 29), where, "球速", speed_range, problems)
    if speed % 2:
        warnings.append(f"{where}：球速 {speed} はゲームでは {speed - 1} になります")
        speed -= 1
    if not bp00_export.SPEED_MIN <= speed <= bp00_export.SPEED_MAX:
        problems.append(f"{where}：球速は {bp00_export.SPEED_MIN}〜{bp00_export.SPEED_MAX} km/h（2 km/h 刻み）で入れてください")
    out = {"name_raw": encode_name(col(line, 2, 18), where, reverse, pad, problems), "name": col(line, 2, 18),
           "throw": ("R", "Ru", "L", "Lu").index(throw), "type": ("A", "A+", "B", "B+", "C", "D").index(ptype), "speed": speed}
    for key, c in zip(("kire", "control", "stability", "quality", "technique", "stamina"), (31, 34, 37, 40, 43, 46)):
        out[key] = grade_value(col(line, c), grades["grade"], where, ABILITY_NAMES[key], problems)
    out["recovery"] = to_int(col(line, 48, 51), where, ABILITY_NAMES["recovery"], "0〜255", problems)
    out["stamina_index"] = to_int(col(line, 51, 56), where, ABILITY_NAMES["stamina_index"], "0〜255", problems)
    for key in ("recovery", "stamina_index"):
        if not 0 <= out[key] <= 255:
            problems.append(bad_value(where, ABILITY_NAMES[key], out[key], "0〜255"))
    return out


def parse_manager(no: int, code: str, line: bytes, layout: dict, reverse: dict, pad: int, problems: list[str], warnings: list[str]) -> dict:
    where = f"{no} 行目（{code} 監督）"
    cells = line.decode("cp932").split()
    if len(cells) != 10:
        problems.append(f"{where}：名前と 9 項目が必要です（{len(cells)} 項目）")
        return {}
    polarity = layout["teams"]["header"]["manager_flags"]["polarity_one_means_plus"]
    flags = []
    for k, item in enumerate(MANAGER_ITEMS):
        v = to_int(cells[1 + k], where, item, "−2〜+2", problems)
        if not -2 <= v <= 2:
            problems.append(bad_value(where, item, v, "−2〜+2"))
        if v not in (1, -1):
            warnings.append(f"{where}：監督の {item}「{v}」はゲームでは {'+1' if v > 0 else '−1'} になります")
        flags.append(1 if (v > 0) == polarity[k] else 0)
    return {"name_raw": encode_name(cells[0], where, reverse, pad, problems), "name": cells[0], "flags": flags}


def slot_order(team: Team, parsed: list[dict], league: str, problems: list[str]) -> tuple[list[dict], list[int]]:
    """テキストの野手の並び → 名前の枠の順と打順の値。bp00_export.ordered_fielders の逆。"""
    where = f"{team.line} 行目（{team.code}）"
    starters = [p for p in parsed if p["mark"] != "-"]
    bench = [p for p in parsed if p["mark"] == "-"]
    if parsed[:len(starters)] != starters:
        problems.append(f"{where}：守備位置のある野手が先頭に並んでいません")
    marks = [p["mark"] for p in starters]
    need = 8 if league == "central" else 9
    if len(starters) != need:
        problems.append(f"{where}：スタメンは {need} 人のはずが {len(starters)} 人")
    want = set("23456789") | ({"D"} if league == "pacific" else set())
    if set(marks) != want or len(set(marks)) != len(marks):
        problems.append(f"{where}：守備位置が足りないか重なっています（{' '.join(marks)}）")
    if any(not p["defense"][0] for p in starters if p["mark"] == "2"):
        problems.append(f"{where}：捕手の守備力の値がありません")
    lineup = [0 if m == "D" else int(m) - 1 for m in marks if m == "D" or m.isdigit()]
    if league == "central":
        return starters + bench[-1:] + bench[:-1], (lineup + [0])[:9]
    return starters + bench, lineup


def parse(data: bytes, layout: dict) -> Result:
    charset, pad = hspbs.load_charset()
    reverse = {v: k for k, v in charset.items()}
    problems: list[str] = []
    warnings: list[str] = []
    teams = split_teams(data, problems, warnings)
    order = layout["teams"]["order"]
    seen = [t.code for t in teams]
    for meta in order:
        if seen.count(meta["code"]) != 1:
            problems.append(f"球団 {meta['code']} が {seen.count(meta['code'])} 回あります（1 回のはず）")
    extra = [c for c in seen if c not in {m["code"] for m in order} and c != "?"]
    if extra:
        problems.append(f"余分な球団：{'・'.join(extra)}")
    league = {m["code"]: m["league"] for m in order}
    out: dict[str, dict] = {}
    for team in teams:
        if team.code == "?":
            continue
        where = f"{team.line} 行目（{team.code}）"
        if len(team.fielders) != 16:
            problems.append(f"{where}：野手は 16 人のはずが {len(team.fielders)} 人")
        if len(team.pitchers) != 12:
            problems.append(f"{where}：投手は 12 人のはずが {len(team.pitchers)} 人")
        if team.manager is None:
            problems.append(f"{where}：監督の行がありません")
            continue
        n_before = len(problems)
        if len(team.pitchers) == 12:
            no, dropped = team.pitchers[SKIP_PITCHER_ROW]
            if col(dropped, 2, 18) != "-":
                warnings.append(f"{no} 行目（{team.code}）：投手の 6 人目 {col(dropped, 2, 18)} はインポートしません（ゲームの投手は 11 人）")
        manager = parse_manager(*team.manager[:1], team.code, team.manager[1], layout, reverse, pad, problems, warnings)
        fielders = [parse_fielder(no, team.code, ln, layout["grades"], reverse, pad, problems) for no, ln in team.fielders]
        pitchers = [parse_pitcher(no, team.code, ln, layout["grades"], reverse, pad, problems, warnings)
                    for k, (no, ln) in enumerate(team.pitchers) if k != SKIP_PITCHER_ROW]
        if len(problems) > n_before or len(team.fielders) != 16 or len(team.pitchers) != 12:
            continue
        slots, lineup = slot_order(team, fielders, league[team.code], problems)
        names = [p["name"] for p in slots + pitchers]
        dup = sorted({n for n in names if names.count(n) > 1})
        if dup:
            warnings.append(f"{where}：同じ名前の選手がいます（{'・'.join(dup)}）。ゲームで見分けにくくなります")
        out[team.code] = {"slots": slots, "lineup": lineup, "pitchers": pitchers, "manager": manager}
    return Result(out, problems, warnings)


SIDECAR_SCHEMA = "retroux-bpb-sidecar/0.1"
INDEX_RULE = ("index-import/1（WI-0118、2026-12-23。output/io/20261223-wi0118-import-index-spec.md）：開幕前は野手の今の打撃指数を基準"
              "（byte 14・15）と同じにする。基準は sidecar（同じ選手・未編集）→ 書き換えた欄の値 → 土台の同じ選手の基準 → 欄の値の順。"
              "投手のスタミナ指数は 200。シーズン途中は、欄の値が土台の今の整数と違う野手の今（byte 12・13）だけを書き、基準は書かない")
INDEX_NORMALIZATION_RULE = "廃止（index-import/1 に置き換えた。2026-12-23、WI-0118）"
OPENING_STAMINA = 200    # 年度更新で投手のスタミナ指数（byte 7）を 200 にする（01:$D865。調査報告 §1、confirmed）
DIGITS_MAX = 99          # byte 13・15（1 の位×10＋端数）の範囲。実機のセーブで 0〜99（WI-0118 の詳細仕様 §7）
SOURCE_TEXT = {"sidecar": "エクスポートの元の基準", "edited": "書き換えた指数", "save": "このセーブの基準", "bp00": "データの指数",
               "kept": "そのまま", "current_only": "今の調子だけ変更"}


@dataclass(frozen=True)
class KnownFielder:
    """照合先（sidecar か土台）の野手。pos は枠（sidecar では書き出したときの枠）。idx は byte 12〜15。"""
    team: int
    pos: int
    name_raw: bytes
    ability: bytes
    idx: bytes


def index_of(hi: int, lo: int) -> int:
    """byte 12・13（または 14・15）→ 画面の整数（端数は切り捨て）。"""
    return hi * 10 + lo // 10


def index_pair(value: int) -> bytes:
    """欄の整数 → 十の位・1 の位×10（端数 0）。"""
    return bytes([value // 10, value % 10 * 10])


def valid_index(idx: bytes) -> bool:
    return len(idx) == 4 and idx[1] <= DIGITS_MAX and idx[3] <= DIGITS_MAX


def save_fielders(base: bytes, layout: dict) -> list[KnownFielder]:
    """土台の野手（照合先）。byte 13・15 が範囲の外の枠は照合先にしない（その値を広げない）。"""
    tl = layout["teams"]
    out = []
    for ti in range(tl["count"]):
        top = hspbs.team_offset(layout, ti)
        for i in range(tl["fielders"]["count"]):
            o = top + tl["fielders"]["offset"] + i * tl["fielders"]["record_length"]
            n = top + tl["names"]["offset"] + i * 5
            k = KnownFielder(ti, i, bytes(base[n:n + 5]), bytes(base[o:o + 12]), bytes(base[o + 12:o + 16]))
            if valid_index(k.idx):
                out.append(k)
    return out


def sibling_sidecar(text: pathlib.Path) -> pathlib.Path | None:
    """<名前>.bp00.txt の隣の <名前>.sidecar.json（エクスポートがセットで作るもの）。無ければ None。"""
    stem = text.name[: -len(".bp00.txt")] if text.name.lower().endswith(".bp00.txt") else text.stem
    cand = text.with_name(f"{stem}.sidecar.json")
    return cand if cand.is_file() else None


def read_sidecar(path: pathlib.Path | None, layout: dict) -> tuple[list[KnownFielder] | None, dict]:
    """sidecar の野手（照合先）と、記録に残す情報。使えなければ（無い・形式が違う・壊れている）None。Import は止めない。"""
    if path is None:
        return None, {"used": False, "status": "none"}
    info: dict = {"used": False, "name": path.name}
    try:
        raw = path.read_bytes()
        info["sha256"] = hashlib.sha256(raw).hexdigest()
        doc = json.loads(raw.decode("utf-8-sig"))
    except (OSError, UnicodeDecodeError, ValueError, RecursionError, MemoryError) as exc:   # 深い入れ子の JSON は RecursionError
        return None, info | {"status": "unreadable", "detail": type(exc).__name__}
    if not isinstance(doc, dict) or doc.get("schema") != SIDECAR_SCHEMA:
        return None, info | {"status": "schema", "detail": str(doc.get("schema") if isinstance(doc, dict) else type(doc).__name__)}
    teams = doc.get("teams") if "teams" in doc else [{"team": doc.get("team"), "players": doc.get("players")}]
    code_to_index = {m["code"]: k for k, m in enumerate(layout["teams"]["order"])}
    charset, pad = hspbs.load_charset()
    reverse = {v: k for k, v in charset.items()}
    out: list[KnownFielder] = []
    invalid = 0
    try:
        for t in teams:
            ti = code_to_index.get(t["team"]["code"])
            for p in t["players"]:
                if p.get("role") != "fielder":
                    continue
                problems: list[str] = []
                rec = bytes.fromhex(p["raw"])
                name_raw = encode_name(p["name"], "sidecar", reverse, pad, problems)
                slot = p["slot"]
                if ti is None or problems or len(rec) != 16 or not isinstance(slot, int) or not 0 <= slot < 16 or not valid_index(rec[12:16]):
                    invalid += 1
                    continue
                out.append(KnownFielder(ti, slot, name_raw, rec[:12], rec[12:16]))
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        return None, info | {"status": "broken", "detail": type(exc).__name__}
    if not out:
        return None, info | {"status": "empty", "invalid": invalid}
    src = doc.get("input")
    src_sha = src.get("sha256") if isinstance(src, dict) else None
    return out, info | {"used": True, "status": "ok", "fielders": len(out), "invalid": invalid,
                        "input_sha256": src_sha if isinstance(src_sha, str) else None}


def find_same(known: list[KnownFielder], team: int, pos: int, name_raw: bytes, ability: bytes) -> KnownFielder | None:
    """同じ選手（WI-0118 の詳細仕様 §3）。A：同じ球団・同じ枠・同じ名前（能力の編集は同じ選手）。
    B：全球団で名前と能力が同じ選手がちょうど 1 人。決められなければ None（引き継がない）。"""
    same_pos = [k for k in known if k.team == team and k.pos == pos and k.name_raw == name_raw]
    if len(same_pos) == 1:
        return same_pos[0]
    unique = [k for k in known if k.name_raw == name_raw and k.ability == ability]
    return unique[0] if len(unique) == 1 else None


def fielder_record(f: dict) -> bytes:
    """取り込む野手の能力のバイト（byte 0〜11）。"""
    return bytes([f["b0"], *f["defense"], f["arm"], f["run"] << 3 | f["eye"], f["record"] << 3 | f["stamina"], f["contact"] << 3 | f["power"],
                  (f["clutch"] + 2) << 3 | (f["vs_left"] + 2)])


def match_all(known: list[KnownFielder] | None, parsed: dict[str, dict], layout: dict) -> dict[tuple[int, int], KnownFielder]:
    """取り込む全野手の（球団, 枠）→ 同じ選手（find_same の A・B）。A（同じ枠・同じ名前）を先に決め、
    B（全球団で一意な名前・能力）は、A で決まった照合先と、ほかの枠と取り合う照合先を使わない（決められない）。"""
    if not known:
        return {}
    rows = [(ti, i, bytes(f["name_raw"]), fielder_record(f)) for ti, meta in enumerate(layout["teams"]["order"])
            for i, f in enumerate(parsed[meta["code"]]["slots"])]
    found: dict[tuple[int, int], KnownFielder] = {}
    for ti, i, name, _ in rows:
        same_pos = [k for k in known if k.team == ti and k.pos == i and k.name_raw == name]
        if len(same_pos) == 1:
            found[(ti, i)] = same_pos[0]
    taken = {id(k) for k in found.values()}
    by_key: dict[tuple[int, int], KnownFielder] = {}
    for ti, i, name, ability in rows:
        if (ti, i) in found:
            continue
        unique = [k for k in known if k.name_raw == name and k.ability == ability]
        if len(unique) == 1 and id(unique[0]) not in taken:
            by_key[(ti, i)] = unique[0]
    claims: dict[int, int] = {}
    for k in by_key.values():
        claims[id(k)] = claims.get(id(k), 0) + 1
    return found | {key: k for key, k in by_key.items() if claims[id(k)] == 1}


def opening_base(v: int, mine: KnownFielder | None, from_sidecar: bool) -> tuple[bytes, str]:
    """開幕前の基準（byte 14・15）と、その出どころ（§5 の表）。"""
    if mine is not None and from_sidecar:
        return (mine.idx[2:4], "sidecar") if index_of(mine.idx[0], mine.idx[1]) == v else (index_pair(v), "edited")
    if mine is not None:
        if v in (index_of(mine.idx[0], mine.idx[1]), index_of(mine.idx[2], mine.idx[3])):
            return mine.idx[2:4], "save"
        return index_pair(v), "edited"
    return index_pair(v), "bp00"


def apply(base: bytes, parsed: dict[str, dict], layout: dict, season_start: bool = False,
          sidecar: list[KnownFielder] | None = None, plan: dict | None = None) -> tuple[bytes, list[dict]]:
    """変わる場所だけを書いた複製と、変えた項目の一覧を返す。

    打撃指数とスタミナ指数（WI-0118、output/io/20261223-wi0118-import-index-spec.md）：
    - 開幕前（season_start）：野手の今（byte 12・13）＝基準（byte 14・15）。基準は opening_base の順で決める。投手の byte 7＝200
    - シーズン途中：欄の値が土台の今の整数と違う野手だけ、今を欄の値から作る（byte 14・15 は書かない）。同じなら byte 12〜15 を書かない
    plan に渡した辞書へ、枠ごとの出どころの数（counts）・欄の値と違う値を書いた枠（adjusted）・読み直しで期待する内容（expected）を入れる。
    """
    data = bytearray(base)
    by_sidecar = match_all(sidecar, parsed, layout) if season_start else {}
    by_save = match_all(save_fielders(base, layout), parsed, layout) if season_start else {}
    tl = layout["teams"]
    changes: list[dict] = []
    counts: dict[str, int] = {}
    unmatched = 0   # sidecar があるのに照合できなかった野手（sidecar を渡したときだけ数える）
    adjusted: list[dict] = []
    expected = {code: dict(t, slots=[dict(f) for f in t["slots"]], pitchers=[dict(p) for p in t["pitchers"]]) for code, t in parsed.items()}

    def put(offset: int, value: bytes, team: str, what: str) -> None:
        old = bytes(data[offset:offset + len(value)])
        if old != value:
            data[offset:offset + len(value)] = value
            changes.append({"team": team, "item": what, "offset": f"0x{offset:04X}", "old": old.hex(" "), "new": value.hex(" ")})

    for ti, meta in enumerate(tl["order"]):
        code = meta["code"]
        t = parsed[code]
        top = hspbs.team_offset(layout, ti)
        names = tl["names"]["offset"]
        put(top + tl["header"]["lineup_positions"]["offset"], bytes(t["lineup"]), code, "打順の守備位置")
        put(top + tl["header"]["manager_flags"]["offset"], bytes(t["manager"]["flags"]), code, "監督の値")
        put(top + names + 27 * 5, t["manager"]["name_raw"], code, "監督の名前")
        for i, f in enumerate(t["slots"]):
            o = top + tl["fielders"]["offset"] + i * tl["fielders"]["record_length"]
            put(top + names + i * 5, f["name_raw"], code, f"野手 {i} の名前")
            put(o, fielder_record(f), code, f"野手 {i} {f['name']} の能力")
            v = f["index"]
            if season_start:
                mine = by_sidecar.get((ti, i))
                unmatched += bool(sidecar) and mine is None
                pair, source = opening_base(v, mine, True) if mine is not None else opening_base(v, by_save.get((ti, i)), False)
                put(o + 12, pair + pair, code, f"野手 {i} {f['name']} の指数（開幕前：今＝基準、{SOURCE_TEXT[source]}）")
                written = index_of(pair[0], pair[1])
            elif v != index_of(base[o + 12], base[o + 13]):
                source = "current_only"
                put(o + 12, index_pair(v), code, f"野手 {i} {f['name']} の指数（今の調子だけ。基準は変えない）")
                written = v
            else:
                source, written = "kept", v
            counts[source] = counts.get(source, 0) + 1
            if written != v:
                adjusted.append({"team": code, "slot": i, "name": f["name"], "role": "fielder", "given": v, "written": written, "source": source})
                expected[code]["slots"][i]["index"] = written
        for i, p in enumerate(t["pitchers"]):
            o = top + tl["pitchers"]["offset"] + i * tl["pitchers"]["record_length"]
            put(top + names + (16 + i) * 5, p["name_raw"], code, f"投手 {i} の名前")
            stamina = OPENING_STAMINA if season_start else p["stamina_index"]
            r = bytes([p["throw"], p["type"], (p["speed"] - 120) // 2, p["kire"] << 3 | p["control"], p["stability"] << 3 | p["quality"],
                       p["technique"] << 3 | p["stamina"], p["recovery"], stamina])
            put(o, r, code, f"投手 {i} {p['name']} の能力")
            if stamina != p["stamina_index"]:
                adjusted.append({"team": code, "slot": 16 + i, "name": p["name"], "role": "pitcher", "given": p["stamina_index"],
                                 "written": stamina, "source": "opening_stamina"})
                expected[code]["pitchers"][i]["stamina_index"] = stamina
    if plan is not None:
        plan.update(counts=counts, adjusted=adjusted, expected=expected, sidecar_unmatched=unmatched)
    return bytes(data), changes


def check_index_bytes(base: bytes, new: bytes, layout: dict, season_start: bool) -> None:
    """書いた後の打撃指数・スタミナ指数の検査（WI-0118 の詳細仕様 §7）。外れたら書かない。"""
    tl = layout["teams"]
    for ti in range(tl["count"]):
        top = hspbs.team_offset(layout, ti)
        for i in range(tl["fielders"]["count"]):
            o = top + tl["fielders"]["offset"] + i * tl["fielders"]["record_length"]
            if any(new[o + k] != base[o + k] and new[o + k] > DIGITS_MAX for k in (13, 15)):   # 書いたバイトだけ（土台の値は問わない）
                raise stopped(f"打撃指数の 1 の位の値が範囲の外：球団 {ti} 枠 {i}")
            if season_start and new[o + 12:o + 14] != new[o + 14:o + 16]:
                raise stopped(f"開幕前なのに今の打撃指数と基準が違う：球団 {ti} 枠 {i}")
            if not season_start and new[o + 14:o + 16] != base[o + 14:o + 16]:
                raise stopped(f"シーズン途中なのに基準の打撃指数が変わる：球団 {ti} 枠 {i}")
        if season_start:
            for i in range(tl["pitchers"]["count"]):
                o = top + tl["pitchers"]["offset"] + i * tl["pitchers"]["record_length"]
                if new[o + 7] != OPENING_STAMINA:
                    raise stopped(f"開幕前なのにスタミナ指数が {OPENING_STAMINA} でない：球団 {ti} 投手 {i}")


def allowed_ranges(layout: dict, with_display: bool = False, with_colors: bool = False, with_modes: bool = False,
                   with_stadiums: bool = False) -> list[tuple[int, int]]:
    """書いてよいバイトの範囲（ファイルの位置）。表示の文字（+1）は with_display のとき（--team-display を渡したとき）だけ。
    ユニフォームの色（+2）は with_colors のとき（/2 の JSON に色があるとき）だけ。"""
    tl = layout["teams"]
    h = tl["header"]
    out = []
    for ti in range(tl["count"]):
        top = hspbs.team_offset(layout, ti)
        out.append((top + h["lineup_positions"]["offset"], top + h["lineup_positions"]["offset"] + 9))
        out.append((top + h["manager_flags"]["offset"], top + h["manager_flags"]["offset"] + 9))
        out.append((top + tl["names"]["offset"], top + tl["names"]["offset"] + 5 * 28))
        for i in range(tl["fielders"]["count"]):
            o = top + tl["fielders"]["offset"] + i * tl["fielders"]["record_length"]
            out.append((o, o + 16))  # byte 15（基準の打撃指数の 1 の位×10＋端数）も書く（WI-0118。値の範囲は check_index_bytes）
        for i in range(tl["pitchers"]["count"]):
            o = top + tl["pitchers"]["offset"] + i * tl["pitchers"]["record_length"]
            out.append((o, o + 8))
        if with_display:
            out.append((top + team_display.OFFSET, top + team_display.OFFSET + 1))  # 表示の文字
        if with_colors:
            out.append((top + team_display.COLOR_OFFSET, top + team_display.COLOR_OFFSET + 1))  # ユニフォームの色
        if with_modes:
            out.append((top + team_display.MODE_OFFSET, top + team_display.MODE_OFFSET + 1))  # モード
        if with_stadiums:
            out.append((top + team_display.STADIUM_OFFSET, top + team_display.STADIUM_OFFSET + 1))  # 球場のタイプ
    return out


def league_ranges(layout: dict) -> list[tuple[int, int]]:
    """延長の上限の 2 バイト（球団のブロックの外。/3 の leagues を渡したときだけ書いてよい）。"""
    return [(o, o + 1) for o in team_display.league_offsets(layout).values()]


def check_layout(layout: dict) -> None:
    """書き込みの前に、構造定義の球団データのバンクと位置を確かめる（WI-0065）。

    - 球団データのバンクが WRITE_BANK（実測で確かめたバンク 0）でなければ書かない
    - 書いてよい範囲は、すべて球団のブロック（バンク WRITE_BANK の中）に収まっていること"""
    tl = layout["teams"]
    if tl.get("bank") != WRITE_BANK:
        raise stopped(f"構造定義の球団データがバンク {tl.get('bank')!r}（確かめたのはバンク {WRITE_BANK}）")
    try:
        blocks = [(hspbs.team_offset(layout, ti), hspbs.team_offset(layout, ti) + tl["stride"]) for ti in range(tl["count"])]
        ranges = allowed_ranges(layout, with_display=True, with_colors=True, with_modes=True, with_stadiums=True)  # 見出しも球団のブロックの中にあること
        leagues = league_ranges(layout)
    except hspbs.DecodeError as exc:
        raise stopped(f"構造定義の位置が WRAM に収まらない：{exc}") from exc
    bank_lo = WRITE_BANK * layout["wram"]["bank_size"]
    for lo, hi in ranges:
        if not any(a <= lo and hi <= b for a, b in blocks) or not bank_lo <= lo < hi <= bank_lo + layout["wram"]["bank_size"]:
            raise stopped(f"書いてよい範囲 0x{lo:04X}〜0x{hi:04X} が球団のブロックの外")
    for lo, hi in leagues:  # 延長の上限は球団のブロックの外。バンク 0 にあり、球団のブロックと重ならないこと
        if any(a < hi and lo < b for a, b in blocks) or not bank_lo <= lo < hi <= bank_lo + layout["wram"]["bank_size"]:
            raise stopped(f"延長の上限の位置 0x{lo:04X} が想定と違う")


def outside_allowed(base: bytes, new: bytes, layout: dict, with_display: bool = False, with_colors: bool = False,
                    with_modes: bool = False, with_stadiums: bool = False, with_league: bool = False) -> list[int]:
    ranges = allowed_ranges(layout, with_display, with_colors, with_modes, with_stadiums) + (league_ranges(layout) if with_league else [])
    return [i for i, (a, b) in enumerate(zip(base, new)) if a != b and not any(lo <= i < hi for lo, hi in ranges)]


output_files = import_output.output_files
partial_of = import_output.partial_of


def check_out_path(out: pathlib.Path, base: pathlib.Path) -> None:
    res = out.resolve()
    if res == base.resolve():
        raise stopped("保存先が元のセーブと同じ")
    if any(res.is_relative_to(p.resolve()) for p in PROTECTED):
        raise stopped(f"原本・実プレイの場所：{out}")
    found = import_output.leftovers(out)
    if found:
        lines = [f"保存先にファイルがすでにあります（上書きしません）：{t}" for t in found]
        if import_output.lock_of(out).exists() or not out.exists():
            lines.append("前回の保存が途中で止まった跡があります。別の保存先を選ぶか、ヘルプの「途中で止まったとき」を見てください")
        raise ImportFailed(lines)


def verify_by_export(new: bytes, parsed: dict[str, dict], layout: dict) -> None:
    """書いた結果を Export の読み出しで読み直し、入力の値と比べる（apply のビットの詰め方の誤りも見つかる）。"""
    info = {"path": "verify", "format": "battery-sav", "size": len(new), "sha256": "-", "wram_sha256": "-"}
    try:
        again = parse(bp00_export.build_all(new, None, SKIP_PITCHER_ROW, info)[0], layout)
    except bp00_export.ExportError as exc:
        raise stopped(f"書いた結果を読み直せない：{exc}") from exc
    if again.problems:
        raise stopped(f"書いた結果の読み直しで問題：{again.problems[0]}")
    bad = [code for code in parsed if again.teams[code] != parsed[code]]
    if bad:
        raise stopped(f"書いた結果が入力と違う：{'・'.join(bad)}")


def write_atomic(out: pathlib.Path, new: bytes, base_path: pathlib.Path, base_sha256: str, report: dict) -> None:
    """出力・控え・記録の 3 つを、そろって置くか、1 つも置かないかのどちらかにする（WI-0065）。

    控えは土台を読み直して作り、最初に読んだときのハッシュと比べる（読んだ後に土台が変わっていれば止める）。
    出力先の排他的な確保・上書きしない置き方・失敗の後の片付けは import_output.write_outputs（2026-12-01）。土台は読むだけ。"""
    base_now = base_path.read_bytes()
    if hashlib.sha256(base_now).hexdigest() != base_sha256:
        raise stopped(f"元のセーブが読んだ後に変わった：{base_path}")
    def verify_out(tmp: pathlib.Path) -> None:
        wram, _ = hspbs.load_wram(tmp)
        if wram != new:
            raise stopped("セーブとして読み直した結果が書いた内容と違う")

    try:
        import_output.write_outputs(out, new, base_now, report, verify_out)
    except import_output.OutputError as exc:
        raise ImportFailed(exc.problems) from exc


def speed_plan(data: bytes, speed_format: str | None, offset_policy: str,
               current_offset: int | None) -> tuple[bp00_velocity.ImportPlan, bytes, list[str], list[str]]:
    """球速の形式を決め、内部球速形式へ写す（bp00_velocity の判断の表）。形式を決められなければ ImportFailed。"""
    def offset() -> int:
        return current_offset if current_offset is not None else velocity_param.load_offset()
    try:
        plan = bp00_velocity.plan_import(data, speed_format, offset_policy, offset)
    except bp00_velocity.VelocityError as exc:
        raise ImportFailed(exc.problems) from exc
    internal, problems, warnings = bp00_velocity.to_internal(data, plan)
    if plan.legacy_marker:
        warnings.append(f"{plan.metadata_line} 行目：古い形式の球速の印を「ゲーム内の球速」として読みました")
    return plan, internal, problems, warnings


def index_warnings(season_start: bool, plan: dict, sidecar_info: dict) -> list[str]:
    """打撃指数の扱いで、利用者に確かめてほしい点（WI-0118 の詳細仕様 §4・§5）。必要なときだけ出す。"""
    out = []
    if sidecar_info.get("status") in ("unreadable", "schema", "broken", "empty"):
        out.append(f"付属情報（{sidecar_info.get('name')}）は読めないため使いません。打撃指数はデータの値とこのセーブから決めます")
    if not season_start:
        return out
    counts = plan.get("counts", {})
    from_text = counts.get("bp00", 0) + counts.get("edited", 0)
    if sidecar_info.get("used") and plan.get("sidecar_unmatched"):
        out.append(f"付属情報（{sidecar_info.get('name')}）と合わない選手が {plan['sidecar_unmatched']} 人います。"
                   "その選手の基準は、このセーブの同じ選手の値か、データの指数から決めます")
    if not sidecar_info.get("used") and from_text:   # 復元できない項目と補い方を明示する（2026-12-24 の依頼者の判断）
        kept = counts.get("save", 0)
        out.append(f"付属情報（.sidecar.json）が無いため、打撃指数の基準の値（エクスポートした時の基準）は戻せません。"
                   f"{from_text} 人はデータの打撃指数をそのまま基準の値にします"
                   + (f"（このセーブの同じ選手の基準をそのまま使える {kept} 人は除く）" if kept else "")
                   + "。シーズン終了時のエクスポートなら、その時点の調子が基準になります")
    return out


def run(text_path: pathlib.Path, base_path: pathlib.Path, out: pathlib.Path | None,
        display_path: pathlib.Path | None = None, speed_format: str | None = None,
        offset_policy: str = "keep-internal", current_offset: int | None = None,
        sidecar_path: pathlib.Path | None = None) -> dict:
    """speed_format：メタデータの無い旧データの形式（modern／internal）。メタデータがあれば省ける（違えば拒否）。
    offset_policy：現代球速形式で補正値が違うときの扱い。current_offset：いまの補正値（省くと設定ファイルから読む）。
    sidecar_path：エクスポートの sidecar（開幕前の打撃指数の基準に使う。無い・使えなければ None と同じ。WI-0118）。"""
    layout = hspbs.load_layout("PRG0")
    check_layout(layout)
    data = text_path.read_bytes()
    vplan, internal, vproblems, vwarnings = speed_plan(data, speed_format, offset_policy, current_offset)
    parsed = parse(internal, layout)
    if vplan.format == "internal" and parsed.problems:
        vproblems += bp00_velocity.internal_hint(data, lambda: current_offset if current_offset is not None else velocity_param.load_offset())
    if vproblems or parsed.problems:
        raise ImportFailed(parsed.problems + vproblems)
    parsed.warnings[:0] = vwarnings
    display_data = display_path.read_bytes() if display_path is not None else None
    display_values: dict[int, int] = {}
    color_values: dict[int, tuple[int | None, int | None]] = {}
    plan = None
    display_format = None
    if display_data is not None:
        try:
            plan = team_display.parse_plan(display_data, layout)
        except team_display.DisplayError as exc:
            raise ImportFailed(exc.problems) from exc
        display_values, color_values, display_format = plan.letters, plan.colors, plan.format
    try:
        base, info = hspbs.load_wram(base_path)
    except hspbs.DecodeError as exc:
        raise ImportFailed([str(exc)]) from exc
    if info["format"] != "battery-sav":
        raise stopped("反映するセーブが .sav ではない")
    # 安全チェック（WI-0065）：シーズンの途中に、同一性を保証できない選手の変更を書かない
    season = import_safety.season_state(base, layout)
    identity = import_safety.classify(hspbs.decode(base, layout), hspbs.decode_player_stats(base, layout), parsed.teams, base, layout)
    refused = import_safety.problems(season, identity)
    if refused:
        raise ImportFailed(refused)
    opening = season.state == "season_start"
    sidecar, sidecar_info = read_sidecar(sidecar_path, layout) if opening else (None, {"used": False, "status": "not_needed"})
    if not opening and sidecar_path is not None:
        sidecar_info |= {"name": sidecar_path.name}   # シーズン途中は基準を書かないので読まない
    index_plan: dict = {}
    new, changes = apply(base, parsed.teams, layout, opening, sidecar, index_plan)
    display_changes: list[dict] = []
    color_changes: list[dict] = []
    setting_changes: list[dict] = []
    if display_values:
        buf = bytearray(new)
        try:
            display_changes = team_display.apply(buf, display_values, layout)
        except team_display.DisplayError as exc:
            raise ImportFailed(exc.problems) from exc
        color_changes = team_display.apply_colors(buf, color_values, layout)
        setting_changes = team_display.apply_settings(buf, plan, layout)
        new = bytes(buf)
        changes = changes + display_changes + color_changes + setting_changes
    check_index_bytes(base, new, layout, opening)
    stray = outside_allowed(base, new, layout, with_display=bool(display_values), with_colors=bool(color_values),
                            with_modes=bool(plan and plan.modes), with_stadiums=bool(plan and plan.stadiums), with_league=bool(plan and plan.extras))
    if stray:
        raise stopped(f"書いてはいけない場所が変わる：0x{stray[0]:04X} ほか {len(stray)} バイト")
    verify_by_export(new, index_plan["expected"], layout)
    if display_values:
        again = {d.slot: d.raw for d in team_display.read(new, layout)}
        if any(again[slot] != v for slot, v in display_values.items()):
            raise stopped("書いた結果の表示の文字が球団設定と違う")
    if display_values:
        # +2 は 12 球団とも、土台の値と指定から決まる 1 バイトと完全に一致すること（省いた色・ビット 3・7・指定の無い球団は土台のまま）
        for slot, pos in enumerate(team_display.color_offsets(layout)):
            c1, c2 = color_values.get(slot, (None, None))
            old = base[pos]
            want = (old & team_display.COLOR_KEEP_MASK) | ((((old >> 4) & 7) if c1 is None else c1) << 4) | ((old & 7) if c2 is None else c2)
            if new[pos] != want:
                raise stopped(f"書いた結果のユニフォームの色が球団設定と違う：枠 {slot}、0x{new[pos]:02x}、期待 0x{want:02x}")
    if plan is not None:
        # +3・+4 は 12 球団とも、延長の上限は 2 リーグとも、指定どおり（指定の無いものは土台のまま）であること
        for slot in range(layout["teams"]["count"]):
            top = hspbs.team_offset(layout, slot)
            for off, values in ((team_display.MODE_OFFSET, plan.modes), (team_display.STADIUM_OFFSET, plan.stadiums)):
                if new[top + off] != values.get(slot, base[top + off]):
                    raise stopped(f"書いた結果のモード・球場が球団設定と違う：枠 {slot}")
        for lg, o in team_display.league_offsets(layout).items():
            if new[o] != plan.extras.get(lg, base[o]):
                raise stopped(f"書いた結果の延長の上限が球団設定と違う：{lg}")
    players = {(c["team"], c["item"].split(" の")[0]) for c in changes
               if c["item"] not in ("表示の文字", "ユニフォームの色", "モード", "球場のタイプ", "延長の上限")}  # 球団・リーグの設定は選手・監督の組に数えない
    report = {"importer": IMPORTER_VERSION, "created_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
              "text": {"name": text_path.name, "sha256": hashlib.sha256(data).hexdigest()},
              "base": {"name": base_path.name, "sha256": hashlib.sha256(base).hexdigest()},
              "result_sha256": hashlib.sha256(new).hexdigest(), "changed_bytes": sum(a != b for a, b in zip(base, new)),
              "changed_items": len(changes), "changed_groups": len(players), "written": out is not None,
              "warnings": parsed.warnings + index_warnings(opening, index_plan, sidecar_info),
              "changes": changes,
              "team_display": None if display_data is None else {
                  "name": display_path.name, "sha256": hashlib.sha256(display_data).hexdigest(),
                  "format": display_format, "requested": len(display_values), "changed": len(display_changes),
                  "after": {d.id: d.letter for d in team_display.read(new, layout)},
                  "colors_requested": len(color_values), "colors_changed": len(color_changes),
                  "colors_after": {d.id: [d.color1, d.color2] for d in team_display.read(new, layout)},
                  "settings_requested": {"modes": len(plan.modes), "stadiums": len(plan.stadiums), "leagues": len(plan.extras)} if plan else None,
                  "settings_changed": len(setting_changes) if display_values else 0,
                  "settings_after": {"teams": {d.id: {"mode": d.mode, "stadium": d.stadium} for d in team_display.read(new, layout)},
                                     "leagues": team_display.read_leagues(new, layout)}},
              "speed": vplan.as_dict(),
              "index_normalization": {"rule": INDEX_NORMALIZATION_RULE, "applied": 0, "slots": []},   # 記録を読む側の互換のため残す
              "index_policy": {"rule": INDEX_RULE, "phase": "opening" if opening else "in_season", "counts": index_plan["counts"],
                               "adjusted": index_plan["adjusted"], "sidecar": sidecar_info},
              "safety": {"season_state": season.state, "season_reasons": season.reasons, "season_values": season.values,
                         "slot_changes": [vars(c) for c in identity if c.kind != "same"]}}
    if out is not None:
        check_out_path(out, base_path)
        write_atomic(out, new, base_path, info["sha256"], report)
    return report


def _log_failure(iolog: io_eventlog.IoLog, args: argparse.Namespace, refs: dict, exc: BaseException,
                 problems: list[str], left: bool) -> None:
    """拒否・失敗を記録する。理由の文（選手の名前を含みうる）は書かず、件数だけを残す。例外は出さない。"""
    refused = isinstance(exc, ImportFailed)
    result = "refused" if refused else "failed"
    if args.out is None:
        event, operation = "system.import_checked", "import_check"
    else:
        event, operation = ("system.import_refused" if refused else "system.import_failed"), "import_write"
    io_eventlog.print_notice(iolog.record(
        event, operation, result,
        lambda: refs | {"reason": "refused" if refused else type(exc).__name__, "problem_count": len(problems), "leftovers": left},
        save=args.base, save_sha256=lambda: refs["base"]["sha256"]))


def _log_success(iolog: io_eventlog.IoLog, args: argparse.Namespace, refs: dict, report: dict) -> None:
    """成功を記録する。Import の中身の正本は .import.json（ここには件数・ハッシュ・パスだけ）。例外は出さない。"""
    def build() -> dict:
        body = refs | io_eventlog.import_summary(report)
        if args.out is not None:
            _, _, record = import_output.output_files(args.out)
            body |= {"out": io_eventlog.file_ref(args.out), "record": io_eventlog.file_ref(record), "import_id": report.get("import_id")}
        return body
    event, operation = ("system.import_checked", "import_check") if args.out is None else ("system.import_finished", "import_write")
    io_eventlog.print_notice(iolog.record(event, operation, "ok", build, save=args.base, save_sha256=lambda: refs["base"]["sha256"]))


def _import(args: argparse.Namespace, iolog: io_eventlog.IoLog, refs: dict) -> int:
    try:
        sidecar = None if args.no_sidecar else (args.sidecar or sibling_sidecar(args.text))
        report = run(args.text, args.base, args.out, args.team_display, args.speed_format, args.offset_mismatch, sidecar_path=sidecar)
    except (ImportFailed, OSError, hspbs.DecodeError, KeyError, velocity_param.VelocityParamError) as exc:
        problems = getattr(exc, "problems", [f"{type(exc).__name__}: {exc}"])
        left = any("片付けられない" in p for p in problems)
        print("取り込みませんでした。一部のファイルが残っています（下の一覧）" if left else "取り込みません（何も書いていません）", file=sys.stderr)
        for p in problems:
            print(f"  {p}", file=sys.stderr)
        _log_failure(iolog, args, refs, exc, problems, left)
        return 2
    for c in report["changes"][:args.show]:
        print(f"{c['team']:>2} {c['offset']} {c['item']}: {c['old']} -> {c['new']}")
    print(json.dumps({k: report[k] for k in ("written", "changed_items", "changed_bytes", "result_sha256")} | {"warnings": len(report["warnings"])}, ensure_ascii=False))
    for w in report["warnings"][:args.show]:
        print(f"警告: {w}")
    _log_success(iolog, args, refs, report)
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("text", type=pathlib.Path, nargs="?")
    ap.add_argument("--base", type=pathlib.Path)
    ap.add_argument("--out", type=pathlib.Path)
    ap.add_argument("--show", type=int, default=30, help="差分を何件表示するか")
    ap.add_argument("--team-display", type=pathlib.Path, help="球団の表示の文字・ユニフォームの色・モード・球場・延長の設定（bpp-team-display/1・/2・/3）。省くと土台の値のまま")
    ap.add_argument("--speed-format", choices=bp00_velocity.FORMATS,
                    help="球速の形式。メタデータ（;RETROUX-VELOCITY）の無い旧データでは必須（従来のデータは通常 internal）。メタデータと違えば拒否")
    ap.add_argument("--offset-mismatch", choices=bp00_velocity.POLICIES, default="keep-internal",
                    help="現代球速形式でテキストの補正値がいまの設定と違うとき：keep-internal＝テキストの補正値で戻す（既定）／keep-modern＝いまの補正値で戻す")
    ap.add_argument("--sidecar", type=pathlib.Path, help="エクスポートの sidecar（開幕前の打撃指数の基準に使う）。省くとテキストの隣の <名前>.sidecar.json")
    ap.add_argument("--no-sidecar", action="store_true", help="sidecar を使わない（隣にあっても読まない）")
    ap.add_argument("--recover", action="store_true", help="--out の止まった取り込みの跡を片付ける（予約に書いたファイルだけ）")
    args = ap.parse_args()
    if args.recover:
        # 片付け（--recover）はイベントログに書かない（WI-0070 の範囲外。片付けた跡は標準出力に出る）
        if args.out is None:
            ap.error("--recover には --out が要ります")
        try:
            for line in import_output.recover(args.out):
                print(line)
        except (import_output.OutputError, OSError) as exc:
            print("片付けませんでした", file=sys.stderr)
            for p in getattr(exc, "problems", [f"{type(exc).__name__}: {exc}"]):
                print(f"  {p}", file=sys.stderr)
            return 2
        return 0
    if args.text is None or args.base is None:
        ap.error("取り込むテキストと --base が要ります")
    iolog = io_eventlog.IoLog("bp00-import")
    # 入力のハッシュは run() の前に取る（hash_timing: before_run）。run() が読んだ内容と違いうることを、記録の側で明示する
    refs = {"text": io_eventlog.file_ref(args.text), "base": io_eventlog.file_ref(args.base),
            "out": io_eventlog.file_ref(args.out, hash_it=False), "hash_timing": "before_run"}
    try:
        return _import(args, iolog, refs)
    except Exception as exc:
        # 想定していない例外も、失敗として記録してから、これまでどおり外へ出す
        _log_failure(iolog, args, refs, exc, [], False)
        raise


if __name__ == "__main__":
    raise SystemExit(main())
