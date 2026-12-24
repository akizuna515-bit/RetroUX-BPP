"""球団の表示の文字（球団の見出し +1）の読み書き（2026-12-02、BPP-000045 への回答 §1・§2）。

- 球団の**枠の ID**（C・D・S・G・W・T・L・Bu・B・F・H・M）は内部の ID で、変えない。照合はいつも枠の ID で行う。
- **表示の文字**は別の項目。ゲームは見出し +1 の値（A＝0〜Z＝25、Bu＝26）で球団の文字を描く。
  例：DeNA は枠 W・表示 B、楽天は枠 B・表示 E。**枠の ID の B（楽天）と、表示の B（DeNA）を取り違えないこと。**
- 受け渡しは JSON（形式 bpp-team-display/1）。各行は枠の番号（slot）と枠の ID（id）の両方を持ち、2 つが
  構造定義の並びと合わなければ拒否する（表示の文字を枠の ID と取り違えた入力を止めるため）。
- 27 以上の値は、ゲームが何を描くか確かめていないので、読むときは letter を空にし、書くことは許さない。
- ユニフォームの色（見出し +2、2026-12-05、WI-0077）：形式 bpp-team-display/2 で、各行に color1・color2（0〜7、どちらも任意）。
  color1＝ユニフォームの地（+2 の上位 3 ビット）、color2＝帽子・袖・ベルトの辺り・ストッキング（下位 3 ビット）。
  **ゲームのチームデータ画面の欄の番号は逆**（欄「1」が帽子など＝color2、欄「2」が地＝color1）。
  省いた色は土台の値のまま。/1 の JSON は今までどおり読み、色は変えない（/1 に color1・color2 を書いた行は拒否する）。
  ゲーム内の編集でも 8 色すべてを選べる。この機能は、12 球団の設定を一括で再現するためのもの。
- モード・球場・延長（2026-12-06、WI-0080）：形式 bpp-team-display/3。各行に mode（MAN・COM・SKP。見出し +3）と
  stadium（土・人工芝・ドーム。見出し +4）、文書の leagues に central・pacific の extra_innings（延長の上限 9〜18。
  $62F2・$62F3。9 は延長なし。ゲームの編集 01:$C7B5 と同じ範囲）。どれも任意で、省けば土台の値のまま。
  /1・/2 は今までどおり読む（/1・/2 にこれらの項目があれば拒否）。DH 制（$62F0・$62F1）は扱わない（打順の形が変わるため）。
"""
from __future__ import annotations

import json
import pathlib
import sys
from dataclasses import dataclass

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import hspbs  # noqa: E402

FORMAT_V1 = "bpp-team-display/1"
FORMAT_V2 = "bpp-team-display/2"
FORMAT = "bpp-team-display/3"  # Export が書く形式。Import は /1・/2・/3 を読む
FORMATS = (FORMAT_V1, FORMAT_V2, FORMAT)
MODE_OFFSET = 3  # 見出し +3（0 MAN・1 COM・2 SKP）
STADIUM_OFFSET = 4  # 見出し +4（0 土・1 人工芝・2 ドーム）
MODES = ("MAN", "COM", "SKP")
STADIUMS = ("土", "人工芝", "ドーム")
LEAGUE_EXTRA_CPU = {"central": 0x62F2, "pacific": 0x62F3}  # 延長の上限（WRAM バンク 0）
EXTRA_RANGE = (9, 18)
OFFSET = 1  # 球団の見出しの +1（表示の文字）
COLOR_OFFSET = 2  # 球団の見出しの +2（ユニフォームの色。上位 3 ビット＝color1、下位 3 ビット＝color2）
COLOR_KEEP_MASK = 0x88  # +2 のうち色ではないビット（3・7）。書くときは土台の値のまま残す
LETTERS = tuple(chr(ord("A") + i) for i in range(26)) + ("Bu",)
ROW_KEYS_V1 = {"slot", "id", "letter", "league"}
ROW_KEYS = {FORMAT_V1: ROW_KEYS_V1, FORMAT_V2: ROW_KEYS_V1 | {"color1", "color2"},
            FORMAT: ROW_KEYS_V1 | {"color1", "color2", "mode", "stadium"}}


class DisplayError(Exception):
    def __init__(self, problems: list[str]) -> None:
        super().__init__("; ".join(problems))
        self.problems = problems


@dataclass(frozen=True)
class Display:
    slot: int
    id: str
    league: str
    raw: int
    letter: str | None  # 27 以上なら None（未確認の値）
    color_raw: int  # +2 の値（必須。渡し忘れて 0・0 と扱わないため）
    mode_raw: int  # +3 の値
    stadium_raw: int  # +4 の値

    @property
    def mode(self) -> str | None:
        return MODES[self.mode_raw] if self.mode_raw < len(MODES) else None

    @property
    def stadium(self) -> str | None:
        return STADIUMS[self.stadium_raw] if self.stadium_raw < len(STADIUMS) else None

    @property
    def color1(self) -> int:
        """ユニフォームの地（上位 3 ビット）。ゲームの画面の欄「2」。"""
        return (self.color_raw >> 4) & 7

    @property
    def color2(self) -> int:
        """帽子・袖など（下位 3 ビット）。ゲームの画面の欄「1」。"""
        return self.color_raw & 7


@dataclass(frozen=True)
class Plan:
    """JSON から読んだ、書く内容。colors は枠 → (color1 か None, color2 か None)。None は土台の値のまま。"""
    format: str
    letters: dict[int, int]
    colors: dict[int, tuple[int | None, int | None]]
    modes: dict[int, int] = None  # type: ignore[assignment]  # 枠 → 書く値（/3 だけ）
    stadiums: dict[int, int] = None  # type: ignore[assignment]
    extras: dict[str, int] = None  # type: ignore[assignment]  # リーグ → 延長の上限

    def __post_init__(self) -> None:
        for k in ("modes", "stadiums", "extras"):
            if getattr(self, k) is None:
                object.__setattr__(self, k, {})


def letter_of(value: int) -> str | None:
    return LETTERS[value] if 0 <= value < len(LETTERS) else None


def value_of(letter: str) -> int | None:
    return LETTERS.index(letter) if letter in LETTERS else None


def offsets(layout: dict) -> list[int]:
    """12 枠の +1 のファイルの位置。"""
    return [hspbs.team_offset(layout, i) + OFFSET for i in range(layout["teams"]["count"])]


def color_offsets(layout: dict) -> list[int]:
    """12 枠の +2 のファイルの位置。"""
    return [hspbs.team_offset(layout, i) + COLOR_OFFSET for i in range(layout["teams"]["count"])]


def read(wram: bytes, layout: dict) -> list[Display]:
    out = []
    for i, meta in enumerate(layout["teams"]["order"]):
        top = hspbs.team_offset(layout, i)
        raw = wram[top + OFFSET]
        out.append(Display(i, meta["code"], "central" if i < 6 else "pacific", raw, letter_of(raw), wram[top + COLOR_OFFSET],
                           wram[top + MODE_OFFSET], wram[top + STADIUM_OFFSET]))
    return out


def league_offsets(layout: dict) -> dict[str, int]:
    """延長の上限のファイルの位置（WRAM バンク 0）。"""
    return {lg: hspbs.wram_offset(layout, 0, cpu, 1) for lg, cpu in LEAGUE_EXTRA_CPU.items()}


def read_leagues(wram: bytes, layout: dict) -> dict[str, dict]:
    return {lg: {"extra_innings": wram[o]} for lg, o in league_offsets(layout).items()}


def export_leagues(wram: bytes, layout: dict) -> tuple[dict[str, dict], dict[str, dict]]:
    """Export に書く延長の上限と、範囲（9〜18）の外で書かない値（未確認）。書くと Import で拒否されるので分ける。"""
    got = read_leagues(wram, layout)
    ok = {lg: v for lg, v in got.items() if EXTRA_RANGE[0] <= v["extra_innings"] <= EXTRA_RANGE[1]}
    return ok, {lg: v for lg, v in got.items() if lg not in ok}


def to_document(rows: list[Display], source: dict | None = None, leagues: dict | None = None) -> dict:
    """Export の形。Import の --team-display にそのまま渡せる。leagues を渡せば延長の上限も書く。"""
    doc: dict = {"format": FORMAT,
                 "note": ("id は枠の ID（内部の ID。変えない）、letter はゲームの表示の文字（A〜Z、Bu）。照合は slot と id で行う。"
                          "color1＝ユニフォームの地、color2＝帽子など（0〜7）。ゲームの画面の欄の番号は逆（欄「1」＝color2、欄「2」＝color1）"),
                 "teams": [{"slot": r.slot, "id": r.id, "league": r.league, "letter": r.letter, "color1": r.color1, "color2": r.color2}
                           | ({"mode": r.mode} if r.mode is not None else {}) | ({"stadium": r.stadium} if r.stadium is not None else {})
                           for r in rows]}
    # 未確認の値（mode・stadium が 3 以上）は書かない（書くと Import で拒否されるため。生の値は unconfirmed_settings に残す）
    if leagues is not None:
        doc["leagues"] = leagues
    if source:
        doc["source"] = source
    if any(r.letter is None for r in rows):
        doc["unconfirmed_raw"] = {r.id: r.raw for r in rows if r.letter is None}
    if any(r.mode is None or r.stadium is None for r in rows):
        doc["unconfirmed_settings"] = {r.id: {"mode_raw": r.mode_raw, "stadium_raw": r.stadium_raw} for r in rows if r.mode is None or r.stadium is None}
    return doc


def encode(doc: dict) -> bytes:
    return json.dumps(doc, ensure_ascii=False, indent=1).encode("utf-8") + b"\n"


def parse(data: bytes, layout: dict) -> dict[int, int]:
    """JSON を読み、枠の番号 → 表示の文字の値 を返す（/1 からの呼び出し口。色は parse_plan で読む）。"""
    return parse_plan(data, layout).letters


def _color(row: dict, key: str, where: str, problems: list[str]) -> int | None:
    if key not in row:
        return None
    v = row[key]
    if not isinstance(v, int) or isinstance(v, bool) or not 0 <= v <= 7:
        problems.append(f"{where}：{key} は 0〜7 の整数です（{v!r}）")
        return None
    return v


def _unreadable(reasons: list[str]) -> list[str]:
    """球団設定ファイルの問題を利用者向けの 1 文にまとめる（理由が 1 つなら括弧の中、複数なら件数と一覧）。"""
    tail = "。エクスポートで作ったファイルを使ってください"
    if len(reasons) == 1:
        return [f"球団設定ファイルを読めません（{reasons[0]}）{tail}"]
    return [f"球団設定ファイルを読めません（{len(reasons)} 件）{tail}", *reasons]


def parse_plan(data: bytes, layout: dict) -> Plan:
    """JSON を読み、書く内容を返す。問題があれば DisplayError（1 つでもあれば何も書かない）。"""
    problems: list[str] = []
    try:
        doc = json.loads(data.decode("utf-8-sig"))
    except (UnicodeDecodeError, ValueError, RecursionError) as exc:  # JSONDecodeError は ValueError。深すぎる入れ子は RecursionError
        raise DisplayError(_unreadable([f"JSON として読めません：{exc}"])) from exc
    if not isinstance(doc, dict) or doc.get("format") not in FORMATS:
        raise DisplayError(_unreadable([f"format が {' か '.join(FORMATS)} ではありません"]))
    fmt = doc["format"]
    rows = doc.get("teams")
    if not isinstance(rows, list) or not rows:
        raise DisplayError(_unreadable(["teams（1 行以上）がありません"]))
    order = [m["code"] for m in layout["teams"]["order"]]
    out: dict[int, int] = {}
    colors: dict[int, tuple[int | None, int | None]] = {}
    modes: dict[int, int] = {}
    stadiums: dict[int, int] = {}
    extras: dict[str, int] = {}
    if "leagues" in doc:
        if fmt != FORMAT:
            problems.append(f"leagues は {FORMAT} で書きます")
        elif not isinstance(doc["leagues"], dict) or set(doc["leagues"]) - set(LEAGUE_EXTRA_CPU):
            problems.append("leagues は central・pacific だけを持つ連想配列です")
        else:
            for lg, v in doc["leagues"].items():
                if not isinstance(v, dict) or set(v) - {"extra_innings"}:
                    problems.append(f"leagues.{lg} の項目は extra_innings だけです")
                    continue
                if "extra_innings" in v:
                    x = v["extra_innings"]
                    if not isinstance(x, int) or isinstance(x, bool) or not EXTRA_RANGE[0] <= x <= EXTRA_RANGE[1]:
                        problems.append(f"leagues.{lg}.extra_innings は {EXTRA_RANGE[0]}〜{EXTRA_RANGE[1]} の整数です（{x!r}）")
                    else:
                        extras[lg] = x
    for n, row in enumerate(rows, 1):
        where = f"teams の {n} 行目"
        if not isinstance(row, dict):
            problems.append(f"{where}：形が違います")
            continue
        extra = set(row) - ROW_KEYS[fmt]
        if extra:
            hint = ("（色は bpp-team-display/2 で書きます）" if fmt == FORMAT_V1 and extra & {"color1", "color2"}
                    else f"（モード・球場は {FORMAT} で書きます）" if extra & {"mode", "stadium"} else "")
            problems.append(f"{where}：知らない項目 {sorted(extra)}{hint}")
        slot, tid, letter = row.get("slot"), row.get("id"), row.get("letter")
        if not isinstance(slot, int) or isinstance(slot, bool) or not 0 <= slot < len(order):
            problems.append(f"{where}：slot は 0〜{len(order) - 1} の整数です（{slot!r}）")
            continue
        if tid != order[slot]:
            hint = ""
            if isinstance(tid, str) and tid in order:
                hint = f"。id {tid} は枠 {order.index(tid)} の ID です"
            problems.append(f"{where}：slot {slot} の枠の ID は {order[slot]} ですが、id が {tid!r} です{hint}")
            continue
        value = value_of(letter) if isinstance(letter, str) else None
        if value is None:
            problems.append(f"{where}（枠 {tid}）：letter は A〜Z か Bu です（{letter!r}）")
            continue
        if slot in out:
            problems.append(f"{where}：枠 {tid} が 2 回あります")
            continue
        out[slot] = value
        c1, c2 = _color(row, "color1", f"{where}（枠 {tid}）", problems), _color(row, "color2", f"{where}（枠 {tid}）", problems)
        if c1 is not None or c2 is not None:
            colors[slot] = (c1, c2)
        for key, names, dest in (("mode", MODES, modes), ("stadium", STADIUMS, stadiums)):
            if key in row:
                v = row[key]
                if not isinstance(v, str) or v not in names:
                    problems.append(f"{where}（枠 {tid}）：{key} は {'・'.join(names)} のどれかです（{v!r}）")
                else:
                    dest[slot] = names.index(v)
    if problems:
        raise DisplayError(_unreadable(problems))
    return Plan(fmt, out, colors, modes, stadiums, extras)


def apply_settings(data: bytearray, plan: Plan, layout: dict) -> list[dict]:
    """モード（+3）・球場（+4）・延長の上限を書き、変えた項目の一覧を返す。指定の無いものは土台のまま。"""
    order = [m["code"] for m in layout["teams"]["order"]]
    changes = []
    for item, off, names, values in (("モード", MODE_OFFSET, MODES, plan.modes), ("球場のタイプ", STADIUM_OFFSET, STADIUMS, plan.stadiums)):
        for slot, v in sorted(values.items()):
            pos = hspbs.team_offset(layout, slot) + off
            if data[pos] != v:
                changes.append({"team": order[slot], "item": item, "offset": f"0x{pos:04X}", "old": f"{data[pos]:02x}", "new": f"{v:02x}",
                                "old_value": names[data[pos]] if data[pos] < len(names) else None, "new_value": names[v]})
                data[pos] = v
    for lg, v in sorted(plan.extras.items()):
        pos = league_offsets(layout)[lg]
        if data[pos] != v:
            changes.append({"team": lg, "item": "延長の上限", "offset": f"0x{pos:04X}", "old": f"{data[pos]:02x}", "new": f"{v:02x}",
                            "old_value": data[pos], "new_value": v})
            data[pos] = v
    return changes


def apply_colors(data: bytearray, colors: dict[int, tuple[int | None, int | None]], layout: dict) -> list[dict]:
    """+2 の色のビットだけを書き、変えた項目の一覧を返す。None の色とビット 3・7 は土台の値のまま。"""
    pos = color_offsets(layout)
    order = [m["code"] for m in layout["teams"]["order"]]
    changes = []
    for slot, (c1, c2) in sorted(colors.items()):
        old = data[pos[slot]]
        n1 = (old >> 4) & 7 if c1 is None else c1
        n2 = old & 7 if c2 is None else c2
        new = (old & COLOR_KEEP_MASK) | (n1 << 4) | n2
        if old != new:
            data[pos[slot]] = new
            changes.append({"team": order[slot], "item": "ユニフォームの色", "offset": f"0x{pos[slot]:04X}",
                            "old": f"{old:02x}", "new": f"{new:02x}",
                            "old_colors": [(old >> 4) & 7, old & 7], "new_colors": [n1, n2]})
    return changes


def apply(data: bytearray, values: dict[int, int], layout: dict) -> list[dict]:
    """+1 を書き、変えた項目の一覧を返す。書いた後の 12 枠の文字が重なるときは DisplayError（書く前の data は呼び出し側が持つ）。"""
    pos = offsets(layout)
    order = [m["code"] for m in layout["teams"]["order"]]
    changes = []
    for slot, value in sorted(values.items()):
        old = data[pos[slot]]
        if old != value:
            data[pos[slot]] = value
            changes.append({"team": order[slot], "item": "表示の文字", "offset": f"0x{pos[slot]:04X}",
                            "old": f"{old:02x}", "new": f"{value:02x}",
                            "old_letter": letter_of(old), "new_letter": letter_of(value)})
    final = [data[p] for p in pos]
    dup = sorted({letter_of(v) or str(v) for v in final if final.count(v) > 1})
    if dup:
        letters = "・".join(dup)
        if any(final.count(final[slot]) > 1 for slot in values):   # 設定ファイルで変えた球団が重なる
            raise DisplayError([f"球団の表示の文字「{letters}」が重なっています。12 球団で別の文字にしてください"])
        # 設定ファイルは重なりに関わっていない（WI-0114：WI-0102 の文言の整理で消えていた区別を戻す。直す先が違うため）
        raise DisplayError([f"反映するセーブ（土台のセーブ）で、すでに球団の表示の文字「{letters}」が重なっています。"
                            "球団設定ファイルで、重なっている球団に別の文字を指定してください"])
    return changes
