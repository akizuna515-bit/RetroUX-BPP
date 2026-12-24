"""Export・Import の実行結果を JSONL のイベントログに残す（WI-0070）。

- 置き場所：work/iolog/<日時>_<session_id 先頭 8 桁>_<道具>.jsonl。1 プロセス 1 ファイル（UI は起動の間 1 つ、CLI は 1 回の実行で 1 つ）。
  エミュレータのセッションのログ（work/logs/**）には書かない。書くプロセスが 2 つになると「追記だけ・1 プロセス」の前提が崩れ、
  年度の集計（bpb_season.py は work/logs/** を読む）にも混ざるため。試験では環境変数 BPB_IOLOG_DIR で置き場所を変える
- 形式は既存の bpb-event/1（scripts/bpb_log.py の EventLog をそのまま使う）。source は "tool"
- **選手の名前・能力の中身は書かない。** Import で何を変えたかの正本は .import.json。イベントはそのパスと SHA-256、件数だけを持つ。
  拒否の理由の文（選手の名前を含みうる）も書かず、件数だけを残す（理由は画面・標準エラーに出る）
- season_id は null（年度と結びつける方法が決まるまで推測で埋めない）
- 書けなくても Export・Import の結果は変えない（EventLog.emit は例外を出さない）。書けたかどうかは LogStatus で返し、
  呼び出し側が「結果」とは別に利用者へ知らせる
"""
from __future__ import annotations

import datetime
import hashlib
import os
import pathlib
import sys
import uuid
from dataclasses import dataclass
from typing import Callable, Union

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import bpb_log  # noqa: E402

DEFAULT_ROOT = ROOT / "work" / "iolog"
ENV_ROOT = "BPB_IOLOG_DIR"
SOURCE = "tool"
TOOLS = ("ui", "bp00-import", "bp00-export", "bpp-export")
RESULTS = ("ok", "refused", "failed")
Payload = Union[dict, Callable[[], dict]]
Sha = Union[str, None, Callable[[], Union[str, None]]]


def log_root() -> pathlib.Path:
    env = os.environ.get(ENV_ROOT)
    return pathlib.Path(env) if env else DEFAULT_ROOT


def sha256_file(path: pathlib.Path | None) -> str | None:
    """読めなければ None（推測で埋めない）。"""
    if path is None:
        return None
    try:
        return hashlib.sha256(pathlib.Path(path).read_bytes()).hexdigest()
    except OSError:
        return None


def show_path(path: pathlib.Path | str | None) -> str | None:
    """プロジェクトの中なら相対のパス（/ 区切り）、外なら絶対のパス。"""
    if path is None:
        return None
    p = pathlib.Path(path)
    try:
        p = p.resolve()
        return p.relative_to(ROOT).as_posix()
    except (ValueError, OSError, RuntimeError):
        return str(p)


def file_ref(path: pathlib.Path | str | None, sha256: str | None = None, *, hash_it: bool = True) -> dict | None:
    if path is None:
        return None
    return {"path": show_path(path), "sha256": sha256 if sha256 is not None else (sha256_file(pathlib.Path(path)) if hash_it else None)}


def import_summary(report: dict) -> dict:
    """bp00_import.run() の記録から、名前・能力の中身を除いた要点だけを取る。"""
    kinds: dict[str, int] = {}
    safety = report.get("safety") or {}
    for c in safety.get("slot_changes") or []:
        kinds[c.get("kind", "?")] = kinds.get(c.get("kind", "?"), 0) + 1
    return {"importer": report.get("importer"), "season_state": safety.get("season_state"),
            "changed_items": report.get("changed_items"), "changed_bytes": report.get("changed_bytes"),
            "slot_changes": kinds, "normalized_slots": (report.get("index_normalization") or {}).get("applied", 0),
            "warning_count": len(report.get("warnings") or []), "result_sha256": report.get("result_sha256")}


def export_summary(res: dict) -> dict:
    """bpp_export.export() の結果から、出力のファイル（パスと SHA-256）と件数だけを取る。"""
    out = pathlib.Path(res["out"])
    checks = res.get("checks") or {}
    return {"out": file_ref(out, hash_it=False), "files": [file_ref(out / name) for name in res.get("files", [])],
            "tables": res.get("tables"), "phase": res.get("phase"), "checked": checks.get("checked"),
            "mismatched": len(checks.get("mismatched") or []), "warning_count": len(res.get("warnings") or [])}


@dataclass(frozen=True)
class LogStatus:
    ok: bool
    path: pathlib.Path
    op_id: str

    def notice(self) -> str | None:
        """書けなかったときに利用者へ出す文。結果（取り込み・書き出し）とは別のことだと分かるようにする。"""
        if self.ok:
            return None
        return (f"イベントログに記録できませんでした（{self.path}）。取り込み・書き出しの結果には影響しません。"
                "結果はこの表示と出力のファイルのとおりで、やり直す必要はありません")


class IoLog:
    """道具の 1 プロセス分のイベントログ。ファイルは最初に書くときに作る。"""

    def __init__(self, tool: str, root: pathlib.Path | None = None) -> None:
        if tool not in TOOLS:
            raise ValueError(f"道具の名前が不明: {tool}")
        self.tool = tool
        session_id = uuid.uuid4().hex
        stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
        path = (root or log_root()) / f"{stamp}_{session_id[:8]}_{tool}.jsonl"
        self.log = bpb_log.EventLog(path, session_id=session_id)

    @property
    def path(self) -> pathlib.Path:
        return self.log.path

    def record(self, event_type: str, operation: str, result: str, payload: Payload, *,
               save: pathlib.Path | None = None, save_sha256: Sha = None, op_id: str | None = None) -> LogStatus:
        """1 件書く。例外は出さない。書けたかどうかを返す。

        payload・save_sha256 には、値を作る関数を渡せる。関数はこの中で呼ぶので、組み立ての途中の例外（想定していない形の
        記録など）も「ログに書けなかった」として扱い、呼び出し側（書き出し・取り込みは終わっている）へは出さない。
        """
        op_id = op_id or uuid.uuid4().hex
        try:
            if result not in RESULTS:
                raise ValueError(result)
            before = self.log.written
            built = payload() if callable(payload) else payload
            sha = save_sha256() if callable(save_sha256) else save_sha256
            body = {"op_id": op_id, "tool": self.tool, "operation": operation, "result": result, **built}
            inp = {"save_path": show_path(save), "save_sha256": sha} if save is not None else None
            event = self.log.emit(event_type, body, source=SOURCE, input_override=inp)
            ok = event is not None and self.log.written > before and not self.log.pending
        except Exception:  # noqa: BLE001 ログのせいで呼び出し側を止めない
            ok = False
        return LogStatus(ok, self.path, op_id)


def log_export(tool: str, operation: str, event_type: str, result: str, save: pathlib.Path, out: pathlib.Path,
               body: Payload, save_sha256: str | None = None) -> LogStatus:
    """CLI の Export（bp00_export・bpp_export）の結果を 1 件書き、書けなかったら標準エラーに知らせる。例外は出さない。"""
    def build() -> dict:
        extra = body() if callable(body) else body
        return {"save": file_ref(save, save_sha256), "out": file_ref(out, hash_it=False)} | extra
    try:
        status = IoLog(tool).record(event_type, operation, result, build, save=save,
                                    save_sha256=lambda: save_sha256 or sha256_file(save))
    except Exception:  # noqa: BLE001 IoLog の作成の失敗も、書き出しの結果には影響させない
        status = LogStatus(False, log_root(), "-")
    print_notice(status)
    return status


def print_notice(status: LogStatus) -> None:
    """CLI で、ログに書けなかったことを結果の表示の後に知らせる（終了コードは変えない）。"""
    notice = status.notice()
    if notice:
        print(f"注意: {notice}", file=sys.stderr)
