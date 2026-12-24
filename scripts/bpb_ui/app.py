"""RetroUX-BPB の最小 UI（WI-0018）。左上に FCEUX（外部の窓）、右上に情報パネル、下段にイベントログ。

    runtime/python/pythonw.exe -X utf8 -m bpb_ui.launcher   （RetroUX-BPP.cmd・scripts/ui.cmd から。初回設定の後にこの main を呼ぶ。開発では work/.venv-ui）
    work/.venv-ui/Scripts/python.exe -X utf8 -m bpb_ui.app --selftest 25   （隔離 FCEUX で配置を確かめて結果を JSON で出す）
    work/.venv-ui/Scripts/python.exe -X utf8 -m bpb_ui.app --replay <ログ.jsonl> [--selftest 5 --shot <png>]
                                                                        （過去のセッションのログを表示する。FCEUX は起動しない）

- FCEUX の起動と監視は scripts/bpb_session.py（別プロセス）が行い、UI はそのログ（JSONL）を追って表示するだけ。
  UI が落ちても、セッションとログは続く。
- FCEUX の窓は pid で探し、位置だけを左上に動かす（大きさは変えない、フォーカスを奪わない）。Lua のコンソールは右下に寄せて最小化する。
- 順位・勝敗は、起動時はバッテリーセーブ（.sav）から、プレイ中は監視スクリプトの「順位表の観測」イベントから表示する。
  年度・クール・個人成績はまだ取れないので、ダミーであることを画面に出す。
- Export タブ（WI-0066）：セーブを選んで、成績と能力・編成を CSV・JSON に書き出す（bpp_export.py と同じ処理。読むだけ）。
  WI-0089：形式に BP00 テキスト＋球団表示 JSON（基本）・両方を足した（bpb_ui/bp00_job.py。bp00_export.py --all と同じバイト列）。
  WI-0094：BP00 の球速の形式（現代球速形式＝標準／内部球速形式）と、球速の補正値の表示・変更（bpb_ui/velocity_widget.py）。
- 表示の状態は bpb_ui/state.py（Qt に依存しない）が持つ。巻き戻し前の timeline の試合は履歴として薄く出し、数えない。
"""

from __future__ import annotations

import argparse
import datetime
import json
import pathlib
import subprocess
import sys

from PySide6.QtCore import QPoint, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QGuiApplication, QPainter, QPen, QPixmap
from PySide6.QtWidgets import (QApplication, QBoxLayout, QCheckBox, QComboBox, QFileDialog, QGroupBox, QHBoxLayout, QLabel, QLineEdit,
                               QListWidget, QListWidgetItem, QHeaderView, QMessageBox, QPlainTextEdit, QPushButton, QSplitter, QTableWidget, QTableWidgetItem,
                               QVBoxLayout, QWidget)

HERE = pathlib.Path(__file__).resolve().parent
SCRIPTS = HERE.parent
ROOT = SCRIPTS.parent
sys.path.insert(0, str(SCRIPTS))
import bpb_log  # noqa: E402
import hspbs  # noqa: E402
import io_eventlog  # noqa: E402

from bpb_ui import bp00_job, export_job, launch_job, layout, state, win32  # noqa: E402
from bpb_ui.help import dev_mode, show_help  # noqa: E402
from bpb_ui.import_tab import ImportTab  # noqa: E402
from bpb_ui.velocity_widget import VelocityOffsetBox, VelocityOffsetSummary  # noqa: E402
from bpb_ui.turbo_panel import TurboPanel  # noqa: E402
from bpb_ui import turbo_control  # noqa: E402
import velocity_param  # noqa: E402

TEAMS = state.TEAMS
CATEGORY_COLOR = {"SYSTEM": "#5a6470", "PENNANT": "#1f7a4d", "ROSTER": "#8a5a12"}
KIND_COLOR = {"error": "#b03a3a", "warn": "#a86b00", "hypothesis": "#8a5a12"}
STALE_COLOR = "#9aa19d"
DUMMY_STYLE = "background:#fff4d6;padding:2px 6px;border-radius:4px"
PLACE_TRIES = 40
SESSION_STDERR = "session_stderr.txt"   # セッション（bpb_session.py）のエラーの出力。セッションのログのフォルダに置く
RECENT_GAMES = 6
# サイドパネルの見た目（WI-0103 の実機の確認で決めた値。output/ux-layout/live/config.json の standings_font_pt・standings_row_h・button_min_h）
STANDINGS_PT = 11
STANDINGS_MIN_ROW = 22
FOOTER_BUTTON_H = 30
LEAGUE_COLOR = {"セ": "#e6f0fa", "パ": "#fdeee2"}   # 順位表の行の地の色（セは青、パは橙の淡い色。2026-12-17 の依頼者の確認）
TWO_COLUMN_MIN_W = 680   # これより狭いと、順位表と最近の試合を上下に並べる
SYSTEM_PYTHON = pathlib.Path(sys.executable)


class QuitOnClose(QWidget):
    """パネルとログのどちらを閉じても UI 全体を終える（片方だけ残ると、閉じたのか分からなくなるため）。"""

    def closeEvent(self, event) -> None:  # noqa: N802 Qt の名前
        event.accept()
        QApplication.quit()


EXPORT_SAVE_TITLE = "セーブしてからエクスポート"
EXPORT_SAVE_QUESTION = ("ゲームが動いています。いつものセーブは、ゲームを終えたときに書かれるので、今のファイルには最新の進み具合が入っていません。\n\n"
                        "ゲームをいったん終えてセーブしてから、エクスポートしますか？（エクスポートの後、ゲームを起動し直します）\n\n"
                        "「いいえ」なら、最後に終えたときのセーブでエクスポートします。")
STALE_EXPORT_NOTE = "注意：ゲームが動いているため、ゲームの中の最新の進み具合は入っていません（最後にゲームを終えたときのセーブです）"


OTHER_FCEUX_TITLE = "前のゲームが動いています"
OTHER_FCEUX_QUESTION = ("前に起動した FCEUX が、まだ動いています（{n} 個）。\n\n"
                        "このまま新しいゲームを起動すると、2 つの FCEUX が同じセーブを使い、後から終わったほうが、"
                        "もう一方の進み具合を上書きします。\n\n"
                        "前の FCEUX を終えてから（そのときセーブが書かれます）、ゲームを起動しますか？\n"
                        "「いいえ」なら、何もしません。")
OTHER_FCEUX_YES = "はい（前のゲームを終えてから）"
OTHER_FCEUX_WAIT = 20.0   # 前の FCEUX が終わるのを待つ秒数（stop_game と同じ）
OTHER_FCEUX_LEFT = "前の FCEUX が終わりませんでした。FCEUX の File → Exit で終えてから「ゲームを起動」を押してください"
OTHER_FCEUX_KEPT = "前の FCEUX が動いているため、起動していません。終えてから「ゲームを起動」を押してください"
# 起動するモードごとの FCEUX の実行ファイル（bpb_session.py の FCEUX_DIR・SESSION_SANDBOX と同じ場所。セーブはその sav に書かれる）
FCEUX_EXE = {"play": ROOT / "tools" / "fceux" / "fceux64.exe", "sandbox": ROOT / "work" / "tmp" / "fceux-session" / "fceux64.exe"}


def ask_yes_no(parent: QWidget, title: str, text: str, yes_label: str = "はい（セーブしてから）") -> bool:
    box = QMessageBox(QMessageBox.Question, title, text, parent=parent)
    yes = box.addButton(yes_label, QMessageBox.AcceptRole)
    box.addButton("いいえ", QMessageBox.RejectRole)
    box.setDefaultButton(yes)
    box.exec()
    return box.clickedButton() is yes


class ExportTab(QWidget):
    """セーブを書き出すタブ（WI-0066・IO-6、WI-0089）。

    形式：BP00 テキスト＋球団表示 JSON（基本。bpb_ui/bp00_job.py）／両方（BP00＋JSON と、tables/ に成績・能力）／
    成績・能力の CSV・JSON だけ（bpb_ui/export_job.py → bpp_export.export()。CLI と同じ）。
    読むだけ。元のセーブは変えない。出力先は毎回新しいフォルダ（既定は work/exports/<日時>-<セーブの名前>）。
    """

    def __init__(self, controller: "Controller", iolog: io_eventlog.IoLog | None = None) -> None:
        super().__init__()
        self.c = controller
        self.confirm = ask_yes_no   # 試験では差し替える
        self.iolog = iolog or io_eventlog.IoLog("ui")   # WI-0070。work/iolog/ に書く（セッションのログには書かない）
        box = QVBoxLayout(self)
        row = QHBoxLayout()
        row.addWidget(QLabel("セーブ"))
        self.save = QLineEdit(str(export_job.DEFAULT_SAVE))
        self.save.setToolTip("セーブ（.sav）かステート（.fc0 など）。このファイルは変更しません")
        row.addWidget(self.save, 1)
        pick = QPushButton("参照…")
        pick.clicked.connect(self.pick_save)
        row.addWidget(pick)
        box.addLayout(row)
        row = QHBoxLayout()
        row.addWidget(QLabel("エクスポートする内容"))
        self.kind = QComboBox()
        for key, label in bp00_job.KIND_LABELS.items():
            self.kind.addItem(label, key)
        self.kind.setToolTip("選手データと球団設定をセットでエクスポートします。インポートでそのまま使えます")
        self.kind.currentIndexChanged.connect(lambda _: self.update_kind())
        row.addWidget(self.kind)
        row.addWidget(QLabel("球速の書き方"))
        self.speed_format = QComboBox()   # WI-0094。BP00 の投手の球速の欄の書き方（先頭のメタデータの行に記録する）
        self.speed_format.addItem("球速の補正", "modern")
        self.speed_format.addItem("ゲーム内の球速（従来の BP00 と同じ）", "internal")
        self.speed_format.setToolTip("テキストに書く球速")
        row.addWidget(self.speed_format)
        row.addStretch(1)
        box.addLayout(row)
        self.velocity = VelocityOffsetBox()
        box.addWidget(self.velocity)
        row = QHBoxLayout()
        row.addWidget(QLabel("成績表の範囲"))
        self.tables = QComboBox()
        for key, label in export_job.TABLE_LABELS.items():
            self.tables.addItem(label, key)
        row.addWidget(self.tables)
        self.csv = QCheckBox("CSV（Excel で開けます）")
        self.csv.setChecked(True)
        self.json = QCheckBox("JSON（ほかのツール用）")
        self.json.setChecked(True)
        row.addWidget(self.csv)
        row.addWidget(self.json)
        row.addStretch(1)
        box.addLayout(row)
        row = QHBoxLayout()
        row.addWidget(QLabel("保存先"))
        self.out = QLineEdit("")
        self.out.setPlaceholderText("空欄なら新しいフォルダを自動で作ります")
        self.out.setToolTip("空のフォルダを選んでください。既存のファイルは上書きしません")
        row.addWidget(self.out, 1)
        pick_out = QPushButton("参照…")
        pick_out.clicked.connect(self.pick_out)
        row.addWidget(pick_out)
        box.addLayout(row)
        row = QHBoxLayout()
        self.run_button = QPushButton("エクスポート")
        self.run_button.clicked.connect(self.run)
        self.open_button = QPushButton("保存先を開く")
        self.open_button.setEnabled(False)
        self.open_button.clicked.connect(self.open_out)
        row.addWidget(self.run_button)
        row.addWidget(self.open_button)
        row.addStretch(1)
        box.addLayout(row)
        self.result = QPlainTextEdit()
        self.result.setReadOnly(True)
        self.result.setPlaceholderText("結果がここに表示されます")
        box.addWidget(self.result, 1)
        self.last: export_job.JobResult | None = None
        self.update_kind()

    def update_kind(self) -> None:
        """BP00＋JSON だけのときは、成績・能力の選び方（対象・CSV・JSON）を使わない。"""
        tables = self.kind.currentData() != "bp00"
        for w in (self.tables, self.csv, self.json):
            w.setEnabled(tables)
        self.speed_format.setEnabled(self.kind.currentData() != "tables")

    def pick_save(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "セーブを選択", str(pathlib.Path(self.save.text()).parent),
                                              "セーブとステート (*.sav *.fc0 *.fc1 *.fc2 *.fc3 *.fc4 *.fc5 *.fc6 *.fc7 *.fc8 *.fc9);;すべて (*)")
        if path:
            self.save.setText(path)

    def pick_out(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "保存先（空のフォルダ）を選択", str(export_job.EXPORT_ROOT))
        if path:
            self.out.setText(path)

    def run(self) -> None:
        """エクスポートする。いつものセーブを選んでいてゲームが動いていれば、先にゲームを終えてセーブを書かせるかを尋ねる（WI-0116）。
        FCEUX はゲームを終えたときにしか .sav を書かないので、動いている間のいつものセーブは古い（実機で、シーズンを終えた後の
        エクスポートの成績が 0 になった）。終えたときは、エクスポートの後にゲームを起動し直す（FCEUX は 1 つのまま）。"""
        save = export_job.clean_path(self.save.text())
        stale, restart = False, False
        if save is not None and self.game_running() and save.resolve() == export_job.DEFAULT_SAVE.resolve():
            if self.confirm(self, EXPORT_SAVE_TITLE, EXPORT_SAVE_QUESTION):
                QApplication.setOverrideCursor(Qt.WaitCursor)
                try:
                    ended = self.c.end_game()
                finally:
                    QApplication.restoreOverrideCursor()
                if not ended:
                    self.show_result(export_job.JobResult(False, "ゲームが終わらなかったため、エクスポートしていません", [
                        "FCEUX の File → Exit でゲームを終えてから、もう一度押してください"], level="error", reason="game_running"))
                    return
                restart = True
            else:
                stale = True
        res = self.export(save)
        self.show_result(res)
        if stale:
            self.result.appendPlainText("\n" + STALE_EXPORT_NOTE)
        if save is not None:
            self.log_result(save, res)
        if restart:
            self.c.start("play")
            self.result.appendPlainText("\nゲームを起動し直しました。")

    def game_running(self) -> bool:
        running = getattr(self.c, "game_running", None)   # パネルの外（試験）では無い
        return bool(running and running())

    def export(self, save: pathlib.Path | None) -> "export_job.JobResult":
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            if save is None:
                res = export_job.JobResult(False, "エクスポートするセーブを選んでください", level="error")
            else:
                out = export_job.clean_path(self.out.text()) or export_job.default_out_dir(save)
                kind = self.kind.currentData()
                if kind == "tables":
                    res = export_job.run(save, out, self.tables.currentData(), self.csv.isChecked(), self.json.isChecked())
                else:
                    res = bp00_job.run(save, out, kind == "both", self.tables.currentData(), self.csv.isChecked(), self.json.isChecked(),
                                       self.speed_format.currentData(), self.velocity.current())
        except velocity_param.VelocityParamError as exc:
            res = export_job.JobResult(False, "球速の補正の設定を読めないため、エクスポートしていません。補正を選んで「保存」してください", [str(exc)], level="error",
                                       reason="VelocityParamError")
        except Exception as exc:  # noqa: BLE001 UI を落とさない
            res = export_job.JobResult(False, "エクスポートできませんでした。ファイルは作っていません。下の内容を添えて報告してください", [f"{type(exc).__name__}: {exc}"], level="error",
                                       reason="unexpected")
        finally:
            QApplication.restoreOverrideCursor()
        return res

    def log_result(self, save: pathlib.Path, res: "export_job.JobResult") -> None:
        """結果をイベントログ（work/iolog/）に残す。書けなければ、書き出しの結果とは別に知らせる。"""
        rec = res.record or {}
        sha = rec.get("source_sha256") or io_eventlog.sha256_file(save)

        def build() -> dict:   # record() の中で呼ばれる（組み立ての例外も「ログに書けなかった」になる）
            if res.ok:
                return {"save": io_eventlog.file_ref(save, sha)} | io_eventlog.export_summary(rec | {"out": rec.get("out") or res.out})
            return {"save": io_eventlog.file_ref(save, sha), "out": io_eventlog.file_ref(res.out, hash_it=False), "reason": res.reason}
        notice = self.iolog.record("system.export_finished" if res.ok else "system.export_failed", "bpp_export",
                                   "ok" if res.ok else "failed", build, save=save, save_sha256=sha).notice()
        if notice:
            self.result.appendPlainText(f"\n注意：{notice}")
            self.c.add_local_event("system.warning", {"message": notice})

    def show_result(self, res: "export_job.JobResult") -> None:
        self.last = res
        color = {"info": "#1f7a4d", "warn": KIND_COLOR["warn"], "error": KIND_COLOR["error"]}[res.level]
        self.result.setStyleSheet(f"QPlainTextEdit{{border:2px solid {color}}}")
        self.result.setPlainText("\n".join([res.title, ""] + res.lines))
        self.open_button.setEnabled(bool(res.ok and res.out))
        kind = "system.warning" if res.level != "info" else "system.export_finished"
        self.c.add_local_event(kind, {"message": res.title, "out": str(res.out) if res.out else None})

    def open_out(self) -> None:
        if self.last and self.last.out:
            export_job.open_folder(self.last.out)


class DataWindow(QWidget):
    """データ管理の窓（エクスポート・インポート・設定）。サイドパネルの上に重ねて開く（WI-0104）。閉じても UI は終えない（隠すだけ）。"""

    def __init__(self, title: str, body: QWidget) -> None:
        super().__init__()
        self.setWindowTitle(title)
        self.body = body
        box = QVBoxLayout(self)
        box.addWidget(body, 1)


def with_velocity_summary(tab: QWidget, open_settings) -> QWidget:
    """タブの球速の補正の変更の欄を隠し、同じ場所に今の値と「設定」のボタンを置く（変更は設定の窓だけ。WI-0104）。
    隠した欄はそのまま残す（タブはそこから今の補正値を読む）。"""
    lay = tab.layout()
    idx = lay.indexOf(tab.velocity)
    tab.velocity.hide()
    tab.velocity_summary = VelocityOffsetSummary(open_settings)
    lay.insertWidget(idx, tab.velocity_summary)
    return tab


class PanelWindow(QuitOnClose):
    """サイドパネル（WI-0104）：上にゲームの状態と起動、順位表と最近の試合の 2 列（狭いときは上下）、最下行に操作のボタン。"""

    def __init__(self, controller: "Controller") -> None:
        super().__init__()
        self.setWindowTitle("RetroUX-BPP")
        self.c = controller
        dev = dev_mode()
        box = QVBoxLayout(self)
        if dev:
            top = QHBoxLayout()
            self.year = QLabel("年度：20XX（ダミー：ゲームから読めない。RetroUX が発行予定）")   # 開発用の表示（WI-0102 の M-02）
            self.year.setStyleSheet(DUMMY_STYLE)
            top.addWidget(self.year)
            top.addStretch(1)
            box.addLayout(top)
        head = QHBoxLayout()
        self.conn = QLabel("ゲーム：未起動")
        self.conn.setStyleSheet("font-weight:bold")
        head.addWidget(self.conn)
        head.addStretch(1)
        self.start_sandbox = QPushButton("FCEUX 起動（隔離・試験）")   # 開発用（M-09・M-11）
        self.start_play = QPushButton("ゲームを起動")
        self.start_sandbox.setToolTip("save0 の複製で起動する。実プレイの .sav には触れない")
        self.start_sandbox.setVisible(dev)
        self.start_play.setToolTip("いつものセーブで遊びます")
        self.start_play.setVisible(False)   # ゲームは UI の起動で自動で始まる。終わったときだけ出す（WI-0104）
        self.start_sandbox.clicked.connect(lambda: self.c.start("sandbox"))
        self.start_play.clicked.connect(lambda: self.c.start("play"))
        head.addWidget(self.start_sandbox)
        head.addWidget(self.start_play)
        box.addLayout(head)
        self.save = QLabel("セーブ：—")
        self.save.setStyleSheet("color:#444")
        box.addWidget(self.save)

        # 順位表（左の列）。空いた高さを行に配り、12 球団をスクロールなしで出す（WI-0103 の決定）
        self.standings_box = QGroupBox("順位表")
        sv = QVBoxLayout(self.standings_box)
        # 球団の選択（選んだ球団の試合数と勝敗を出すだけ。順位表と同じ中身）は消した（2026-12-17 の依頼者の確認）
        # 最後の列は空き（球団は 1 文字なので詰め、余りは右へ寄せて後日使う。2026-12-17 の依頼者の確認）
        self.table = QTableWidget(0, 9)
        self.table.setHorizontalHeaderLabels(["順位", "球団", "試", "勝", "敗", "分", "率", "差", ""])
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        font = QFont(self.table.font())
        font.setPointSizeF(STANDINGS_PT)
        self.table.setFont(font)
        self.table.horizontalHeader().setFont(font)
        self.table.verticalHeader().setMinimumSectionSize(STANDINGS_MIN_ROW)
        self.table.verticalHeader().setSectionResizeMode(QHeaderView.Stretch)
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(QHeaderView.ResizeToContents)   # 率（.667）などを切らない
        hh.setSectionResizeMode(8, QHeaderView.Stretch)          # 余りは右端の空きの列へ
        self.table.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.table.setMinimumHeight(self.table.horizontalHeader().sizeHint().height() + STANDINGS_MIN_ROW * len(TEAMS) + 4)
        sv.addWidget(self.table, 1)
        self.source = QLabel("順位表：—")
        self.source.setStyleSheet("color:#666")
        self.source.setWordWrap(True)
        sv.addWidget(self.source)

        # 最近の試合（右の列。WI-0104 の判断：通常プレイではターボの欄の代わりにここへ置く）
        self.turbo_box = QGroupBox("ターボ進行")
        tv = QVBoxLayout(self.turbo_box)
        self.turbo = TurboPanel(ROOT / "work" / "turbo" / "play", embedded=True)
        tv.addWidget(self.turbo)
        self.games_box = QGroupBox("最近の試合")
        gv = QVBoxLayout(self.games_box)
        self.games = QListWidget()
        self.games.setStyleSheet("QListWidget::item{padding:0px;margin:0px}")
        self.games.setUniformItemSizes(True)
        gv.addWidget(self.games, 1)
        self.stale = QLabel("")
        self.stale.setStyleSheet(f"color:{STALE_COLOR}")
        self.stale.setWordWrap(True)
        gv.addWidget(self.stale)
        if dev:   # 未実装の個人成績は開発用の表示のときだけ（M-22・M-23）
            dummy = QLabel("個人成績：ダミー（WRAM バンク 1 の解読が済んだら実データにする）\n選手A  6 試合  24 打数  8 安打  .333\n選手B  6 試合  25 打数  6 安打  .240")
            dummy.setStyleSheet("background:#fff4d6;padding:6px")
            gv.addWidget(dummy)

        self.cols = QBoxLayout(QBoxLayout.LeftToRight)
        self.cols.addWidget(self.standings_box, 1)
        right = QVBoxLayout()
        right.addWidget(self.turbo_box)
        right.addWidget(self.games_box, 1)
        self.cols.addLayout(right, 1)
        box.addLayout(self.cols, 1)

        # 最下行の操作（WI-0102 の文言のまま。新しい名前は「設定」だけ）
        buttons = QHBoxLayout()
        self.settings_button = QPushButton("設定")
        self.export_button = QPushButton("エクスポート")
        self.import_button = QPushButton("インポート")
        self.log_button = QPushButton("ログ")
        self.log_button.setCheckable(True)
        self.log_button.setChecked(dev)
        self.help_button = QPushButton("ヘルプ")
        self.settings_button.clicked.connect(lambda: self.c.open_data("設定"))
        self.export_button.clicked.connect(lambda: self.c.open_data("エクスポート"))
        self.import_button.clicked.connect(lambda: self.c.open_data("インポート"))
        self.log_button.toggled.connect(lambda on: self.c.show_log(on))
        self.help_button.clicked.connect(lambda: show_help(self))
        for b in (self.settings_button, self.export_button, self.import_button, self.log_button, self.help_button):
            b.setMinimumHeight(FOOTER_BUTTON_H)
            buttons.addWidget(b, 1)
        box.addLayout(buttons)

        # データ管理の窓（エクスポート・インポート・設定）。中身は今までのタブの部品
        iolog = io_eventlog.IoLog("ui")   # WI-0070。UI の 1 プロセスで 1 つのファイル（work/iolog/）。Export と Import で共有
        open_settings = lambda: self.c.open_data("設定")  # noqa: E731
        self.export_tab = with_velocity_summary(ExportTab(self.c, iolog), open_settings)
        self.import_tab = with_velocity_summary(ImportTab(self.c.add_local_event, iolog=iolog, game=self.c), open_settings)  # WI-0069。処理は import_job → bp00_import.run()
        settings = QWidget()
        st_box = QVBoxLayout(settings)
        speed = QGroupBox("球速")
        QVBoxLayout(speed).addWidget(VelocityOffsetBox(on_saved=lambda _v: self.turbo.refresh()))
        st_box.addWidget(speed)
        st_box.addStretch(1)
        self.data_windows = {"エクスポート": DataWindow("エクスポート", self.export_tab),
                             "インポート": DataWindow("インポート", self.import_tab),
                             "設定": DataWindow("設定", settings)}

    def resizeEvent(self, event) -> None:  # noqa: N802 Qt の名前
        """幅が足りないときは、順位表と最近の試合を上下に並べる。"""
        super().resizeEvent(event)
        wide = self.width() >= TWO_COLUMN_MIN_W
        self.cols.setDirection(QBoxLayout.LeftToRight if wide else QBoxLayout.TopToBottom)


class LogWindow(QWidget):
    """イベントログ（開発者向け）。既定では閉じておき、パネルの「ログ」で開く（WI-0102 の G-01）。閉じても UI は終えない。

    WI-0104：FCEUX の真下に、タイトルバーの無い窓として置く（出し入れはパネルの「ログ」だけ）。行は折り返さず横スクロールで読む。
    幅が FCEUX と同じで狭いので、詳細の欄とファイル名は開発用の表示のときだけ出す。
    """

    def __init__(self) -> None:
        super().__init__(None, Qt.Window | Qt.FramelessWindowHint | Qt.Tool)
        self.on_hidden = None
        self.setWindowTitle("ログ（開発者向け）")
        self.setObjectName("logpane")
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setStyleSheet("#logpane{border:1px solid #a9b0ad}")
        self.st = state.UiState()
        self.scroll_pending = False
        box = QVBoxLayout(self)
        bar = QHBoxLayout()
        bar.addWidget(QLabel("ログ"))
        self.filters = {}
        for cat, label in (("SYSTEM", "システム"), ("PENNANT", "順位"), ("ROSTER", "選手")):
            cb = QCheckBox(label)
            cb.setChecked(True)
            cb.stateChanged.connect(self.apply_filter)
            self.filters[cat] = cb
            bar.addWidget(cb)
        self.noisy = QCheckBox("詳しく表示")
        self.noisy.setToolTip("画面の状態の変化・試合開始・試合ごとの順位表の更新")
        self.noisy.stateChanged.connect(self.apply_filter)
        bar.addWidget(self.noisy)
        self.auto = QCheckBox("自動スクロール")
        self.auto.setChecked(True)
        bar.addWidget(self.auto)
        bar.addStretch(1)
        self.file = QLabel("")
        self.file.setStyleSheet("color:#666")
        bar.addWidget(self.file)
        box.addLayout(bar)
        split = QSplitter(Qt.Horizontal)
        self.list = QListWidget()
        self.list.setFont(QFont("BIZ UDGothic", 9))
        self.list.currentItemChanged.connect(self.show_detail)
        self.detail = QPlainTextEdit()
        self.detail.setReadOnly(True)
        self.detail.setFont(QFont("BIZ UDGothic", 8))
        self.detail.setPlaceholderText("行を選ぶと詳細を表示します")
        split.addWidget(self.list)
        split.addWidget(self.detail)
        split.setSizes([700, 300])
        box.addWidget(split, 1)
        box.setContentsMargins(4, 2, 4, 4)
        box.setSpacing(2)
        self.list.setWordWrap(False)
        self.list.setHorizontalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.list.setHorizontalScrollMode(QListWidget.ScrollPerPixel)
        dev = dev_mode()
        self.detail.setVisible(dev)
        self.file.setVisible(dev)
        self.setMinimumSize(1, 1)   # 中身の最小の幅（上の行のチェック）より狭くても、FCEUX の幅に合わせる

    def closeEvent(self, event) -> None:  # noqa: N802 Qt の名前
        """閉じても UI は終えない（隠すだけ）。パネルの「ログ」の状態も戻す。"""
        event.accept()
        if self.on_hidden:
            self.on_hidden()

    def add(self, ev: dict) -> None:
        item = QListWidgetItem()
        item.setData(Qt.UserRole, ev)
        item.setToolTip(ev["event_type"])
        self.style_item(item)
        self.list.addItem(item)
        if self.auto.isChecked() and not self.scroll_pending:
            # 1 行ごとに末尾へ送ると、隠した行が多いとき 1 回ごとに重くなる（COM の試合は 1 試合で数百件。WI-0025）。
            # 読み込んだまとまりの後に 1 回だけ送る
            self.scroll_pending = True
            QTimer.singleShot(0, self.scroll_to_end)

    def scroll_to_end(self) -> None:
        self.scroll_pending = False
        self.list.scrollToBottom()

    def style_item(self, item: QListWidgetItem) -> None:
        ev = item.data(Qt.UserRole)
        stale = self.st.is_stale(ev)
        item.setText(state.line_text(ev, bpb_log.render(state.display_event(ev, self.st.display)), stale))   # 球団は画面の文字（WI-0111）
        kind = state.line_kind(ev)
        color = STALE_COLOR if stale else KIND_COLOR.get(kind, CATEGORY_COLOR.get(ev.get("category"), "#000000"))
        item.setForeground(QColor(color))
        font = item.font()
        font.setItalic(stale)
        item.setFont(font)
        item.setHidden(self.hidden(ev))

    def hidden(self, ev: dict) -> bool:
        cb = self.filters.get(ev.get("category"))
        return (cb is not None and not cb.isChecked()) or (state.is_noisy(ev) and not self.noisy.isChecked())

    def set_state(self, st: state.UiState) -> None:
        """巻き戻しで timeline が進んだら、いまの流れから外れた行を「巻き戻し前」に描き直す。"""
        self.st = st
        for i in range(self.list.count()):
            self.style_item(self.list.item(i))

    def apply_filter(self) -> None:
        for i in range(self.list.count()):
            it = self.list.item(i)
            it.setHidden(self.hidden(it.data(Qt.UserRole)))
        if self.auto.isChecked():
            self.list.scrollToBottom()

    def show_detail(self, cur, _prev) -> None:
        if cur:
            self.detail.setPlainText(json.dumps(cur.data(Qt.UserRole), ensure_ascii=False, indent=1))


class Controller:
    def __init__(self, selftest: float = 0, replay: pathlib.Path | None = None, shot: pathlib.Path | None = None) -> None:
        self.panel = PanelWindow(self)
        self.logw = LogWindow()
        self.st = state.UiState()
        self.logw.st = self.st
        self.proc: subprocess.Popen | None = None
        self.log_dir: pathlib.Path | None = None
        self.log_file: pathlib.Path | None = None
        self.offset = 0
        self.placed = 0
        self.tries = 0
        self.fceux_size_phys: tuple[int, int] | None = None   # FCEUX の見える枠の大きさ（物理）
        self.console_done = False
        self.selftest = selftest
        self.replay = replay
        self.shot = shot
        self.report: dict = {"events": 0, "warnings": []}
        # 同じセーブを使う FCEUX の確かめ（WI-0119）。試験では差し替える
        self.ask = lambda title, text, yes: ask_yes_no(self.panel, title, text, yes)
        self.find_fceux = win32.processes_by_image
        self.close_fceux = win32.close_process_windows
        self.screen = QGuiApplication.primaryScreen()
        self.screen.availableGeometryChanged.connect(lambda _: self.on_screen_changed())
        self.screen.logicalDotsPerInchChanged.connect(lambda _: self.on_screen_changed())
        self.read_screen()
        # 表示する前は枠（タイトルバー）の大きさが 0 なので、表示してから割り付け、枠ができたあとにもう一度割り付ける
        self.panel.show()
        self.logw.on_hidden = lambda: self.panel.log_button.setChecked(False)
        if self.panel.log_button.isChecked():
            self.logw.show()
        self.apply_layout()
        QTimer.singleShot(200, self.apply_layout)
        if replay:
            self.log_file = replay
            self.log_dir = replay.parent
            self.logw.file.setText(f"再生：{self.rel(replay)}")
            self.st.conn = "記録の再生中"
        else:
            self.load_sav_standings(ROOT / "tools" / "fceux" / "sav" / "bpbs_prg0.sav", "いつものセーブ")
        self.refresh_panel()
        self.timer = QTimer()
        self.timer.timeout.connect(self.tick)
        self.timer.start(250)
        QApplication.instance().aboutToQuit.connect(self.stop_game)
        if not (replay or selftest or shot or dev_mode()):
            QTimer.singleShot(300, lambda: self.start("play"))   # UI を開いたらゲームも始める（WI-0104）。開発用の表示では自動で始めない

    @staticmethod
    def rel(path: pathlib.Path) -> str:
        try:
            return str(path.resolve().relative_to(ROOT))
        except ValueError:
            return str(path)

    def show_log(self, on: bool) -> None:
        """パネルの「ログ」で、FCEUX の下にログを出す・隠す（WI-0102 の G-01、WI-0104）。隠したときは何も置かない。"""
        if on:
            self.logw.show()
        else:
            self.logw.hide()
        self.apply_layout()

    def open_data(self, kind: str) -> None:
        """データ管理の窓（エクスポート・インポート・設定）を、サイドパネルの上に重ねて開く（WI-0104）。"""
        w = self.panel.data_windows[kind]
        w.show()
        self.place_data(w)
        w.raise_()
        w.activateWindow()

    def place_data(self, w: QWidget) -> None:
        frame = self.panel.frameGeometry()
        fg, ig = w.frameGeometry(), w.geometry()
        w.resize(max(100, frame.width() - (fg.width() - ig.width())), max(80, frame.height() - (fg.height() - ig.height())))
        w.move(frame.x(), frame.y())

    # --- 配置 ---
    def read_screen(self) -> None:
        self.ratio = self.screen.devicePixelRatio()
        g = self.screen.availableGeometry()
        self.area = layout.Rect(g.x(), g.y(), g.width(), g.height())

    def on_screen_changed(self) -> None:
        """作業領域・拡大率が変わったら、FCEUX の大きさは保ったまま右と下を割り付け直し、FCEUX も置き直す。"""
        self.read_screen()
        self.apply_layout()
        self.placed, self.tries = 0, 0
        self.add_local_event("system.warning", {"message": "画面の大きさに合わせて並べ直しました", "w": self.area.w, "h": self.area.h, "ratio": self.ratio})

    def apply_layout(self) -> None:
        size = layout.to_logical(self.fceux_size_phys, self.ratio) if self.fceux_size_phys else None
        lay = layout.compute(self.area, size, log_visible=self.logw.isVisible())
        self.layout = lay
        r, w = lay.panel, self.panel
        frame, inner = w.frameGeometry(), w.geometry()
        w.resize(max(100, r.w - (frame.width() - inner.width())), max(80, r.h - (frame.height() - inner.height())))
        w.move(r.x, r.y)
        bottom = w.frameGeometry().bottom() + 1
        if bottom > self.area.bottom + 2:   # 中身の最小の高さが作業領域より大きい（文字の拡大など）。黙って切らずに知らせる
            self.report["warnings"].append(f"パネルの中身が作業領域より高いため、下が {bottom - self.area.bottom} はみ出しています")
        if self.logw.isVisible():
            g = lay.log
            h = max(g.h, layout.LOG_MIN_H)   # 下に場所が無いとき（FCEUX 3 倍など）は、作業領域の下端に最小の高さで重ねる（警告は compute が出す）
            self.logw.setGeometry(g.x, min(g.y, self.area.bottom - h), max(80, g.w), h)   # 枠の無い窓なので、外形と中身が同じ
        for dw in self.panel.data_windows.values():
            if dw.isVisible():
                self.place_data(dw)
        for msg in lay.warnings:
            self.report["warnings"].append(msg)

    def place_fceux(self) -> None:
        """FCEUX の見える枠の左上を作業領域の左上に合わせる（見えない枠の分だけ外形をずらす）。Lua の窓は右下で最小化する。"""
        if not self.st.pid or (self.placed >= 2 and self.console_done) or self.tries >= PLACE_TRIES:
            return
        self.tries += 1
        wins = win32.windows_of_pid(self.st.pid)
        main = next((h for h, cls, _ in wins if cls == win32.FCEUX_CLASS), None)
        for h, cls, title in wins:
            # Lua の窓は FCEUX の窓より後に出ることがあるので、FCEUX を置いた後も探し続ける（WI-0103 の実測でパネルに重なっていた）
            if cls == win32.LUA_CONSOLE_CLASS:
                corner = layout.to_physical(layout.Rect(self.area.right - 360, self.area.bottom - 240, 0, 0), self.ratio)
                win32.move_only(h, corner.x, corner.y)
                win32.minimize(h)
                self.console_done = True
        if not main or self.placed >= 2:
            return
        rect = win32.window_rect(main)
        vis = win32.visible_rect(main) or rect
        if not rect:
            return
        target = layout.to_physical(self.layout.fceux, self.ratio)
        tx, ty = target.x - (vis[0] - rect[0]), target.y - (vis[1] - rect[1])
        if (rect[0], rect[1]) == (tx, ty):
            self.placed += 1
            if vis[2:] != self.fceux_size_phys:
                self.fceux_size_phys = vis[2:]
                self.apply_layout()
                self.placed = 0
            if self.placed >= 2:
                self.report["fceux_rect_physical"] = rect
                self.report["fceux_visible_physical"] = vis
                self.add_local_event("system.fceux_placed", {"w": vis[2], "h": vis[3]})
        else:
            self.placed = 0
            win32.move_only(main, tx, ty)

    def add_local_event(self, et: str, payload: dict) -> None:
        """UI 自身の出来事を表示する（ファイルには書かない。セッションのログはセッションが書く）。"""
        ev = {"timestamp": datetime.datetime.now().astimezone().isoformat(timespec="milliseconds"), "category": "SYSTEM",
              "event_type": et, "confidence": "CONFIRMED", "timeline": None, "payload": payload, "source": "ui"}
        self.logw.add(ev)

    # --- セッション ---
    def start(self, mode: str) -> None:
        if self.replay:
            self.add_local_event("system.warning", {"message": "記録の再生中はゲームを起動できません"})
            return
        if self.proc and self.proc.poll() is None:
            self.add_local_event("system.warning", {"message": "ゲームはすでに起動しています"})
            return
        if not self.clear_other_fceux(mode):
            return
        stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
        self.log_dir = ROOT / "work" / "logs" / "ui" / stamp
        self.log_dir.mkdir(parents=True, exist_ok=True)
        cmd = [str(SYSTEM_PYTHON), "-X", "utf8", "-I", str(SCRIPTS / "bpb_session.py"), "--mode", mode, "--log-dir", str(self.log_dir)]
        turbo_dir = self.prepare_turbo(mode)
        if turbo_dir:
            cmd += ["--turbo-dir", str(turbo_dir)]
        if mode == "sandbox":
            save = ROOT / "work" / "research" / "save0-analysis" / "pristine" / "bpbs_prg0.sav"
            if save.exists():
                cmd += ["--sav", str(save)]
                self.load_sav_standings(save, "save0 の複製")
            else:   # 開発用の起動（--dev・--selftest）だけが通る。配布版には研究用のセーブが無いので、空のセーブで起動する（WI-0114）
                self.add_local_event("system.warning", {"message": "試験用のセーブが無いので、セーブなし（ゲームの初期状態）で隔離の起動をします"})
            if self.selftest:
                cmd += ["--timeout", str(self.selftest)]
        # セッションのエラーは log_dir/session_stderr.txt に残す（WI-0116。前は捨てていたので、起動前に落ちても理由が分からなかった）
        with open(self.log_dir / SESSION_STDERR, "wb") as err:
            self.proc = subprocess.Popen(cmd, cwd=str(ROOT), stdout=subprocess.DEVNULL, stderr=err)
        self.log_file, self.offset, self.placed, self.tries = None, 0, 0, 0
        self.console_done = False
        self.st = state.UiState(standings=self.st.standings, standings_source=self.st.standings_source, display=self.st.display)
        self.st.conn = "起動中"
        self.logw.set_state(self.st)
        self.logw.file.setText(self.rel(self.log_dir))
        self.refresh_panel()

    def clear_other_fceux(self, mode: str) -> bool:
        """同じセーブを使う FCEUX（このパネルが起動したものではない。前のパネルが終えられなかった・別のパネル・手で起動した）が
        動いていれば、利用者に聞いて終えてから起動する（WI-0119）。起動してよければ True。

        2026-12-22 の実機で、前の FCEUX が残ったまま新しいゲームが起動し、後から終わった前の FCEUX が、新しいゲームの進み具合を
        上書きした。前の FCEUX を終えると、その中の進み具合がセーブに書かれる（そのセーブが続きになる）。終える前に、いまの
        いつものセーブを work/saves/ に控える（play モードだけ）。強制終了はしない（セーブが書かれないため）。
        別のフォルダに写した FCEUX（隔離環境・並列の試験）は、別のセーブを使うので数えない。"""
        import time
        exe = FCEUX_EXE[mode]
        try:
            pids = self.find_fceux(exe)
        except OSError as exc:   # 一覧を取れないときは起動を止めない（セッションも同じ確かめをする）
            self.add_local_event("system.warning", {"message": f"動いている FCEUX を確かめられませんでした（{exc}）"})
            return True
        if not pids:
            return True
        if not self.ask(OTHER_FCEUX_TITLE, OTHER_FCEUX_QUESTION.format(n=len(pids)), OTHER_FCEUX_YES):
            return self.other_fceux_left(OTHER_FCEUX_KEPT, pids)
        backup = None
        if mode == "play":
            try:
                import play
                backup = play.backup()
            except OSError as exc:
                return self.other_fceux_left(f"いつものセーブを控えられないため、前の FCEUX を終えていません（{exc}）", pids)
        for pid in pids:
            self.close_fceux(pid)
        deadline = time.monotonic() + OTHER_FCEUX_WAIT
        left = pids
        while left and time.monotonic() < deadline:
            QApplication.processEvents()   # 待つ間も画面を描き直す（最大 OTHER_FCEUX_WAIT 秒）
            time.sleep(0.2)
            try:
                left = self.find_fceux(exe)
            except OSError:
                pass   # 一覧が取れないときは前の結果のまま待つ
        if left:
            return self.other_fceux_left(OTHER_FCEUX_LEFT, left)
        self.add_local_event("system.warning", {"message": "前の FCEUX を終えました（そのときセーブが書かれました）", "pids": pids,
                                                "backup": str(backup) if backup else None})
        if mode == "play":
            self.load_sav_standings(ROOT / "tools" / "fceux" / "sav" / "bpbs_prg0.sav", "いつものセーブ")
        return True

    def other_fceux_left(self, message: str, pids: list[int]) -> bool:
        self.st.conn = message
        self.add_local_event("system.warning", {"message": message, "pids": pids})
        self.refresh_panel()
        return False

    def prepare_turbo(self, mode: str) -> pathlib.Path | None:
        """ターボの指示と状態のフォルダ（work/turbo/<mode>）を用意し、パネルのターボの欄をそこへ向ける（WI-0104）。
        前の起動の指示・状態は消す（playtest_r1.py と同じ）。表示の ON／OFF（display.txt）は利用者の前の選択を残す。用意できなければターボなしで起動する。"""
        folder = ROOT / "work" / "turbo" / mode
        try:
            folder.mkdir(parents=True, exist_ok=True)
            for name in ("command.txt", "status.json"):
                (folder / name).unlink(missing_ok=True)
        except OSError as exc:
            self.add_local_event("system.warning", {"message": f"ターボの準備ができないため、ターボなしで起動します（{exc}）"})
            return None
        self.panel.turbo.set_folder(folder)
        return folder

    def stop_game(self, timeout: float = 20.0) -> None:
        """UI を終えるとき（どの窓を閉じても。QApplication.aboutToQuit）、起動中の FCEUX に WM_CLOSE を送り、終わるのを待つ。
        起動の直後で FCEUX の pid がまだ分からなければ、記録を読みながら pid と窓が出るのを待つ。セーブを書かせるため強制終了はしない
        （待ちきれなければ FCEUX は残る。そのときは FCEUX の File → Exit で終える）。"""
        import time
        if not self.proc or self.proc.poll() is not None:
            return
        deadline = time.monotonic() + timeout
        sent = False
        while self.proc.poll() is None and time.monotonic() < deadline:
            if not sent:
                self.tail()
                if self.st.pid:
                    for h, cls, _ in win32.windows_of_pid(self.st.pid):
                        if cls == win32.FCEUX_CLASS:
                            sent = win32.close(h) or sent
            time.sleep(0.2)

    # --- インポートの窓から（import_tab.GameLink。WI-0116：FCEUX はパネルの 1 つだけにする） ---
    def game_running(self) -> bool:
        return bool(self.proc and self.proc.poll() is None)

    def end_game(self) -> bool:
        """パネルのゲームを終える（セーブが書かれる）。終わった（または動いていなかった）なら True。"""
        self.stop_game()
        self.refresh_panel()   # 終わったら「ゲームを起動」を出す
        return not self.game_running()

    def play_save(self, sav: pathlib.Path) -> list[str]:
        """反映したセーブを、いつものセーブにして、パネルのゲームを起動し直す。失敗は launch_job.LaunchError・OSError。"""
        if self.replay:
            raise launch_job.LaunchError("記録の再生中はゲームを起動できません")
        if not self.end_game():
            raise launch_job.LaunchError("ゲームが終わりませんでした。FCEUX の File → Exit で終えてから、もう一度押してください"
                                         "（いつものセーブは変わっていません）")
        adopted = launch_job.adopt(sav)
        self.add_local_event("system.save_adopted", {"source": str(adopted.source), "sha256": adopted.sha256,
                                                     "backup": str(adopted.backup) if adopted.backup else None})
        self.load_sav_standings(adopted.dest, "いつものセーブ")
        self.start("play")
        return launch_job.describe_adopted(adopted)

    def check_start_failed(self) -> None:
        """ゲームが一度も応答しないままセッションが終わったら、「起動中」のままにせず、起動できなかったと出す（WI-0116）。"""
        if self.replay or not self.proc or self.proc.poll() is None or self.st.conn != "起動中":
            return
        self.tail()   # 終わる直前の記録を読む（つながっていれば状態が変わる）
        if self.st.conn != "起動中":
            return
        reason = ""
        try:
            lines = (self.log_dir / SESSION_STDERR).read_text(encoding="utf-8", errors="replace").strip().splitlines()
            reason = lines[-1] if lines else ""
        except OSError:
            pass
        self.st.conn = "起動できませんでした。「ゲームを起動」を押してください"
        self.add_local_event("system.warning", {"message": "ゲームを起動できませんでした", "exit_code": self.proc.returncode,
                                                "reason": reason, "stderr": str(self.log_dir / SESSION_STDERR)})
        self.refresh_panel()

    def tick(self) -> None:
        self.tail()
        self.check_start_failed()
        if self.proc and self.proc.poll() is not None and not self.replay and self.panel.start_play.isHidden():
            self.refresh_panel()   # ゲームが終わったら「ゲームを起動」を出す
        self.place_fceux()
        if self.selftest and self.proc and self.proc.poll() is not None:
            self.tail()
            self.finish_selftest()

    def tail(self) -> None:
        if not self.log_dir:
            return
        if not self.log_file:
            files = [p for p in self.log_dir.glob("*.jsonl") if "lua_events" not in p.name]
            if not files:
                return
            self.log_file = files[0]
        try:
            with open(self.log_file, "rb") as f:
                f.seek(self.offset)
                data = f.read()
        except OSError:
            return
        end = data.rfind(b"\n")
        if end < 0:
            return
        self.offset += end + 1
        for raw in data[:end].split(b"\n"):
            try:
                ev = json.loads(raw.decode("utf-8"))
            except (json.JSONDecodeError, UnicodeDecodeError):
                continue
            self.on_event(ev)

    def on_event(self, ev: dict) -> None:
        self.report["events"] += 1
        changed = self.st.apply(ev)
        if "timeline" in changed:
            self.logw.set_state(self.st)
        self.logw.add(ev)
        if changed:
            self.refresh_panel()

    # --- パネル ---
    def load_sav_standings(self, path: pathlib.Path, label: str) -> None:
        try:
            wram, info = hspbs.load_wram(path)
            layout = hspbs.load_layout("PRG0")
            model = hspbs.decode(wram, layout)
            self.st.display = state.display_from_save(path)
        except Exception as exc:  # noqa: BLE001 読めないセーブでも UI は動かす
            self.st.display = {}
            self.st.set_standings({}, f"セーブを読めませんでした（{exc}）")
            self.refresh_panel()
            return
        self.st.set_standings({s["team"]: s for s in model["standings"]}, f"セーブ（{label}）から")
        self.refresh_panel()

    def refresh_panel(self) -> None:
        p, st = self.panel, self.st
        rows = state.standings_rows(st.standings, st.display)
        p.table.setRowCount(len(rows))
        n_central = sum(1 for t in TEAMS if state.LEAGUE[t] == "セ" and t in st.standings)   # standings_rows と同じ数え方（セ・パの順）
        for r, row in enumerate(rows):
            color = QColor(LEAGUE_COLOR["セ" if r < n_central else "パ"])
            for c, v in enumerate(row + [""]):
                item = QTableWidgetItem(v)
                item.setBackground(color)
                p.table.setItem(r, c, item)
        tl = "—" if st.timeline is None else st.timeline
        dev = dev_mode()
        p.conn.setText(f"ゲーム：{st.conn}" + (f"　timeline {tl}" if dev else ""))
        p.start_play.setVisible(not self.replay and not (self.proc and self.proc.poll() is None))
        p.save.setText(f"セーブ：{st.save}")
        p.save.setToolTip(f"SHA-256 {st.save_sha}" if st.save_sha else "")
        p.source.setText(f"順位表：{st.standings_source}")
        cur = st.current_games()
        p.games_box.setTitle("最近の試合" + (f"（timeline {tl}、{len(cur)} 試合）" if dev else ""))
        p.games.clear()
        for g in cur[-RECENT_GAMES:][::-1]:
            mark = "" if not g.failed_checks else f"　照合の不一致：{'・'.join(g.failed_checks)}"
            carried = "" if g.timeline == st.timeline else f"　timeline {g.timeline} から引継ぎ"
            text = f"{state.game_text(g, st.display)}{'（引き分け）' if g.draw else ''}"   # 球団は順位表と同じ画面の文字（WI-0111）
            item = QListWidgetItem(f"{g.time}  {text}  [{g.confidence}]{carried}{mark}" if dev else text)
            if g.failed_checks:
                item.setForeground(QColor(KIND_COLOR["warn"]))
            p.games.addItem(item)
        stale = st.stale_games()
        notes = []
        if stale:
            notes.append(f"ステートを読み込む前の試合 {len(stale)} 件は数えていません")
        if st.batches and dev:
            notes.append(f"まとめて観測した更新 {st.batches} 件（組合せは割り当てない）")
        p.stale.setText("\n".join(notes))

    # --- 自己試験 ---
    def save_shot(self, out: pathlib.Path) -> None:
        """パネルとログを画面と同じ位置に並べた画像を作る（FCEUX の位置は点線の枠。FCEUX の画面は写さない）。"""
        pix = QPixmap(self.area.w, self.area.h)
        pix.fill(QColor("#eef0ee"))
        painter = QPainter(pix)
        f = self.layout.fceux
        painter.setPen(QPen(QColor("#555555"), 2, Qt.DashLine))
        painter.drawRect(f.x - self.area.x, f.y - self.area.y, f.w, f.h)
        painter.drawText(f.x - self.area.x + 12, f.y - self.area.y + 24, "FCEUX（外部の窓）")
        for w in (self.panel, self.logw):
            g = w.geometry()
            painter.drawPixmap(QPoint(g.x() - self.area.x, g.y() - self.area.y), w.grab())
        painter.end()
        out.parent.mkdir(parents=True, exist_ok=True)
        pix.save(str(out))
        self.report["shot"] = str(out)

    def finish_selftest(self) -> None:
        self.timer.stop()
        self.tail()
        for name, w in (("panel", self.panel), ("log", self.logw)):
            g = w.frameGeometry()
            self.report[f"{name}_frame_logical"] = [g.x(), g.y(), g.width(), g.height()]
        self.report["fceux_target_logical"] = [self.layout.fceux.x, self.layout.fceux.y, self.layout.fceux.w, self.layout.fceux.h]
        self.report["ratio"] = self.ratio
        self.report["area_logical"] = [self.area.x, self.area.y, self.area.w, self.area.h]
        self.report["table_rows"] = self.panel.table.rowCount()
        t = self.panel.table
        self.report["table"] = [[t.item(r, c).text() if t.item(r, c) else "" for c in range(t.columnCount())] for r in range(t.rowCount())]
        self.report["connection_text"] = self.panel.conn.text()
        self.report["standings_source"] = self.st.standings_source
        self.report["timeline"] = self.st.timeline
        self.report["games_current"] = [g.score for g in self.st.current_games()]
        self.report["games_stale"] = [g.score for g in self.st.stale_games()]
        self.report["log_lines"] = self.logw.list.count()
        self.report["log_lines_visible"] = sum(1 for i in range(self.logw.list.count()) if not self.logw.list.item(i).isHidden())
        if self.shot:
            self.save_shot(self.shot)
        if self.replay:
            out_dir = ROOT / "work" / "logs" / "ui" / ("replay-" + datetime.datetime.now().strftime("%Y%m%d-%H%M%S"))
        else:
            out_dir = self.log_dir or ROOT / "work" / "logs"
        out_dir.mkdir(parents=True, exist_ok=True)
        out = out_dir / "ui_selftest.json"
        out.write_text(json.dumps(self.report, ensure_ascii=False, indent=1), encoding="utf-8", newline="")
        print(json.dumps(self.report, ensure_ascii=False))
        QApplication.quit()


INSTANCE_LOCK = ROOT / "work" / "retroux-bpp.lock"
ALREADY_OPEN = ("RetroUX-BPP は、すでに起動しています。前の画面を使ってください。\n\n"
                "2 つ起動すると、2 つの FCEUX が同じセーブを使い、後から終わったほうが上書きします（WI-0119）。")


def single_instance_lock(path: pathlib.Path):
    """このフォルダの RetroUX-BPP を 1 つだけにする（WI-0119）。取れたらロック（プロセスが終わるまで持つ）、取れなければ None。
    前のパネルが異常終了して残ったロックは、QLockFile がプロセスの有無で古いと判断して取り直す。"""
    from PySide6.QtCore import QLockFile
    path.parent.mkdir(parents=True, exist_ok=True)
    lock = QLockFile(str(path))
    lock.setStaleLockTime(0)
    return lock if lock.tryLock(200) else None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--selftest", type=float, default=0, help="隔離 FCEUX をこの秒数だけ動かし（--replay ではこの秒数だけ表示し）、結果を JSON で出して終わる")
    ap.add_argument("--replay", type=pathlib.Path, help="過去のセッションのログ（JSONL）を表示する。FCEUX は起動しない")
    ap.add_argument("--shot", type=pathlib.Path, help="自己試験の終わりに、パネルとログの画像をこの PNG に書く")
    ap.add_argument("--dev", action="store_true", help="開発用の表示（試験の起動・ダミーの表示・個人成績のタブ・イベントログ）を出す。環境変数 RETROUX_BPP_DEV=1 と同じ")
    args = ap.parse_args(argv)
    if args.dev:
        import os
        os.environ["RETROUX_BPP_DEV"] = "1"
    if args.replay and not args.replay.is_file():
        print(f"ログがない: {args.replay}", file=sys.stderr)
        return 2
    app = QApplication.instance() or QApplication(sys.argv[:1])   # 起動の入口（launcher）が初回設定の画面で作っていれば、それを使う
    lock = None
    if not (args.selftest or args.replay or args.shot):
        lock = single_instance_lock(INSTANCE_LOCK)
        if lock is None:
            QMessageBox.warning(None, "RetroUX-BPP", ALREADY_OPEN)
            return 1
    c = Controller(args.selftest, args.replay, args.shot)
    if args.selftest and args.replay:
        QTimer.singleShot(int(args.selftest * 1000), c.finish_selftest)
    elif args.selftest:
        QTimer.singleShot(500, lambda: c.start("sandbox"))
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
