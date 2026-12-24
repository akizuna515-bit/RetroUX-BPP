"""GUI のヘルプ（WI-0102）。同じフォルダの help.md を読んで、窓に表示するだけの簡易なもの。"""
from __future__ import annotations

import os
import pathlib

from PySide6.QtWidgets import QDialog, QTextBrowser, QVBoxLayout, QWidget

from bpb_ui import APP_VERSION

HELP_FILE = pathlib.Path(__file__).resolve().parent / "help.md"


def dev_mode() -> bool:
    """開発用の表示（試験の起動・ダミーの表示・イベントログ）を出すか。環境変数 RETROUX_BPP_DEV=1 か、app の --dev。"""
    return os.environ.get("RETROUX_BPP_DEV") == "1"


def version_line() -> str:
    """ヘルプのいちばん上に出す版の行。配布データの README の「対応版」は、利用者がここで確かめる（WI-0113）。"""
    try:
        import bp00_import   # scripts/ が import の道に入っているとき（app から開いたとき）
        importer = bp00_import.IMPORTER_VERSION
    except ImportError:
        importer = "不明"
    return f"版：RetroUX-BPP {APP_VERSION}（インポートの処理 {importer}）"


def help_text() -> str:
    try:
        body = HELP_FILE.read_text(encoding="utf-8")
    except OSError as exc:
        body = f"# ヘルプ\n\nヘルプを読めません（{exc}）"
    head, sep, rest = body.partition("\n")
    if head.startswith("# "):   # 見出しの直後に版の行を置く
        return f"{head}\n\n{version_line()}\n{sep}{rest}"
    return f"{version_line()}\n\n{body}"


def show_help(parent: QWidget | None = None) -> QDialog:
    dlg = QDialog(parent)
    dlg.setWindowTitle(f"ヘルプ（RetroUX-BPP {APP_VERSION}）")
    view = QTextBrowser(dlg)
    view.setOpenExternalLinks(True)
    view.setMarkdown(help_text())
    box = QVBoxLayout(dlg)
    box.addWidget(view)
    # 作業領域に収まる大きさで開く（フルHD・拡大率 150% では作業領域の高さが論理 672 で、720 は入らない。WI-0103 の実測）
    from PySide6.QtGui import QGuiApplication
    area = (parent.screen() if parent is not None else QGuiApplication.primaryScreen()).availableGeometry()
    # 親（サイドパネル）があれば、その上に重ねて開く（ゲーム画面を隠さない。WI-0104）
    left = parent.frameGeometry().x() if parent is not None else area.x() + (area.width() - 640) // 2
    dlg.resize(min(640, area.right() - left - 20), min(720, area.height() - 60))
    dlg.move(left, area.y() + 10)
    dlg.show()
    return dlg
