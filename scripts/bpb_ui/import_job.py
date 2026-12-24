"""UI の Import タブの処理（WI-0069）。Qt に依存しない（試験しやすくするため）。

- 検証も書き込みも scripts/bp00_import.py の run() をそのまま呼ぶ（CLI と同じ）。安全の判定（シーズン開始・選手の入れ替え・
  打撃指数・書いてよい範囲・出力先の予約と上書きしない置き方）は、ここでは一切しない（重複して実装しない）
- 「検証」は run(…, out=None)（書かない）。「実行」は、検証した時と同じ内容のテキスト・土台（SHA-256 で確かめる）のときだけ、
  run(…, out) を呼ぶ。検証の後にファイルが変わっていれば、実行しない（もう一度検証してもらう）
- 土台は読むだけ。書くのは新しい出力のファイル（既定は work/imports/<日時>-<土台の名前>.sav）とその控え・記録だけ
- このモジュールは、既定の出力先を決めること、結果・拒否の理由・警告を人が読める文に直すことだけをする
- 球団の表示の設定（bpp-team-display/1・/2・/3。/2 はユニフォームの色、/3 はモード・球場・延長の上限も。CLI の --team-display）は任意。渡したときは、テキスト・土台と同じく
  検証した時のハッシュと同じときだけ書く（2026-12-02）
- エクスポートの sidecar（<名前>.bp00.txt の隣の <名前>.sidecar.json）は、あれば自動で使う（開幕前の打撃指数の基準。WI-0118）。
  検証した時のハッシュと同じときだけ書く（無かったのに現れた・消えた・変わったときは、もう一度検証してもらう）
- 球速の形式（WI-0094）：メタデータの無い旧データの形式（SpeedChoice.format）と、補正値が違うときの扱い（policy）を
  検証の時に渡す。書き込みは、検証した時と同じ選択・同じ補正値で行う（Preview に残す）。判断そのものは bp00_import → bp00_velocity
"""
from __future__ import annotations

import datetime
import hashlib
import pathlib
import shutil
import sys
import tempfile
from dataclasses import dataclass, field

HERE = pathlib.Path(__file__).resolve().parent
SCRIPTS = HERE.parent
ROOT = SCRIPTS.parent
sys.path.insert(0, str(SCRIPTS))
import bp00_import  # noqa: E402
from bpb_ui import export_job, state  # noqa: E402  球団の見せ方（team_ref・display_from_save）
import bp00_velocity  # noqa: E402
import hspbs  # noqa: E402
import import_output  # noqa: E402
import velocity_param  # noqa: E402

IMPORT_ROOT = ROOT / "work" / "imports"
SHOW_CHANGES = 300
KIND_TEXT = {"moved": "移籍", "rename_only": "名前の変更", "replaced": "別の選手", "ability_update": "能力の更新"}
STATE_TEXT = {"season_start": "開幕前", "in_season": "シーズン途中", "unknown": "判断できません（シーズン途中として扱います）"}
CHANGED_AFTER_CHECK = "確認の後にファイルか設定が変わったため、保存していません。もう一度「内容を確認」を押してください"
UNEXPECTED = "。ファイルは作っていません。下の内容を添えて報告してください"


@dataclass(frozen=True)
class SpeedChoice:
    """球速の形式の選択。format は旧データ用の指定（None＝メタデータに従う）。offset は検証に使ったいまの補正値。"""
    format: str | None = None
    policy: str = "keep-internal"
    offset: int | None = None


@dataclass
class Preview:
    ok: bool
    title: str
    lines: list[str] = field(default_factory=list)
    level: str = "info"  # info / warn / error
    text_sha256: str | None = None
    base_sha256: str | None = None
    summary: list[str] = field(default_factory=list)   # 確認の窓に出す要点
    result: str = "failed"        # イベントログの結果：ok / refused（安全の判定・入力の誤りで止めた）/ failed（読み書きの失敗など）
    reason: str = ""              # 拒否・失敗の種類（文ではなく短い名前。イベントログに書く）
    problem_count: int = 0
    report: dict | None = None    # bp00_import.run() の記録（検証が通ったとき）
    display_sha256: str | None = None  # 球団の表示の設定（渡したときだけ）
    sidecar_sha256: str | None = None  # テキストの隣の sidecar（あったときだけ。WI-0118）
    speed: SpeedChoice = field(default_factory=SpeedChoice)   # 検証に使った球速の形式の選択と補正値

    def __post_init__(self) -> None:
        if self.ok:
            self.result = "ok"


@dataclass
class Outcome:
    ok: bool
    title: str
    lines: list[str] = field(default_factory=list)
    level: str = "info"
    out: pathlib.Path | None = None
    record: dict | None = None
    result: str = "failed"        # ok / refused / failed（Preview と同じ）
    reason: str = ""
    problem_count: int = 0

    def __post_init__(self) -> None:
        if self.ok:
            self.result = "ok"


def sha256_of(path: pathlib.Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def default_out(base: pathlib.Path, now: datetime.datetime | None = None) -> pathlib.Path:
    """work/imports/<日時>-<土台の名前>.sav（毎回新しい名前。既存のファイル・跡があれば番号を足す）。"""
    stamp = (now or datetime.datetime.now()).strftime("%Y%m%d-%H%M%S")
    out, n = IMPORT_ROOT / f"{stamp}-{base.stem}.sav", 1
    while import_output.leftovers(out):
        n += 1
        out = IMPORT_ROOT / f"{stamp}-{base.stem}-{n}.sav"
    return out


def _refused(title: str, problems: list[str], extra: list[str] | None = None) -> list[str]:
    return [title, ""] + [f"・{p}" for p in problems] + (extra or [])


def preview(text: pathlib.Path, base: pathlib.Path, display: pathlib.Path | None = None,
            speed: SpeedChoice | None = None) -> Preview:
    """書かずに検証する（bp00_import.run(…, None)）。例外は外に出さず、人が読める文にする。"""
    try:
        return _preview(text, base, display, speed or SpeedChoice())
    except Exception as exc:  # noqa: BLE001 UI を落とさない。想定していない例外も、型の名前つきで見せる
        return Preview(False, "内容を確認できませんでした" + UNEXPECTED, [f"{type(exc).__name__}: {exc}"], "error", reason="unexpected")


def _preview(text: pathlib.Path, base: pathlib.Path, display: pathlib.Path | None, speed: SpeedChoice) -> Preview:
    for what, p in (("インポートするデータ", text), ("反映するセーブ", base), ("球団設定", display)):
        if p is not None and not p.is_file():
            lines = export_job.missing_save_lines(p) if p is base else [str(p)]
            return Preview(False, f"{what}が見つかりません", lines, "error", reason="missing_file")
    t_sha, b_sha = sha256_of(text), sha256_of(base)
    d_sha = sha256_of(display) if display is not None else None
    s_sha = _sidecar_sha(text)
    sidecar = bp00_import.sibling_sidecar(text) if s_sha is not None else None
    try:
        if speed.offset is None:   # 書き込みでも同じ補正値を使うため、検証の時に決めて残す
            speed = SpeedChoice(speed.format, speed.policy, velocity_param.load_offset())
    except velocity_param.VelocityParamError as exc:
        return Preview(False, "球速の補正の設定を読めないため、内容を確認できません。補正を選んで「保存」してください", [str(exc)], "error",
                       reason="VelocityParamError")
    try:
        rep = bp00_import.run(text, base, None, display, speed.format, speed.policy, speed.offset, sidecar_path=sidecar)
    except bp00_import.ImportFailed as exc:
        return Preview(False, "このデータは反映できません。次の点を直してください：", exc.problems, "error",
                       result="refused", reason="refused", problem_count=len(exc.problems))
    except (OSError, hspbs.DecodeError, KeyError) as exc:
        return Preview(False, "ファイルを読めません", [f"{type(exc).__name__}: {exc}"], "error", reason=type(exc).__name__)
    if sha256_of(text) != t_sha or sha256_of(base) != b_sha or (display is not None and sha256_of(display) != d_sha) \
            or _sidecar_sha(text) != s_sha:
        return Preview(False, "確認の間にファイルが変わりました。もう一度「内容を確認」を押してください", [], "error", result="refused",
                       reason="input_changed")
    try:   # 球団を画面の文字でも見せるため、土台のセーブの表示の文字を読む（読めなければ枠の ID のまま。WI-0111）
        shown = state.display_from_save(base)
    except Exception:  # noqa: BLE001 表示のためだけなので、読めなくても検証の結果は変えない
        shown = {}
    res = _describe(rep, t_sha, b_sha, shown)
    res.display_sha256 = d_sha
    res.sidecar_sha256 = s_sha
    res.speed = speed
    return res


def _sidecar_sha(text: pathlib.Path) -> str | None:
    """隣の sidecar のハッシュ。無い・読めない（確かめる間に消えたなど）ときは None（無いのと同じ）。"""
    sidecar = bp00_import.sibling_sidecar(text)
    try:
        return sha256_of(sidecar) if sidecar is not None else None
    except OSError:
        return None


def index_lines(rep: dict) -> list[str]:
    """打撃指数・スタミナ指数の扱い（WI-0118）。データの値と違う値を書くときと、シーズン途中に今だけ変えるときだけ出す。"""
    pol = rep.get("index_policy")
    if not pol:
        return []
    fielders = [a for a in pol["adjusted"] if a["role"] == "fielder"]
    pitchers = [a for a in pol["adjusted"] if a["role"] == "pitcher"]
    out = []
    if pol["phase"] == "opening":
        if fielders:
            src = {}
            for a in fielders:
                src[a["source"]] = src.get(a["source"], 0) + 1
            detail = "・".join(f"{bp00_import.SOURCE_TEXT[k]} {n} 人" for k, n in sorted(src.items()))
            out.append(f"打撃指数：開幕前なので、{len(fielders)} 人の調子を基準の値にそろえます（{detail}）")
        if pitchers:
            out.append(f"投手のスタミナ指数：開幕前なので、{len(pitchers)} 人を {bp00_import.OPENING_STAMINA} にします")
    elif pol["counts"].get("current_only"):
        out.append(f"打撃指数：{pol['counts']['current_only']} 人の今の調子だけを変えます（基準の値は変えません）")
    return out


def speed_lines(sp: dict | None) -> list[str]:
    """取り込みの記録の "speed" を人が読める文にする。"""
    if not sp:
        return []
    if sp["format"] == "modern":
        return [f"球速：現代の球速（補正 {sp['offset_used']} km/h）として読み込みます"]
    return ["球速：ゲーム内の球速として読み込みます"]


def _describe(rep: dict, t_sha: str, b_sha: str, shown: dict[str, str] | None = None) -> Preview:
    safety = rep["safety"]
    moves = [c for c in safety["slot_changes"] if c["kind"] in ("moved", "rename_only", "replaced")]
    level = "warn" if (rep["warnings"] or moves) else "info"
    lines = [f"セーブの状態：{STATE_TEXT.get(safety['season_state'], safety['season_state'])}",
             f"変わる項目：{rep['changed_items']} 件"] + speed_lines(rep.get("speed")) + index_lines(rep)
    summary = [lines[0], lines[1]] + speed_lines(rep.get("speed")) + index_lines(rep)
    disp = rep.get("team_display")
    if disp is not None:
        lines.append(f"球団の表示の文字：{disp['changed']} 球団を変更")
        summary.append(lines[-1])
        if disp.get("colors_requested"):
            cols = "・".join(f"{state.team_ref(c['team'], shown)} {c['old_colors'][0]}・{c['old_colors'][1]}→{c['new_colors'][0]}・{c['new_colors'][1]}"
                            for c in rep["changes"] if c["item"] == "ユニフォームの色")
            lines.append(f"ユニフォームの色：{disp['colors_changed']} 球団を変更" + (f"（{cols}）" if cols else ""))
            summary.append(lines[-1])
        if disp.get("settings_requested"):
            lines.append(f"モード・球場・延長回数：{disp['settings_changed']} 件を変更")
            summary.append(lines[-1])
    if moves:
        lines += ["", f"■ 選手の入れ替え（{len(moves)} 人）：開幕前なので反映できます。入れ替えた選手の位置にあった調子などは引き継がれます。"
                  "意図どおりか確かめてください"]
        lines += [f"  {state.team_ref(c['team'], shown)} {'野手' if c['role'] == 'fielder' else '投手'} {c['slot'] + 1} 人目：{c['old_name']} → {c['new_name']}"
                  f"（{KIND_TEXT.get(c['kind'], c['kind'])}）" for c in moves]
        summary.append(f"選手の入れ替え：{len(moves)} 人")
    if rep["warnings"]:
        lines += ["", f"■ 確認してほしい点（{len(rep['warnings'])} 件）"] + [f"  {w}" for w in rep["warnings"]]
        summary.append(f"確認してほしい点：{len(rep['warnings'])} 件")
    changes = rep["changes"]
    lines += ["", f"■ 変わる項目（{len(changes)} 件）"]
    lines += [f"  {state.team_ref(c['team'], shown):>2} {c['item']}：{c['old']} → {c['new']}" for c in changes[:SHOW_CHANGES]]
    if len(changes) > SHOW_CHANGES:   # 表示の上限。黙って減らさない
        lines.append(f"  …ほか {len(changes) - SHOW_CHANGES} 件")
    if not changes:
        lines.append("  （変更はありません）")
    title = "反映できます。内容を確認して「新しいセーブに保存」を押してください"
    return Preview(True, title, lines, level, t_sha, b_sha, summary, report=rep)


def execute(text: pathlib.Path, base: pathlib.Path, out: pathlib.Path, checked: Preview,
            display: pathlib.Path | None = None) -> Outcome:
    """検証した時と同じテキスト・土台（・表示の設定）のときだけ書く（bp00_import.run(…, out)）。例外は外に出さない。"""
    try:
        return _execute(text, base, out, checked, display)
    except Exception as exc:  # noqa: BLE001 UI を落とさない
        return Outcome(False, "保存できませんでした。下の内容を添えて報告してください",
                       [f"{type(exc).__name__}: {exc}", f"保存先：{out}"] + _leftover_lines(out), "error", reason="unexpected")


def _dedupe(lines: list[str]) -> list[str]:
    """同じ案内を二度出さない（bp00_import と import_job の両方が出しうる。WI-0102 の J-20）。"""
    seen, out = set(), []
    for ln in lines:
        if ln and ln in seen:
            continue
        seen.add(ln)
        out.append(ln)
    return out


def _leftover_lines(out: pathlib.Path) -> list[str]:
    """保存先に跡（この取り込みのものとは限らない）が残っているときの知らせ。片付けの手順はヘルプに書く（画面には出さない）。"""
    if not import_output.leftovers(out):
        return []
    return ["", "前回の保存が途中で止まった跡があります。別の保存先を選ぶか、ヘルプの「途中で止まったとき」を見てください"]


def _execute(text: pathlib.Path, base: pathlib.Path, out: pathlib.Path, checked: Preview,
             display: pathlib.Path | None = None) -> Outcome:
    sidecar = bp00_import.sibling_sidecar(text)
    if (display is None) != (checked.display_sha256 is None) or (sidecar is None) != (checked.sidecar_sha256 is None):
        return Outcome(False, CHANGED_AFTER_CHECK, [], "error",
                       result="refused", reason="input_changed")
    if not checked.ok or not checked.text_sha256 or not checked.base_sha256:
        return Outcome(False, "先に「内容を確認」を押してください", [], "error", result="refused", reason="not_checked")
    if ((checked.report or {}).get("speed") or {}).get("format") == "modern":   # 現代形式は補正値で値が変わる
        try:
            now = velocity_param.load_offset()
        except velocity_param.VelocityParamError as exc:
            return Outcome(False, "球速の補正の設定を読めないため、保存していません。補正を選んで「保存」してください", [str(exc)], "error",
                           reason="VelocityParamError")
        if now != checked.speed.offset:
            return Outcome(False, CHANGED_AFTER_CHECK, [], "error", result="refused", reason="input_changed")
    try:
        bp00_import.check_out_path(out, base)   # 出力先の検査は CLI と同じ関数（土台と同じパス・保護した場所・既存のファイル・予約）
    except bp00_import.ImportFailed as exc:
        return Outcome(False, "この保存先には保存できません（原本やいつものセーブの場所など）", exc.problems, "error", out,
                       result="refused", reason="out_path", problem_count=len(exc.problems))
    # 検証した内容と書く内容を同じにするため、テキストと土台を作業用の写しにしてからハッシュを確かめ、写しで取り込む
    # （ハッシュを確かめた後に元のファイルが差し替えられても、確かめていない内容は書かない）
    with tempfile.TemporaryDirectory(prefix="bpb-import-") as tmp:
        t_copy, b_copy = pathlib.Path(tmp) / "text" / text.name, pathlib.Path(tmp) / "base" / base.name
        d_copy = pathlib.Path(tmp) / "display" / display.name if display is not None else None
        s_copy = pathlib.Path(tmp) / "sidecar" / sidecar.name if sidecar is not None else None
        try:
            for src, dst in ((text, t_copy), (base, b_copy), (display, d_copy), (sidecar, s_copy)):
                if src is None or dst is None:
                    continue
                dst.parent.mkdir()
                shutil.copyfile(src, dst)
            same = sha256_of(t_copy) == checked.text_sha256 and sha256_of(b_copy) == checked.base_sha256
            same = same and (d_copy is None or sha256_of(d_copy) == checked.display_sha256)
            same = same and (s_copy is None or sha256_of(s_copy) == checked.sidecar_sha256)
        except OSError as exc:
            return Outcome(False, "ファイルを読めません", [str(exc)], "error", reason=type(exc).__name__)
        if not same:
            return Outcome(False, CHANGED_AFTER_CHECK, [], "error",
                           result="refused", reason="input_changed")
        try:
            rep = bp00_import.run(t_copy, b_copy, out, d_copy, checked.speed.format, checked.speed.policy, checked.speed.offset,
                                  sidecar_path=s_copy)
        except bp00_import.ImportFailed as exc:
            left = _leftover_lines(out)
            title = "保存できませんでした" + ("（保存先に同じ名前のファイルがあります）" if left else "。ファイルは作っていません")
            return Outcome(False, title, _dedupe(exc.problems + left), "error", out, result="refused", reason="refused", problem_count=len(exc.problems))
        except (OSError, hspbs.DecodeError, KeyError) as exc:
            left = _leftover_lines(out)
            title = "保存できませんでした" + ("（保存先に同じ名前のファイルがあります）" if left else "。ファイルは作っていません")
            return Outcome(False, title, [f"{type(exc).__name__}: {exc}", f"保存先：{out}"] + left, "error", out, reason=type(exc).__name__)
    level = "warn" if rep["warnings"] else "info"
    lines = [f"保存先：{out}（元のセーブの控えと記録も同じ場所にあります）",
             "元のセーブは変わっていません。このセーブで遊ぶには「このセーブで遊ぶ」を押すか、ゲームのセーブの場所へコピーしてください"]
    lines += index_lines(rep)
    lines += [f"確認：{w}" for w in rep["warnings"]]
    return Outcome(True, "新しいセーブに保存しました", lines, level, out, rep)
