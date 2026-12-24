"""Import／Export のタブの「球速の補正値」の欄（WI-0094、2026-12-07）。

- いまの補正値（scripts/velocity_param.py の設定 work/settings/velocity.json。無ければ既定）を表示し、変更して保存できる
- 保存は velocity_param.save_offset だけで行う。既存のセーブは変えない（変わるのは、これからの Export・Import の換算と、
  ゲームの画面の現代球速表示に使う値）。現代球速表示の ON／OFF（ターボ進行パネル）とは別の操作
- 同じ UI の中の欄（Export と Import）は、保存したら両方とも表示を読み直す
- WI-0104：変更の欄（VelocityOffsetBox）は「設定」の窓だけに出す。エクスポート・インポートの窓には、今の値と「設定」のボタンだけの
  VelocityOffsetSummary を出す（保存したら読み直す）
"""
from __future__ import annotations

import pathlib
import weakref

from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QSpinBox, QVBoxLayout, QWidget

import velocity_param  # noqa: E402  scripts/ は呼ぶ側（bp00_job・import_job）が sys.path に入れる

NOTE = "ゲーム内の球速に足して、現代の球速として表示・書き出しします。"   # 人の指定（WI-0102 の E-17）。仕組みの説明はヘルプ（help.md）
_LIVE: "weakref.WeakSet[VelocityOffsetBox]" = weakref.WeakSet()
_SUMMARIES: "weakref.WeakSet[VelocityOffsetSummary]" = weakref.WeakSet()


class VelocityOffsetBox(QWidget):
    def __init__(self, settings: pathlib.Path = velocity_param.SETTINGS, on_saved=None) -> None:
        super().__init__()
        self.settings = settings
        self.on_saved = on_saved
        box = QVBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        row = QHBoxLayout()
        row.addWidget(QLabel("球速の補正"))
        self.current_label = QLabel("")
        row.addWidget(self.current_label)
        self.spin = QSpinBox()
        self.spin.setRange(velocity_param.OFFSET_MIN, velocity_param.OFFSET_MAX)
        self.spin.setSuffix(" km/h")
        self.spin.setToolTip("「保存」を押すと使われます")
        row.addWidget(self.spin)
        self.save_button = QPushButton("保存")
        self.save_button.clicked.connect(self.save)
        row.addWidget(self.save_button)
        row.addStretch(1)
        box.addLayout(row)
        note = QLabel(NOTE)
        note.setWordWrap(True)
        note.setStyleSheet("color:#5a6470")
        box.addWidget(note)
        _LIVE.add(self)
        self.refresh()

    def current(self) -> int:
        """いまの設定（毎回ファイルから読む。CLI で変えた値もそのまま使う）。読めなければ VelocityParamError。"""
        return velocity_param.load_offset(self.settings)

    def refresh(self) -> None:
        try:
            off = self.current()
        except velocity_param.VelocityParamError as exc:
            self.current_label.setText(f"補正の設定を読めません。値を選んで「保存」すると作り直します（{exc}）")
            self.current_label.setStyleSheet("color:#c0392b")
            return
        self.current_label.setText(f"現在：{off} km/h　変更：")
        self.current_label.setStyleSheet("")
        self.spin.setValue(off)

    def save(self) -> None:
        try:
            velocity_param.save_offset(self.spin.value(), self.settings)
        except (velocity_param.VelocityParamError, OSError) as exc:
            self.current_label.setText(f"補正の設定を読めません。値を選んで「保存」すると作り直します（{exc}）")
            self.current_label.setStyleSheet("color:#c0392b")
            return
        for w in list(_LIVE):
            if w.settings == self.settings:
                w.refresh()
                if w.on_saved is not None:
                    w.on_saved(self.spin.value())
        for s in list(_SUMMARIES):
            if s.settings == self.settings:
                s.refresh()


class VelocityOffsetSummary(QWidget):
    """今の球速の補正の値と「設定」のボタンだけの欄（変更は設定の窓で行う。WI-0104）。"""

    def __init__(self, open_settings, settings: pathlib.Path = velocity_param.SETTINGS) -> None:
        super().__init__()
        self.settings = settings
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        self.label = QLabel("")
        row.addWidget(self.label)
        self.settings_button = QPushButton("設定")
        self.settings_button.clicked.connect(open_settings)
        row.addWidget(self.settings_button)
        row.addStretch(1)
        _SUMMARIES.add(self)
        self.refresh()

    def refresh(self) -> None:
        try:
            self.label.setText(f"球速の補正：{velocity_param.load_offset(self.settings)} km/h")
            self.label.setStyleSheet("")
        except velocity_param.VelocityParamError as exc:
            self.label.setText(f"補正の設定を読めません。「設定」で値を選んで保存すると作り直します（{exc}）")
            self.label.setStyleSheet("color:#c0392b")
