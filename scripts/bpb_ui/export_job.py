"""UI の Export タブの処理（WI-0066・IO-6）。Qt に依存しない（試験しやすくするため）。

- 書き出しは scripts/bpp_export.py の export() をそのまま呼ぶ。UI から書いても CLI と同じ出力になる
- 読むだけ・元のセーブを変えない・上書きしない・途中までの出力を残さない、は export() が守る
- このモジュールは、既定の出力先を決めること、結果とエラーを人が読める文に直すことだけをする
"""
from __future__ import annotations

import datetime
import os
import pathlib
import subprocess
import sys
from dataclasses import dataclass, field

HERE = pathlib.Path(__file__).resolve().parent
SCRIPTS = HERE.parent
ROOT = SCRIPTS.parent
sys.path.insert(0, str(SCRIPTS))
import bpp_export  # noqa: E402
import hspbs  # noqa: E402

DEFAULT_SAVE = ROOT / "tools" / "fceux" / "sav" / "bpbs_prg0.sav"
EXPORT_ROOT = ROOT / "work" / "exports"
TABLE_LABELS = {"all": "成績と選手データ", "stats": "成績だけ", "roster": "選手データだけ"}


def missing_save_lines(save: pathlib.Path) -> list[str]:
    """セーブが無いときに見せる行。いつものセーブ（DEFAULT_SAVE）なら、作り方も案内する（WI-0116）。

    FCEUX はゲームを終えたときに初めて .sav を書くので、初めての起動のあいだは、いつものセーブがまだ無い。
    """
    lines = [str(save)]
    if save.resolve() == DEFAULT_SAVE.resolve():
        lines += ["",
                  "まだセーブがありません。セーブは、ゲーム（FCEUX）を終えたときに作られます。次の順で作ってください：",
                  "1. FCEUX の窓で START を押し、ゲームのメニューが出るまで進めます",
                  "2. FCEUX のメニューの File → Exit でゲームを終えます（パネルは開いたままでかまいません）",
                  "3. 上の場所にセーブができたら、もう一度同じボタンを押します",
                  "（FCEUX の File → Save State で保存したファイルはステートなので、ここでは使えません）"]
    return lines


@dataclass
class JobResult:
    ok: bool
    title: str
    lines: list[str] = field(default_factory=list)
    out: pathlib.Path | None = None
    level: str = "info"  # info / warn / error
    record: dict | None = None   # bpp_export.export() の結果（書けたとき。イベントログの要点を作るのに使う）
    reason: str = ""             # 失敗の種類（イベントログに書く短い名前。文ではない）


def default_out_dir(save: pathlib.Path, now: datetime.datetime | None = None) -> pathlib.Path:
    """work/exports/<日時>-<セーブの名前>（毎回新しいフォルダ。既存のものは使わない）。"""
    stamp = (now or datetime.datetime.now()).strftime("%Y%m%d-%H%M%S")
    base = EXPORT_ROOT / f"{stamp}-{save.stem}"
    out, n = base, 1
    while out.exists():
        n += 1
        out = base.with_name(f"{base.name}-{n}")
    return out


def clean_path(text: str) -> pathlib.Path | None:
    """入力欄の文字をパスにする。前後の空白と引用符（エクスプローラーの「パスのコピー」が付ける）を取り、相対パスはプロジェクトのルートを基準にする。"""
    text = text.strip().strip('"').strip()
    if not text:
        return None
    p = pathlib.Path(text)
    return (p if p.is_absolute() else ROOT / p).resolve()


def run(save: pathlib.Path, out: pathlib.Path, tables: str = "all", write_csv: bool = True, write_json: bool = True) -> JobResult:
    """書き出して、結果を JobResult にする。例外は外に出さず、人が読める文にする。"""
    try:
        return _run(save, out, tables, write_csv, write_json)
    except Exception as exc:  # noqa: BLE001 UI を落とさない。想定していない例外も、型の名前つきで見せる
        return JobResult(False, "エクスポートできませんでした。ファイルは作っていません。下の内容を添えて報告してください",
                         [f"{type(exc).__name__}: {exc}"], level="error", reason="unexpected")


def _run(save: pathlib.Path, out: pathlib.Path, tables: str, write_csv: bool, write_json: bool) -> JobResult:
    if not save.is_file():
        return JobResult(False, "セーブが見つかりません", missing_save_lines(save), level="error", reason="missing_file")
    try:
        res = bpp_export.export(save, out, write_csv=write_csv, write_json=write_json, tables=tables)
    except bpp_export.SourceChangedError as exc:
        return JobResult(False, "セーブが書き換え中でした。ゲームを終了（File → Exit）してから、もう一度エクスポートしてください", [],
                         level="error", reason="SourceChangedError")
    except bpp_export.ExportError as exc:
        return JobResult(False, "エクスポートできませんでした", [str(exc)], level="error", reason="ExportError")
    except hspbs.DecodeError as exc:
        return JobResult(False, "セーブとして読めないファイルです", [str(exc)], level="error", reason="DecodeError")
    except OSError as exc:
        return JobResult(False, "ファイルを読み書きできませんでした（場所・空き容量を確認してください）", [str(exc)], level="error", reason="OSError")
    lines = [f"成績表の範囲：{TABLE_LABELS[tables]}", f"保存先：{res['out']}（{len(res['files'])} 個のファイル）",
             "元のセーブは変更していません"]
    level = "info"
    if res["phase"] == "japan_series":
        level = "warn"
        lines.append("日本シリーズ中のセーブのため、優勝 2 球団の公式戦の成績は空欄にしました")
    bad = res["checks"]["mismatched"] if res["checks"]["checked"] else []
    if bad:   # 不一致が 0 のときは出さない
        level = "warn"
        lines.append(f"球団と個人の成績が {len(bad)} 件合いません")
    for w in res["warnings"]:
        level = "warn"
        lines.append(f"確認：{w}")
    title = "エクスポートしました" if level == "info" else "エクスポートしました（確認してほしい点があります）"
    return JobResult(True, title, lines, pathlib.Path(res["out"]), level, record=res)


def open_folder(path: pathlib.Path) -> None:
    """出力先のフォルダをエクスプローラーで開く（Windows）。"""
    if sys.platform == "win32":
        os.startfile(str(path))  # noqa: S606 利用者が選んだ出力先を開くだけ
    else:
        subprocess.Popen(["xdg-open", str(path)])
