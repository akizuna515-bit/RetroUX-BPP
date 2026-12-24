"""BP00 テキストの球速の形式（現代球速形式／内部球速形式）とメタデータの行（WI-0094、2026-12-07）。

WI-0093 の「実測の球速を −10 する道具」を置き換えた。補正値は scripts/velocity_param.py の設定だけから取る（ここに数字を書かない）。

形式（format）:
- modern（標準）：投手の球速の欄が「内部の球速 ＋ 補正値」。補正値 8 なら、テキストの 166 ＝ 内部の 158
- internal：投手の球速の欄が FC 版の内部の球速（120〜158 の 2 刻み）。WI-0093 までの BP00 はすべてこの形式

メタデータの行（ファイルの先頭のコメント行。`;` で始まる行は bp00_import が読み飛ばす）:

    ;RETROUX-VELOCITY format=modern offset=8

- 書けるのは 1 行だけ（2 行以上は拒否）。球団のデータより前（先頭のコメント・空行の中）に置く。書式が違えば拒否
- WI-0093 の印 `;RETROUX-VELOCITY=fc-internal(from-real-kmh,-10)` は、内部球速形式のメタデータとして読む（その時の補正値 10 を記録）

取り込み（plan_import → to_internal）の判断:
- メタデータがあれば、その形式で読む。利用者の指定があってメタデータと違えば拒否（二重変換の防止）
- メタデータが無い（旧データ）ときは、利用者の指定が必須。指定が無ければ取り込まない
- 現代球速形式で、テキストの補正値 ≠ いまの設定のとき：
  keep-internal（既定）＝テキストの補正値で戻す（内部の能力を維持）／keep-modern＝いまの補正値で戻す（現代の球速を維持。
  内部の範囲 120〜158 の 2 刻みに入らなければ問題として拒否）
- 書き出し（render）は、選んだ形式と補正値だけで決まる（現代球速表示の ON／OFF の display.txt は読まない）

    PYTHONUTF8=1 python scripts/bp00_velocity.py show <テキスト>
    PYTHONUTF8=1 python scripts/bp00_velocity.py convert <入力> <出力> --to modern|internal [--assume internal|modern] [--offset-mismatch keep-internal|keep-modern]
    PYTHONUTF8=1 python scripts/bp00_velocity.py from-real <入力> <出力>     実際の球速（現代の km/h、メタデータなし）→ 現代球速形式

球速の欄以外のバイト（文字コード・改行・行末の `;` 以降）は変えない。
"""
from __future__ import annotations

import argparse
import json
import pathlib
import re
import sys
from dataclasses import asdict, dataclass
from typing import Callable

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import velocity_param as vp  # noqa: E402

META_PREFIX = b";RETROUX-VELOCITY"
LEGACY_MARKER = b";RETROUX-VELOCITY=fc-internal(from-real-kmh,-10)"
LEGACY_OFFSET = 10  # WI-0093 の印が表す、その時に使った差（この印を読むときだけの値。換算には使わない）
META_RE = re.compile(rb"^;RETROUX-VELOCITY format=(modern|internal) offset=(\d{1,3})$")
FORMATS = ("modern", "internal")
POLICIES = ("keep-internal", "keep-modern")
FORMAT_LABELS = {"modern": "球速の補正", "internal": "ゲーム内の球速"}
POLICY_LABELS = {"keep-internal": "書き出したときの能力値のまま", "keep-modern": "現代の球速の数字に合わせる"}
PITCHER_LEN, SPEED_SPAN = 56, (25, 29)  # bp00_export.pitcher_line の put_right(b, 28, …)、bp00_import の col(line, 25, 29)
SKIP_PITCHER_ROW = 5  # bp00_import.SKIP_PITCHER_ROW と同じ（投手の 6 行目は取り込まない。ここで import すると循環するので写す）
SECTIONS = ("チーム名", "UNIFORM", "監督", "野手", "投手")
RANGE_HINT = "（ヒント）球速が範囲を超えています。「球速の書き方」を見直してください"


class VelocityError(Exception):
    def __init__(self, problems: list[str]) -> None:
        super().__init__("; ".join(problems))
        self.problems = problems


@dataclass(frozen=True)
class Meta:
    format: str
    offset: int
    line: int
    legacy: bool = False


@dataclass(frozen=True)
class ImportPlan:
    format: str                 # modern / internal（このテキストをどう読むか）
    source: str                 # metadata / specified / metadata+specified
    text_offset: int | None     # テキストの補正値（メタデータの値。旧データの現代形式はいまの補正値とみなす）
    current_offset: int | None  # いまの設定の補正値（現代形式のときだけ読む）
    offset_used: int | None     # 内部へ戻すのに使う補正値（現代形式のときだけ）
    policy: str
    offset_mismatch: bool
    metadata_line: int | None
    legacy_marker: bool

    def as_dict(self) -> dict:
        return asdict(self)


def meta_line(fmt: str, offset: int) -> bytes:
    if fmt not in FORMATS:
        raise VelocityError([f"球速の形式が不正です: {fmt!r}（modern か internal）"])
    return b";RETROUX-VELOCITY format=%s offset=%d" % (fmt.encode("ascii"), vp.validate_offset(offset))


def _lines(data: bytes) -> list[bytes]:
    return data.replace(b"\r\n", b"\n").split(b"\n")


def _bad_meta(reason: str) -> str:
    return f"球速の書き方の行が正しくありません（{reason}）"


def read_meta(data: bytes) -> Meta | None:
    """メタデータの行を読む。無ければ None。2 行以上・書式違い・位置違い・範囲外の補正値は VelocityError。"""
    lines = _lines(data)
    found = [(no, ln.rstrip(b" \r")) for no, ln in enumerate(lines, 1) if ln.startswith(META_PREFIX)]
    if not found:
        return None
    if len(found) > 1:
        raise VelocityError([_bad_meta(f"{'・'.join(str(n) for n, _ in found)} 行目の {len(found)} 行あります。1 行だけにしてください")])
    no, ln = found[0]
    early = [k for k, x in enumerate(lines[:no - 1], 1) if x.strip(b" \r") and not x.startswith(b";")]
    if early:
        raise VelocityError([_bad_meta(f"{no} 行目が球団のデータより後にあります。ファイルの先頭に置いてください")])
    if ln == LEGACY_MARKER:
        return Meta("internal", LEGACY_OFFSET, no, legacy=True)
    m = META_RE.match(ln)
    if not m:
        raise VelocityError([_bad_meta(f"{no} 行目の書式が違います：{ln.decode('cp932', 'replace')}")])
    try:
        offset = vp.validate_offset(int(m.group(2)))
    except vp.VelocityParamError as exc:
        raise VelocityError([_bad_meta(f"{no} 行目：{exc}")]) from exc
    return Meta(m.group(1).decode("ascii"), offset, no)


def strip_meta(data: bytes) -> bytes:
    """メタデータの行（CRLF・LF ごと）を除いたバイト列。"""
    out, rest = [], data
    while rest:
        k = rest.find(b"\n")
        line, rest = (rest, b"") if k < 0 else (rest[:k + 1], rest[k + 1:])
        if not line.startswith(META_PREFIX):
            out.append(line)
    return b"".join(out)


def plan_import(data: bytes, specified: str | None, policy: str, current_offset: Callable[[], int]) -> ImportPlan:
    """取り込みの判断（モジュールの説明の表）。拒否は VelocityError。current_offset は現代形式のときだけ呼ぶ。"""
    if specified not in (None, *FORMATS):
        raise VelocityError([f"球速の形式の指定が不正です: {specified!r}（modern か internal）"])
    if policy not in POLICIES:
        raise VelocityError([f"補正値が違うときの扱いが不正です: {policy!r}（{' か '.join(POLICIES)}）"])
    meta = read_meta(data)
    if meta is not None and specified is not None and specified != meta.format:
        raise VelocityError([f"このデータは「{FORMAT_LABELS[meta.format]}」で書き出されています。「球速の書き方」を「自動」にしてください"])
    if meta is None and specified is None:
        raise VelocityError(["球速の書き方が分からないデータです。「球速の書き方」で「ゲーム内の球速」を選んでください"])
    fmt = meta.format if meta is not None else specified
    source = "metadata" if specified is None else ("metadata+specified" if meta is not None else "specified")
    common = {"policy": policy, "metadata_line": meta.line if meta else None, "legacy_marker": bool(meta and meta.legacy)}
    if fmt == "internal":
        return ImportPlan("internal", source, meta.offset if meta else None, None, None, offset_mismatch=False, **common)
    try:
        cur = vp.validate_offset(current_offset())
    except vp.VelocityParamError as exc:
        raise VelocityError([f"いまの補正値を読めません: {exc}"]) from exc
    text_off = meta.offset if meta is not None else cur
    used = text_off if policy == "keep-internal" else cur
    return ImportPlan("modern", source, text_off, cur, used, offset_mismatch=text_off != cur, **common)


def _pitcher_lines(lines: list[bytes]) -> list[tuple[int, int]]:
    """（行の番号 0 始まり, 球団の中の投手の行の番号）。bp00_import.split_teams と同じ区切り方。"""
    out: list[tuple[int, int]] = []
    section, k = "", 0
    for i, raw in enumerate(lines):
        text = raw.rstrip(b"\r").decode("cp932", "replace")
        if text.startswith(";"):
            head = text[1:].split()
            if head and head[0] in SECTIONS:
                section, k = head[0], 0
            continue
        if not text.strip():
            continue
        if section == "チーム名":
            section = ""
        elif section == "投手":
            out.append((i, k))
            k += 1
    return out


def _convert(data: bytes, fn: Callable[[int], int], label: str) -> tuple[bytes, list[str], list[str], int]:
    """投手の球速の欄だけを fn で写す。読めない行（長さ・数でない）はそのまま残す（bp00_import.parse が行番号つきで拒否する）。"""
    lines = data.split(b"\n")
    problems: list[str] = []
    warnings: list[str] = []
    n = 0
    for i, row in _pitcher_lines(lines):
        raw = lines[i]
        cr = raw.endswith(b"\r")
        body = raw[:-1] if cr else raw
        if len(body.split(b";", 1)[0].rstrip(b" ")) != PITCHER_LEN:
            continue
        cell = body[SPEED_SPAN[0]:SPEED_SPAN[1]]
        try:
            v = int(cell.decode("ascii").strip())
        except (UnicodeDecodeError, ValueError):
            continue
        try:
            new = fn(v)
        except vp.VelocityParamError as exc:
            if row == SKIP_PITCHER_ROW:
                warnings.append(f"{i + 1} 行目：投手の 6 人目の球速 {v} はそのままにします（インポートしない行）")
                continue
            problems.append(f"{i + 1} 行目：{exc}（{label}）")
            continue
        body = body[:SPEED_SPAN[0]] + str(new).rjust(SPEED_SPAN[1] - SPEED_SPAN[0]).encode("ascii") + body[SPEED_SPAN[1]:]
        lines[i] = body + (b"\r" if cr else b"")
        n += 1
    return b"\n".join(lines), problems, warnings, n


def to_internal(data: bytes, plan: ImportPlan) -> tuple[bytes, list[str], list[str]]:
    """取り込むテキストを内部球速形式のバイト列へ写す（行の番号は変えない。メタデータの行は残す＝parse は読み飛ばす）。"""
    if plan.format == "internal":
        return data, [], []
    off = plan.offset_used
    label = f"球速の補正 {off} km/h"
    rounded: list[tuple[int, int]] = []

    def fn(v: int) -> int:  # 2 刻みでない値は最も近い値へ丸め（中間は速い側）、範囲の外は問題（2026-12-07 依頼者の決定）
        internal, was_rounded = vp.modern_to_internal_rounded(v, off)
        if was_rounded:
            rounded.append((v, internal))
        return internal

    out, problems, warnings, _ = _convert(data, fn, label)
    for v, internal in rounded:
        warnings.append(f"球速 {v} はゲームでは {internal} になります（2 km/h 刻み）")
    if plan.offset_mismatch:
        warnings.append(f"データの補正（{plan.text_offset} km/h）と今の補正（{plan.current_offset} km/h）が違います："
                        f"「{POLICY_LABELS[plan.policy]}」で反映します")
    if plan.metadata_line is None:
        warnings.append(f"「{FORMAT_LABELS['modern']}」（{off} km/h）として読みました")
    if problems and plan.metadata_line is None:
        problems.append(RANGE_HINT)
    if problems and plan.policy == "keep-modern" and plan.offset_mismatch:
        problems.append(f"（ヒント）「{POLICY_LABELS['keep-internal']}」を選ぶと反映できます")
    return out, problems, warnings


def internal_hint(data: bytes, offset: Callable[[], int]) -> list[str]:
    """内部球速形式として読んで範囲外（158 超）の球速が現代の範囲に収まるなら、形式の取り違えのヒントを返す。"""
    lines = data.split(b"\n")
    speeds = []
    for i, _ in _pitcher_lines(lines):
        body = lines[i].rstrip(b"\r")
        try:
            speeds.append(int(body[SPEED_SPAN[0]:SPEED_SPAN[1]].decode("ascii").strip()))
        except (UnicodeDecodeError, ValueError):
            continue
    if not any(v > vp.INTERNAL_MAX for v in speeds):
        return []
    try:
        lo, hi = vp.modern_range(offset())
    except vp.VelocityParamError:
        return []
    if all(lo <= v <= hi for v in speeds if v > vp.INTERNAL_MAX):
        return [RANGE_HINT]
    return []


def render(internal_text: bytes, fmt: str, offset: int) -> bytes:
    """内部球速形式の BP00（bp00_export.build_all の出力。メタデータなし）→ 選んだ形式の BP00（先頭にメタデータの行）。"""
    if read_meta(internal_text) is not None:
        raise VelocityError(["書き出す前のテキストに、すでに球速のメタデータがあります（二重には書きません）"])
    head = meta_line(fmt, offset) + b"\r\n"
    if fmt == "internal":
        return head + internal_text
    out, problems, _, _ = _convert(internal_text, lambda v: vp.internal_to_modern(v, offset), f"球速の補正 {offset} km/h")
    if problems:
        raise VelocityError(problems)
    return head + out


def roundtrip_ok(rendered: bytes, internal_text: bytes) -> bool:
    """書き出したテキストを、メタデータどおりに内部へ戻すと、元の内部球速形式のテキストとバイト単位で同じか。"""
    meta = read_meta(rendered)
    if meta is None:
        return False
    plan = plan_import(rendered, None, "keep-internal", lambda: meta.offset)
    back, problems, _ = to_internal(rendered, plan)
    return not problems and strip_meta(back) == internal_text


def from_real(data: bytes, offset: int) -> tuple[bytes, list[dict]]:
    """実際の球速（現代の km/h）で書かれた、メタデータの無いテキスト → 現代球速形式（内部の 2 刻みに丸めてから ＋補正値）。"""
    if read_meta(data) is not None:
        raise VelocityError(["このテキストには、すでに球速のメタデータがあります。二重には変換しません"])
    changes: list[dict] = []

    def fn(v: int) -> int:
        internal, clamped = vp.real_to_internal(v, offset)
        changes.append({"real_kmh": v, "internal_kmh": internal, "modern_kmh": internal + offset, "clamped": clamped})
        return vp.internal_to_modern(internal, offset)

    out, problems, _, _ = _convert(data, fn, f"実際の球速、球速の補正 {offset} km/h")
    if problems:
        raise VelocityError(problems)
    nl = b"\r\n" if b"\r\n" in data else b"\n"
    return meta_line("modern", offset) + nl + out, changes


def convert_text(data: bytes, to: str, assume: str | None, policy: str, offset: int) -> tuple[bytes, ImportPlan]:
    """形式を変えたテキスト（メタデータの行を新しい形式に置き換える）。読み方の判断は取り込みと同じ（plan_import）。"""
    plan = plan_import(data, assume, policy, lambda: offset)
    internal, problems, _ = to_internal(data, plan)
    if problems:
        raise VelocityError(problems)
    return render(strip_meta(internal), to, offset), plan


def main() -> int:
    ap = argparse.ArgumentParser(description="BP00 テキストの球速の形式（WI-0094）")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("show")
    s.add_argument("src", type=pathlib.Path)
    c = sub.add_parser("convert")
    c.add_argument("src", type=pathlib.Path)
    c.add_argument("dst", type=pathlib.Path)
    c.add_argument("--to", choices=FORMATS, required=True)
    c.add_argument("--assume", choices=FORMATS, help="メタデータの無い旧データの形式（従来のデータは通常 internal）")
    c.add_argument("--offset-mismatch", choices=POLICIES, default="keep-internal")
    r = sub.add_parser("from-real")
    r.add_argument("src", type=pathlib.Path)
    r.add_argument("dst", type=pathlib.Path)
    args = ap.parse_args()
    try:
        data = args.src.read_bytes()
        if args.cmd == "show":
            meta = read_meta(data)
            print(json.dumps({"metadata": asdict(meta) if meta else None, "current_offset": vp.load_offset()}, ensure_ascii=False))
            return 0
        if args.dst.exists():
            print(f"出力先が既にあります（上書きしない）: {args.dst}", file=sys.stderr)
            return 2
        offset = vp.load_offset()
        if args.cmd == "convert":
            out, plan = convert_text(data, args.to, args.assume, args.offset_mismatch, offset)
            info = {"from": plan.as_dict(), "to": args.to, "offset": offset}
        else:
            out, changes = from_real(data, offset)
            info = {"pitchers": len(changes), "clamped": sum(c["clamped"] for c in changes), "offset": offset}
    except (VelocityError, vp.VelocityParamError) as exc:
        for p in getattr(exc, "problems", [str(exc)]):
            print(p, file=sys.stderr)
        return 2
    args.dst.write_bytes(out)
    print(json.dumps(info | {"out": str(args.dst)}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
