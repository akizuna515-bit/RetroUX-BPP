"""RetroUX-BPP の起動の入口（WI-0115、2026-12-20）。RetroUX-BPP.cmd・setup.cmd から起動する。

    runtime/python/pythonw.exe -X utf8 -m bpb_ui.launcher [--setup] [アプリへの引数…]

0. フォルダの場所に半角英数字でない文字があれば、理由を出して終わる（FCEUX 2.6.6 がセーブを書けないため。setup_check.location_problem）
1. FCEUX と ROM がそろっているかを確かめる（setup_check）。足りなければ初回設定の画面を出す。--setup なら、そろっていても出す
2. 画面でキャンセルしたら、何も起動せずに終わる
3. そろったら、同じプロセスで RetroUX-BPP（bpb_ui.app）を起動する
4. 上書きの更新で同梱の Python に古いファイルが残っていたら、知らせる（起動は続ける）
"""
from __future__ import annotations

import sys

from PySide6.QtWidgets import QApplication, QMessageBox

from bpb_ui import setup_check as sc


def needs_setup() -> bool:
    return not (sc.fceux_status().ok and sc.rom_status().ok)


def warn_leftovers(app: QApplication) -> None:
    extra = sc.runtime_leftovers()
    if not extra:
        return
    shown = "\n".join(extra[:10]) + ("\n…" if len(extra) > 10 else "")
    QMessageBox.warning(None, "RetroUX-BPP：古いファイルが残っています",
                        f"同梱の Python（runtime\\python）に、この版の配布物に無いファイルが {len(extra)} 件あります。\n{shown}\n\n"
                        "前の版の上に展開したときに残ったものです。動かないときは、RetroUX-BPP を閉じてから runtime フォルダだけを消し、"
                        "ZIP をもう一度展開してください（セーブ・FCEUX・ROM は runtime の外にあるので消えません）。")


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    force = "--setup" in args
    rest = [a for a in args if a != "--setup"]
    app = QApplication.instance() or QApplication(sys.argv[:1])
    problem = sc.location_problem()
    if problem:   # 何も写さず、ゲームも起動しない（セーブが書かれない場所で遊ばせない）
        QMessageBox.critical(None, "RetroUX-BPP：この場所では起動できません", problem)
        return 1
    warn_leftovers(app)
    if force or needs_setup():
        from bpb_ui.setup_dialog import SetupDialog
        dialog = SetupDialog()
        if dialog.exec() != SetupDialog.DialogCode.Accepted:
            return 1
    from bpb_ui import app as bpp_app
    return bpp_app.main(rest)


if __name__ == "__main__":
    raise SystemExit(main())
