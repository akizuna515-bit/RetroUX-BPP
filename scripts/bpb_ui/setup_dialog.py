"""初回設定の画面（WI-0115、2026-12-20）。FCEUX と ROM を指定して、所定の場所に写す。

確認と配置そのものは setup_check.py。この画面は、選んだファイルをその場で確かめて状態を出し、
「設定してゲームを開始」で写す。キャンセルでは何も書かない。
"""
from __future__ import annotations

import pathlib

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QApplication, QDialog, QFileDialog, QGridLayout, QHBoxLayout, QLabel, QMessageBox, QPushButton,
                               QVBoxLayout)

from bpb_ui import APP_VERSION, setup_check as sc

OK_COLOR = "#1f7a4d"
NG_COLOR = "#b03a3a"
PENDING_COLOR = "#8a5a12"
PENDING_TEXT = "確認済み（開始の時に写します）"
DIALOG_WIDTH = 640   # 論理ピクセル。フルHD・拡大率 150%（論理 1280 幅）でも画面に収まる幅


class SetupDialog(QDialog):
    def __init__(self, root: pathlib.Path = sc.ROOT, parent=None) -> None:
        super().__init__(parent)
        self.root = root
        self.pending_fceux: dict[str, bytes] | None = None
        self.pending_rom: bytes | None = None
        self.fceux_error: str | None = None
        self.rom_error: str | None = None
        self.setWindowTitle(f"RetroUX-BPP {APP_VERSION}　初回設定")
        lay = QVBoxLayout(self)
        head = QLabel("<b>RetroUX-BPP　初回設定</b>")
        head.setStyleSheet("font-size:15pt")
        lay.addWidget(head)
        intro = QLabel("ベストプレープロ野球スペシャルを遊ぶために、次の 2 つのファイルを指定してください。\n"
                       "指定したファイルは確かめてから、RetroUX-BPP のフォルダの中に写します（元のファイルは変えません）。")
        intro.setWordWrap(True)
        lay.addWidget(intro)
        grid = QGridLayout()
        for col, text in enumerate(("項目", "操作", "状態")):
            grid.addWidget(QLabel(f"<b>{text}</b>"), 0, col)
        self.fceux_state = QLabel()
        self.rom_state = QLabel()
        for row, (name, hint, slot, state) in enumerate((
                ("FCEUX 2.6.6（64bit）", "fceux-2.6.6-win64.zip か、展開した fceux64.exe", self.pick_fceux, self.fceux_state),
                ("ゲーム ROM（.nes）", "ベストプレープロ野球スペシャル（PRG0 版）。ファイル名は自由", self.pick_rom, self.rom_state)), start=1):
            label = QLabel(f"{name}<br><span style='color:#666'>{hint}</span>")
            label.setWordWrap(True)
            grid.addWidget(label, row, 0)
            button = QPushButton("ファイルを選択…")
            button.clicked.connect(slot)
            grid.addWidget(button, row, 1, Qt.AlignmentFlag.AlignTop)
            state.setWordWrap(True)
            state.setMinimumWidth(180)
            grid.addWidget(state, row, 2)
        grid.setColumnStretch(0, 2)
        grid.setColumnStretch(2, 3)
        lay.addLayout(grid)
        link = QPushButton("FCEUX 公式ダウンロードページを開く")
        link.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(sc.FCEUX_DOWNLOAD_URL)))
        note = QLabel("FCEUX は「fceux-2.6.6-win64.zip」を入手してください。展開しなくてもかまいません。")
        note.setWordWrap(True)
        row = QHBoxLayout()
        row.addWidget(link)
        row.addStretch(1)
        lay.addLayout(row)
        lay.addWidget(note)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        self.cancel_button = QPushButton("キャンセル")
        self.cancel_button.clicked.connect(self.reject)
        self.ok_button = QPushButton("設定してゲームを開始")
        self.ok_button.setDefault(True)
        self.ok_button.clicked.connect(self.apply)
        buttons.addWidget(self.cancel_button)
        buttons.addWidget(self.ok_button)
        lay.addLayout(buttons)
        self.setFixedWidth(DIALOG_WIDTH)
        self.refresh()

    def showEvent(self, event) -> None:  # noqa: N802 Qt の名前
        """画面のまん中に出す（親の窓が無いので、Qt の既定の位置だと画面の外にはみ出ることがある）。"""
        super().showEvent(event)
        screen = self.screen() or QApplication.primaryScreen()
        if screen is not None:
            area = screen.availableGeometry()
            frame = self.frameGeometry()
            frame.moveCenter(area.center())
            self.move(max(area.left(), frame.left()), max(area.top(), frame.top()))

    # --- 状態 ---
    def _show(self, label: QLabel, color: str, text: str) -> None:
        label.setText(text)
        label.setStyleSheet(f"color:{color}")

    def refresh(self) -> None:
        """状態の欄を出し直す。選んだファイルが合わなかったときの理由は、その項目で合うファイルを選ぶまで残す。"""
        f, r = sc.fceux_status(self.root), sc.rom_status(self.root)
        for label, status, pending, error in ((self.fceux_state, f, self.pending_fceux, self.fceux_error),
                                              (self.rom_state, r, self.pending_rom, self.rom_error)):
            if error:
                keep = "\n（設定済みのものを、そのまま使います）" if status.ok else ""
                self._show(label, NG_COLOR, f"使えません：{error}{keep}")
            elif pending is not None:
                self._show(label, PENDING_COLOR, PENDING_TEXT)
            else:
                self._show(label, OK_COLOR if status.ok else NG_COLOR, status.detail)
        ready_f = f.ok or self.pending_fceux is not None
        ready_r = r.ok or self.pending_rom is not None
        self.ok_button.setEnabled(ready_f and ready_r)
        self.adjustSize()   # 理由の文が長いときは、窓の高さを伸ばして全部見せる（幅は固定）

    def _confirm_replace(self, what: str) -> bool:
        answer = QMessageBox.question(self, "置き換えの確認", f"{what}はすでに設定済みです。指定したファイルで置き換えますか？\n"
                                      "（セーブデータは消えません）", QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                      QMessageBox.StandardButton.No)
        return answer == QMessageBox.StandardButton.Yes

    # --- 選ぶ（ファイルの窓から、または試験から直接） ---
    def pick_fceux(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "FCEUX を選ぶ", str(pathlib.Path.home() / "Downloads"),
                                              "FCEUX（fceux-2.6.6-win64.zip・fceux64.exe） (*.zip *.exe);;すべてのファイル (*)")
        if path:
            self.choose_fceux(pathlib.Path(path))

    def pick_rom(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "ゲーム ROM を選ぶ", str(pathlib.Path.home()),
                                              "ファミコンの ROM (*.nes);;すべてのファイル (*)")
        if path:
            self.choose_rom(pathlib.Path(path))

    def choose_fceux(self, path: pathlib.Path, confirm: bool = True) -> bool:
        if confirm and sc.fceux_status(self.root).ok and not self._confirm_replace("FCEUX"):
            return False
        try:
            self.pending_fceux = sc.read_fceux(path)
        except (sc.SetupError, OSError) as exc:
            self.pending_fceux = None
            self.fceux_error = str(exc)
            self.refresh()
            return False
        self.fceux_error = None
        self.refresh()
        return True

    def choose_rom(self, path: pathlib.Path, confirm: bool = True) -> bool:
        if confirm and sc.rom_status(self.root).ok and not self._confirm_replace("ゲーム ROM"):
            return False
        try:
            self.pending_rom = sc.read_rom(path)
        except (sc.SetupError, OSError) as exc:
            self.pending_rom = None
            self.rom_error = str(exc)
            self.refresh()
            return False
        self.rom_error = None
        self.refresh()
        return True

    # --- 写す ---
    def apply(self) -> None:
        try:
            if self.pending_fceux is not None:
                sc.install_fceux(self.pending_fceux, self.root)
                self.pending_fceux = None
            if self.pending_rom is not None:
                sc.install_rom(self.pending_rom, self.root)
                self.pending_rom = None
        except (sc.SetupError, OSError) as exc:
            QMessageBox.warning(self, "設定できませんでした", f"ファイルを写せませんでした。\n{exc}\n\n"
                                "RetroUX-BPP のフォルダに書き込めるか（読み取り専用の場所や、同期中のフォルダでないか）を確かめてください。")
            self.refresh()
            return
        self.refresh()
        if sc.fceux_status(self.root).ok and sc.rom_status(self.root).ok:
            self.accept()
