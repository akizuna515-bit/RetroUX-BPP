"""UI の Import タブ（WI-0069）。処理は bpb_ui/import_job.py → bp00_import.run()（CLI と同じ）。

1. 取り込むテキスト（BP00 互換）・土台のセーブ・出力先を選ぶ
2. 「検証」：書かずに検証し、拒否の理由（行番号つき）・選手の入れ替え・打撃指数の正規化・警告・変わる項目を見せる
3. 「書き込む」：検証が通ったときだけ押せる。入力を変えると押せなくなる（もう一度検証が要る）。押すと確認の窓を出し、
   利用者が「書き込む」を選んだときだけ、新しい出力のファイルを作る。土台のセーブは変えない
4. 書き込みの後（WI-0089）：「BP00 で書き出す」で、取り込んだセーブを BP00＋球団表示 JSON に書き出し、取り込んだテキストと
   行ごとに比べる（bpb_ui/bp00_job.py）。「このセーブで遊ぶ…」で、確認の後にパネルのゲームを終え、取り込んだセーブを
   いつものセーブにして（前のセーブは work/saves/ に控える）、パネルのゲームを起動し直す（WI-0116。FCEUX は 1 つだけ）。
   パネルの外（game が無いとき。試験・確認の道具）では、今までどおり work/playtest-import/ の写しの環境で起動する
5. いつものセーブがまだ無いとき（初めての起動）：「内容を確認」で、ゲームを終えてセーブを作るかを尋ね、作れたら確認を続ける（WI-0116）
- テキストを「選ぶ…」で選んだとき、隣に同じ名前の .team-display.json があり、球団の表示の欄が空なら、自動で入れる（Export のセット）
- 検証が通ったら、BP00 → FC で落ちる・変わる項目（このテキストでの件数）も結果の欄に出す
- 球速の形式（WI-0094）：メタデータの無い旧データの形式（指定しない／内部／現代）と、補正値が違うときの扱いを選ぶ。
  いまの補正値を表示・変更できる（bpb_ui/velocity_widget.py）。選択・補正値を変えると、前の検証は使えなくなる
"""
from __future__ import annotations

import pathlib
from typing import Callable, Protocol

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (QApplication, QComboBox, QFileDialog, QHBoxLayout, QLabel, QLineEdit, QMessageBox, QPlainTextEdit,
                               QPushButton, QVBoxLayout, QWidget)

from bpb_ui import bp00_job, export_job, import_job, launch_job
from bpb_ui.velocity_widget import VelocityOffsetBox

import bp00_velocity  # noqa: E402
import velocity_param  # noqa: E402

import io_eventlog  # noqa: E402  scripts/ は import_job が sys.path に入れる

COLORS = {"info": "#1f7a4d", "warn": "#b8860b", "error": "#c0392b"}
SAVE_TITLE = "新しいセーブに保存"   # 保存の確認の窓の題名
PLAY_TITLE = "このセーブで遊ぶ"     # 反映したセーブで起動する確認の窓の題名
MAKE_SAVE_TITLE = "いつものセーブを作る"   # 初めての起動で、ゲームを終えてセーブを作る確認の窓の題名
ACCEPT_LABELS = {SAVE_TITLE: "保存する", PLAY_TITLE: "起動する", MAKE_SAVE_TITLE: "ゲームを終える"}


class GameLink(Protocol):
    """パネルのゲーム（app.Controller）。インポートの窓から、ゲームを終える・セーブを替えて起動し直すのに使う（WI-0116）。"""

    def game_running(self) -> bool: ...

    def end_game(self) -> bool: ...   # 終わったら True（セーブが書かれる）

    def play_save(self, sav: pathlib.Path) -> list[str]: ...   # 失敗は launch_job.LaunchError・OSError


def ask_user(parent: QWidget, title: str, text: str) -> bool:
    box = QMessageBox(QMessageBox.Warning, title, text, parent=parent)
    ok = box.addButton(ACCEPT_LABELS.get(title, "OK"), QMessageBox.AcceptRole)
    box.addButton("キャンセル", QMessageBox.RejectRole)
    box.setDefaultButton(QMessageBox.NoButton)
    box.exec()
    return box.clickedButton() is ok


class ImportTab(QWidget):
    def __init__(self, notify: Callable[[str, dict], None], confirm: Callable[[QWidget, str, str], bool] = ask_user,
                 iolog: io_eventlog.IoLog | None = None, game: GameLink | None = None) -> None:
        super().__init__()
        self.notify = notify
        self.confirm = confirm
        self.game = game
        self.start_game = launch_job.start   # 試験では差し替える（FCEUX を起動しない）
        self.iolog = iolog or io_eventlog.IoLog("ui")   # WI-0070。work/iolog/ に書く（セッションのログには書かない）
        self.checked: import_job.Preview | None = None
        self.last: import_job.Outcome | None = None
        self.saved_usable = False   # self.last を「このセーブで遊ぶ」「照合」に使ってよいか（WI-0123）
        self.written_text: tuple[pathlib.Path, str | None] | None = None   # 書き込んだときのテキストと、検証した時の SHA-256
        box = QVBoxLayout(self)
        self.text = self._row(box, "インポートするデータ", "", "エクスポートで作った選手データ（BP00 テキスト）", self.pick_text)
        self.base = self._row(box, "反映するセーブ", str(export_job.DEFAULT_SAVE), "このセーブは変更しません。反映した結果は新しいセーブに保存します",
                              self.pick_base)
        self.out = self._row(box, "保存先", "", "", self.pick_out)
        self.display = self._row(box, "球団設定（任意）", "", "エクスポートで作った球団設定ファイル（表示の文字・ユニフォームの色・球場など）", self.pick_display)
        self.display.setPlaceholderText("空欄なら球団名・色・球場はそのまま")
        self.out.setPlaceholderText("空欄なら新しいセーブを自動で作ります")
        row = QHBoxLayout()   # WI-0094：球速の書き方
        row.addWidget(QLabel("球速の書き方（古いデータのみ）"))
        self.speed_format = QComboBox()
        self.speed_format.addItem("自動", None)
        self.speed_format.addItem("ゲーム内の球速（古い BP00 はこちら）", "internal")
        self.speed_format.addItem("球速の補正", "modern")
        self.speed_format.setToolTip("RetroUX-BPP でエクスポートしたデータは自動で判定します")
        row.addWidget(self.speed_format)
        row.addWidget(QLabel("補正が違うとき"))
        self.offset_policy = QComboBox()
        self.offset_policy.addItem("書き出したときの能力値のまま", "keep-internal")
        self.offset_policy.addItem("現代の球速の数字に合わせる", "keep-modern")
        self.offset_policy.setToolTip("エクスポートしたときと、今の球速の補正が違うときに使います")
        row.addWidget(self.offset_policy)
        row.addStretch(1)
        box.addLayout(row)
        self.velocity = VelocityOffsetBox(on_saved=lambda _v: self.invalidate())
        box.addWidget(self.velocity)
        row = QHBoxLayout()
        self.check_button = QPushButton("内容を確認")
        self.check_button.clicked.connect(self.run_check)
        self.write_button = QPushButton("新しいセーブに保存…")
        self.write_button.setEnabled(False)
        self.write_button.clicked.connect(self.run_write)
        self.open_button = QPushButton("保存先を開く")
        self.open_button.setEnabled(False)
        self.open_button.clicked.connect(self.open_out)
        for b in (self.check_button, self.write_button, self.open_button):
            row.addWidget(b)
        row.addStretch(1)
        box.addLayout(row)
        row = QHBoxLayout()   # 書き込みの後に使う（WI-0089）
        self.bp00_button = QPushButton("反映後のデータをエクスポートして照合")
        self.bp00_button.setToolTip("反映後のセーブをエクスポートし、インポートしたデータと同じか確かめます")
        self.bp00_button.setEnabled(False)
        self.bp00_button.clicked.connect(self.run_bp00)
        self.play_button = QPushButton("このセーブで遊ぶ…")
        self.play_button.setToolTip("反映したセーブをいつものセーブにして、ゲームを起動し直します。前のセーブは work\\saves に控えます"
                                    if game else "反映したセーブの写しでゲームを起動します。いつものセーブは変わりません")
        self.play_button.setEnabled(False)
        self.play_button.clicked.connect(self.run_play)
        for b in (self.bp00_button, self.play_button):
            row.addWidget(b)
        row.addStretch(1)
        box.addLayout(row)
        self.result = QPlainTextEdit()
        self.result.setReadOnly(True)
        self.result.setPlaceholderText("「内容を確認」を押すと、反映される内容がここに表示されます")
        box.addWidget(self.result, 1)
        for edit in (self.text, self.base, self.out, self.display):
            edit.textChanged.connect(self.invalidate)
        for combo in (self.speed_format, self.offset_policy):
            combo.currentIndexChanged.connect(lambda _i: self.invalidate())

    def _row(self, box: QVBoxLayout, label: str, value: str, tip: str, pick: Callable[[], None]) -> QLineEdit:
        row = QHBoxLayout()
        row.addWidget(QLabel(label))
        edit = QLineEdit(value)
        if tip:
            edit.setToolTip(tip)
        row.addWidget(edit, 1)
        button = QPushButton("参照…")
        button.clicked.connect(pick)
        row.addWidget(button)
        box.addLayout(row)
        return edit

    def pick_text(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "インポートするデータを選択", str(import_job.ROOT / "work"), "BP00 テキスト (*.txt);;すべて (*)")
        if path:
            self.text.setText(path)
            self.fill_display(pathlib.Path(path))
            self.result.appendPlainText(self.describe_speed_meta(pathlib.Path(path)))

    @staticmethod
    def describe_speed_meta(text: pathlib.Path) -> str:
        """テキストの球速のメタデータ（あれば）を 1 行で。"""
        try:
            meta = bp00_velocity.read_meta(text.read_bytes())
        except OSError as exc:
            return f"（球速の書き方の行を読めません：{exc}）"
        except bp00_velocity.VelocityError as exc:
            return f"（球速の書き方の行を読めません：{exc.problems[0]}）"
        if meta is None:
            return "（球速の書き方が分からない古いデータです。「球速の書き方」で「ゲーム内の球速」を選んでください）"
        return f"（球速：{bp00_job.SPEED_TEXT[meta.format]}・補正 {meta.offset} km/h）"

    def speed_choice(self) -> import_job.SpeedChoice:
        return import_job.SpeedChoice(self.speed_format.currentData(), self.offset_policy.currentData(), self.velocity.current())

    def fill_display(self, text: pathlib.Path) -> None:
        """球団の表示の欄が空で、テキストの隣にセットの JSON があれば入れる（入れたことを結果の欄に出す）。"""
        if self.display.text().strip():
            return
        sib = bp00_job.sibling_display(text)
        if sib is not None:
            self.display.setText(str(sib))
            self.result.appendPlainText("（同じフォルダの球団設定を自動で選びました（使わないときは欄を空に））")

    def pick_base(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "反映するセーブを選択", str(pathlib.Path(self.base.text()).parent), "セーブ (*.sav);;すべて (*)")
        if path:
            self.base.setText(path)

    def pick_display(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "球団設定を選択", str(import_job.ROOT / "work"), "JSON (*.json);;すべて (*)")
        if path:
            self.display.setText(path)

    def pick_out(self) -> None:
        path, _ = QFileDialog.getSaveFileName(self, "保存するセーブ（新しいファイル）", str(import_job.IMPORT_ROOT), "セーブ (*.sav)",
                                              options=QFileDialog.DontConfirmOverwrite)
        if path:
            self.out.setText(path)

    def invalidate(self) -> None:
        """入力が変わったら、前の検証は使えない（書き込むには、もう一度検証が要る）。"""
        if self.checked is not None:
            self.checked = None
            self.write_button.setEnabled(False)
            self.result.setStyleSheet("QPlainTextEdit{border:2px solid #888888}")
            self.result.appendPlainText("\n（入力が変わりました。もう一度「内容を確認」を押してください）")
        self.forget_saved("入力が変わりました")

    def forget_saved(self, why: str) -> None:
        """前に保存したセーブを、「このセーブで遊ぶ」「照合」に使わせない（WI-0123）。画面で確かめているデータと、
        実際に使うセーブを一致させる。次に保存が正常に終わったときに、また使えるようにする。"""
        self.saved_usable = False
        if self.play_button.isEnabled() or self.bp00_button.isEnabled():
            self.play_button.setEnabled(False)
            self.bp00_button.setEnabled(False)
            self.result.appendPlainText(f"\n（{why}。前に保存したセーブは「このセーブで遊ぶ」に使えません。新しく保存すると使えます）")

    def paths(self) -> tuple[pathlib.Path | None, pathlib.Path | None, pathlib.Path | None]:
        text, base = export_job.clean_path(self.text.text()), export_job.clean_path(self.base.text())
        out = export_job.clean_path(self.out.text())
        return text, base, out

    def show_message(self, title: str, lines: list[str], level: str) -> None:
        self.result.setStyleSheet(f"QPlainTextEdit{{border:2px solid {COLORS[level]}}}")
        self.result.setPlainText("\n".join([title, ""] + lines))

    def run_check(self) -> None:
        text, base, _ = self.paths()
        self.checked = None
        self.write_button.setEnabled(False)
        self.forget_saved("内容をもう一度確認します")
        if text is None or base is None:
            self.show_message("インポートするデータと反映するセーブを選んでください", [], "error")
            return
        try:
            speed = self.speed_choice()
        except velocity_param.VelocityParamError as exc:
            self.show_message("球速の補正の設定を読めないため、内容を確認できません。補正を選んで「保存」してください", [str(exc)], "error")
            return
        if not base.is_file():
            self.make_default_save(base)   # 作らなかった・作れなかったときは、下の確認がセーブの無いことと作り方を出す
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            res = import_job.preview(text, base, export_job.clean_path(self.display.text()), speed)
        finally:
            QApplication.restoreOverrideCursor()
        self.show_message(res.title, res.lines, res.level)
        if res.ok:
            self.checked = res
            self.write_button.setEnabled(True)
            try:
                self.result.appendPlainText("\n" + "\n".join(bp00_job.conversion_notes(text.read_bytes())))
            except OSError:
                pass   # 表示だけの補足。読めなくても検証の結果は変わらない
        self.notify("system.import_checked" if res.ok else "system.warning", {"message": res.title, "text": str(text), "base": str(base)})
        refs: dict = {}

        def build() -> dict:   # record() の中で呼ばれる（組み立ての例外も「ログに書けなかった」になる）
            refs.update(text=io_eventlog.file_ref(text, res.text_sha256), base=io_eventlog.file_ref(base, res.base_sha256))
            extra = io_eventlog.import_summary(res.report or {}) if res.ok else {"reason": res.reason, "problem_count": res.problem_count}
            return dict(refs) | extra
        self._logged(self.iolog.record("system.import_checked", "import_check", res.result, build, save=base,
                                       save_sha256=lambda: (refs.get("base") or {}).get("sha256")))

    def make_default_save(self, base: pathlib.Path) -> bool:
        """いつものセーブがまだ無く、パネルのゲームが動いていれば、ゲームを終えてセーブを書かせる（確認の後。WI-0116）。
        FCEUX はゲームを終えたときに初めて .sav を書くため。セーブができたら True。"""
        if self.game is None or base.resolve() != export_job.DEFAULT_SAVE.resolve() or not self.game.game_running():
            return False
        question = ("いつものセーブがまだありません。セーブは、ゲームを終えたときに作られます。\n\n"
                    "FCEUX の窓で START を押し、ゲームのメニューまで進めましたか？\n"
                    "進めてあれば、ゲームをいったん終えてセーブを作り、そのまま内容を確認します"
                    "（ゲームは、反映したセーブで遊ぶときに起動し直します）。\n\nゲームを終えますか？")
        if not self.confirm(self, MAKE_SAVE_TITLE, question):
            return False
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            ended = self.game.end_game()
        finally:
            QApplication.restoreOverrideCursor()
        self.notify("system.default_save_made" if ended and base.is_file() else "system.warning",
                    {"message": "いつものセーブを作るためにゲームを終えた" if ended else "ゲームが終わらなかった", "save": str(base)})
        return ended and base.is_file()

    def _logged(self, status: io_eventlog.LogStatus) -> None:
        """イベントログに書けなかったら、結果の欄とログの窓に知らせる（取り込みの結果とは別のこととして）。"""
        notice = status.notice()
        if notice:
            self.result.appendPlainText(f"\n注意：{notice}")
            self.notify("system.warning", {"message": notice})

    def run_write(self) -> None:
        text, base, out = self.paths()
        checked = self.checked
        if checked is None or text is None or base is None:
            self.show_message("先に「内容を確認」を押してください", [], "error")
            return
        out = out or import_job.default_out(base)
        question = "\n".join(["反映したデータを新しいセーブに保存します。元のセーブは変わりません。", ""] + checked.summary +
                             ["", f"保存先：{out}", "保存しますか？"])
        if not self.confirm(self, SAVE_TITLE, question):
            self.result.appendPlainText("\n（保存をキャンセルしました）")
            return
        if self.checked is not checked:
            self.show_message("入力が変わったため保存していません。もう一度「内容を確認」を押してください", [], "error")
            return
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            res = import_job.execute(text, base, out, checked, export_job.clean_path(self.display.text()))
        finally:
            QApplication.restoreOverrideCursor()
        self.last = res
        self.checked = None
        self.write_button.setEnabled(False)
        self.show_message(res.title, res.lines, res.level)
        self.open_button.setEnabled(res.ok)
        self.bp00_button.setEnabled(res.ok)
        self.play_button.setEnabled(res.ok)
        self.saved_usable = res.ok
        self.written_text = (text, checked.text_sha256) if res.ok else None
        self.notify("system.import_finished" if res.ok else "system.warning",
                    {"message": res.title, "out": str(out), "import_id": (res.record or {}).get("import_id")})
        self._logged(self.iolog.record(
            "system.import_finished" if res.ok else ("system.import_refused" if res.result == "refused" else "system.import_failed"),
            "import_write", res.result, lambda: self._write_body(text, base, out, checked, res),
            save=base, save_sha256=checked.base_sha256))

    @staticmethod
    def _write_body(text: pathlib.Path, base: pathlib.Path, out: pathlib.Path, checked: import_job.Preview,
                    res: import_job.Outcome) -> dict:
        """書き込みのイベントの中身（パス・ハッシュ・件数だけ）。ハッシュは検証した作業用の写しのもの。"""
        body = {"text": io_eventlog.file_ref(text, checked.text_sha256, hash_it=False),
                "base": io_eventlog.file_ref(base, checked.base_sha256, hash_it=False)}
        if res.ok:
            rec = res.record or {}
            _, _, record = import_job.import_output.output_files(out)
            return body | {"out": io_eventlog.file_ref(out), "record": io_eventlog.file_ref(record),
                           "import_id": rec.get("import_id")} | io_eventlog.import_summary(rec)
        return body | {"out": io_eventlog.file_ref(out, hash_it=False), "reason": res.reason, "problem_count": res.problem_count,
                       "leftovers": bool(import_job.import_output.leftovers(out))}

    def open_out(self) -> None:
        if self.last and self.last.ok and self.last.out:
            export_job.open_folder(self.last.out.parent)

    def run_bp00(self) -> None:
        """取り込んだセーブ（Import の出力）を BP00＋球団表示 JSON に書き出し、取り込んだテキストと比べる。"""
        if not (self.saved_usable and self.last and self.last.ok and self.last.out and self.written_text):
            self.show_message("先に「新しいセーブに保存」を押してください", [], "error")
            return
        text, sha = self.written_text
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            res = bp00_job.export_after_import(self.last.out, text, sha, (self.last.record or {}).get("speed"))
        finally:
            QApplication.restoreOverrideCursor()
        self.show_message(res.title, res.lines, res.level)
        self.notify("system.export_finished" if res.ok else "system.warning", {"message": res.title, "out": str(res.out) if res.out else None})
        self._logged(self.iolog.record("system.export_finished" if res.ok else "system.export_failed", "bp00_export", "ok" if res.ok else "failed",
                                       lambda: {"save": io_eventlog.file_ref(self.last.out)} | (io_eventlog.export_summary(res.record) if res.ok
                                                                                               else {"reason": res.reason}),
                                       save=self.last.out))

    def run_play(self) -> None:
        """取り込んだセーブで遊ぶ（確認の後）。パネルの中では、いつものセーブにしてパネルのゲームを起動し直す（WI-0116）。"""
        if not (self.saved_usable and self.last and self.last.ok and self.last.out):
            self.show_message("先に「新しいセーブに保存」を押してください", [], "error")
            return
        sav = self.last.out
        if self.game is not None:
            self.play_in_panel(sav)
            return
        question = "\n".join(["反映したセーブの写しでゲームを起動します。いつものセーブは変わりません。", "",
                              *self.saved_lines(sav), "", "起動しますか？"])
        if not self.confirm(self, PLAY_TITLE, question):
            self.result.appendPlainText("\n（キャンセルしました）")
            return
        try:
            env = launch_job.prepare(sav)
            self.start_game(env)
        except (launch_job.LaunchError, OSError) as exc:
            self.show_message(f"起動できませんでした：{exc}（いつものセーブは変わっていません）", [], "error")
            self.notify("system.warning", {"message": f"写しで起動できなかった：{exc}"})
            return
        self.show_message("ゲームを起動しました", launch_job.describe(env), "info")
        self.notify("system.play_copy_started", {"message": "取り込んだセーブの写しで FCEUX を起動した", "env": str(env.env)})

    def saved_lines(self, sav: pathlib.Path) -> list[str]:
        """「このセーブで遊ぶ」の確認に出す、使うセーブと、それに反映したデータ（WI-0123）。"""
        lines = [f"使うセーブ：{sav.name}", f"（場所：{sav.parent}）"]
        if self.written_text is not None:
            lines.append(f"反映したデータ：{self.written_text[0].name}")
        return lines

    def play_in_panel(self, sav: pathlib.Path) -> None:
        running = self.game.game_running()
        question = "\n".join(["反映したセーブを、いつものセーブにして遊びます。", "", *self.saved_lines(sav), "",
                              *(["動いているゲームを終えます（ここまでの進み具合はセーブされます）。"] if running else []),
                              f"いまのいつものセーブは、控え（work\\saves\\<日時>）に取ってから置き換えます：{export_job.DEFAULT_SAVE}",
                              "", "起動しますか？"])
        if not self.confirm(self, PLAY_TITLE, question):
            self.result.appendPlainText("\n（キャンセルしました）")
            return
        QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            lines = self.game.play_save(sav)
        except (launch_job.LaunchError, OSError) as exc:
            self.show_message(f"起動できませんでした：{exc}", [], "error")
            self.notify("system.warning", {"message": f"反映したセーブで起動できなかった：{exc}"})
            return
        finally:
            QApplication.restoreOverrideCursor()
        self.show_message("ゲームを起動しました", lines, "info")
        self.notify("system.play_adopted", {"message": "反映したセーブをいつものセーブにして、ゲームを起動し直した", "save": str(sav)})
