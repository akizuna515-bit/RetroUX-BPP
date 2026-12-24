"""ターボ進行パネル（WI-0088、2026-12-06）。試遊の FCEUX（scripts/lua/turbo_agent.lua を付けて起動したもの）に指示を出す。

    work/.venv-ui/Scripts/pythonw.exe -X utf8 -m bpb_ui.turbo_panel <指示と状態のフォルダ>   （scripts/playtest_r1.py が起動する）

ボタン：シーズン終了までターボ／指定試合数までターボ（1 球団当たりの消化試合数）／停止。球速の表示の切替（WI-0093）。処理は bpb_ui/turbo_control.py。
単体の窓では作業領域の右上に開く。手順の詳しい説明はヘルプ。
WI-0104：メイン画面のサイドパネルにも埋め込む（embedded=True）。そのときは球速の補正の行とヘルプのボタンを出さない
（補正は「設定」の窓、ヘルプはメイン画面の「ヘルプ」）。
"""
from __future__ import annotations

import pathlib
import sys

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import (QApplication, QCheckBox, QHBoxLayout, QLabel, QMessageBox, QPushButton, QSpinBox, QVBoxLayout, QWidget)

import velocity_param
from bpb_ui.help import show_help  # noqa: E402
from bpb_ui import turbo_control as tc


class TurboPanel(QWidget):
    def __init__(self, folder: pathlib.Path, embedded: bool = False) -> None:
        super().__init__()
        self.embedded = embedded
        self.folder = folder
        self.status: dict | None = None
        self.setWindowTitle("ターボ進行")
        self.info = QLabel()
        self.info.setWordWrap(True)
        self.info.setMinimumWidth(0 if embedded else 460)
        self.btn_season = QPushButton("シーズン終了まで進める")
        self.btn_games = QPushButton("指定の試合数まで進める")
        self.spin = QSpinBox()
        self.spin.setRange(1, 200)
        self.spin.setValue(60)
        self.spin.setPrefix("各球団 ")
        self.spin.setSuffix(" 試合目まで")   # 開幕からの通算（WI-0102 の T-04）
        self.btn_stop = QPushButton("止める")
        self.chk_velocity = QCheckBox("球速を現代の数字で表示（試合結果は変わりません）")
        self.chk_velocity.setChecked(tc.read_velocity_display(folder) == "modern")
        self.chk_velocity.toggled.connect(self.set_velocity)
        # 補正値（WI-0094）：表示の ON／OFF とは別の設定。scripts/velocity_param.py の設定を読み書きする
        self.spin_offset = QSpinBox()
        self.spin_offset.setRange(velocity_param.OFFSET_MIN, velocity_param.OFFSET_MAX)
        self.spin_offset.setSuffix(" km/h")
        try:
            self.spin_offset.setValue(velocity_param.load_offset())
        except velocity_param.VelocityParamError:
            self.spin_offset.setValue(velocity_param.DEFAULT_OFFSET)  # 下の説明の欄に、設定ファイルが読めないことを出す
        self.btn_offset = QPushButton("保存")
        self.btn_offset.clicked.connect(self.save_offset)
        self.offset_note = QLabel()
        self.offset_note.setWordWrap(True)
        self.btn_season.clicked.connect(lambda: self.send("start", "season"))
        self.btn_games.clicked.connect(lambda: self.send("start", "games", self.spin.value()))
        self.btn_stop.clicked.connect(lambda: self.send("stop"))
        row = QHBoxLayout()
        row.addWidget(self.spin)
        row.addWidget(self.btn_games)
        # 手順の長い説明はヘルプへ移し、操作に欠かせない 2 つだけを残す（WI-0103 の決定。文言は WI-0102 のまま）
        note = QLabel("進行中は操作しない" if embedded else "進行中は操作しない\n終わったら File → Exit で終了（ここでセーブされます）")
        note.setStyleSheet("color:#5a6470")
        note.setWordWrap(True)
        lay = QVBoxLayout(self)
        for w in (self.info, self.btn_season):
            lay.addWidget(w)
        lay.addLayout(row)
        lay.addWidget(self.btn_stop)
        lay.addWidget(self.chk_velocity)
        if not embedded:
            row2 = QHBoxLayout()
            row2.addWidget(QLabel("球速の補正"))
            row2.addWidget(self.spin_offset)
            row2.addWidget(self.btn_offset)
            lay.addLayout(row2)
            lay.addWidget(self.offset_note)
            self.update_offset_note()
        lay.addWidget(note)
        if not embedded:
            help_button = QPushButton("ヘルプ")
            help_button.clicked.connect(lambda: show_help(self))
            lay.addWidget(help_button)
        else:
            lay.setContentsMargins(0, 0, 0, 0)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.timer.start(500)
        self.refresh()

    def set_folder(self, folder: pathlib.Path) -> None:
        """指示と状態のフォルダを替える（メイン画面がゲームを起動し直したとき）。"""
        self.folder = folder
        self.status = None
        self.chk_velocity.blockSignals(True)
        self.chk_velocity.setChecked(tc.read_velocity_display(folder) == "modern")
        self.chk_velocity.blockSignals(False)
        self.refresh()

    def refresh(self) -> None:
        st = tc.read_status(self.folder)
        if st is not None:
            self.status = st
        elif self.status is not None:
            self.status["_age"] = self.status.get("_age", 0) + 0.5
        self.info.setText("\n".join(tc.describe(self.status)))
        ok, _ = tc.can_start(self.status)
        running = bool(self.status) and self.status.get("state") in ("running", "stopping")
        self.btn_season.setEnabled(ok)
        self.btn_games.setEnabled(ok and not tc.in_series(self.status))   # 日本シリーズは「シーズン終了まで」で最後まで（WI-0117）
        self.btn_stop.setEnabled(running)

    def set_velocity(self, modern: bool) -> None:
        try:
            tc.write_velocity_display(self.folder, "modern" if modern else "original")
        except OSError as exc:
            QMessageBox.warning(self, "球速の表示", f"操作を受け付けられませんでした。もう一度押してください（{exc}）")

    def save_offset(self) -> None:
        try:
            velocity_param.save_offset(self.spin_offset.value())
            tc.write_display(self.folder, offset=self.spin_offset.value())
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "球速の補正", f"操作を受け付けられませんでした。もう一度押してください（{exc}）")
        self.update_offset_note()

    def update_offset_note(self) -> None:
        try:
            cur = velocity_param.load_offset()
        except velocity_param.VelocityParamError as exc:
            self.offset_note.setText(f"⚠ 球速の補正の設定を読めません。値を選んで「保存」してください（{exc}）")
            return
        lo, hi = velocity_param.modern_range(cur)
        text = f"現在 {cur} km/h（画面の球速 {lo}〜{hi} km/h）。セーブの能力値は変わりません"
        gen = tc.read_source_offset(self.folder)
        if gen is not None and gen != cur:
            text += f"\n⚠ このセーブは補正 {gen} km/h 用に作られています（現在 {cur} km/h）。表示の球速が実際とずれます"
        self.offset_note.setText(text)

    def send(self, action: str, mode: str = "", target: int = 0) -> None:
        ok, why = tc.can_start(self.status)
        if action == "start" and not ok:
            QMessageBox.warning(self, "ターボ進行", why)
            return
        try:
            tc.write_command(self.folder, tc.Command(tc.next_seq(self.folder), action, mode, target))
        except OSError as exc:
            QMessageBox.warning(self, "ターボ進行", f"操作を受け付けられませんでした。もう一度押してください（{exc}）")


def main() -> int:
    folder = pathlib.Path(sys.argv[1]).resolve()
    folder.mkdir(parents=True, exist_ok=True)
    app = QApplication(sys.argv)
    w = TurboPanel(folder)
    w.show()
    place_right(w)
    return app.exec()


def place_right(w: QWidget) -> None:
    """作業領域の右上に置く（FCEUX は fceux.cfg の位置＝左上。重ならないように。WI-0104）。"""
    area = w.screen().availableGeometry()
    frame = w.frameGeometry()
    w.move(area.right() + 1 - frame.width(), area.top())


if __name__ == "__main__":
    raise SystemExit(main())
