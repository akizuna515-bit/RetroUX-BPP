"""RetroUX-BPB のイベントログ（JSONL）を書く・読む・表示用の文に直す（WI-0016）。

方針（docs/design/event-log.md）:
- 1 行 1 イベントの JSONL（UTF-8、LF）。形式は scripts/schemas/bpb_event.schema.json（bpb-event/1）。
- 機械が読むイベントと、人が読む文を分ける。イベントには文を入れず、render() が event_type と payload から作る。
- **書き込みに失敗してもゲームや呼び出し側を止めない。** emit() は例外を外へ出さず、書けなかった件数を数える。
  書けなかったイベントはメモリに上限付きで溜め、次に書けたときに先に書く（上限を超えたら古い順に捨てて数える）。
- 同じ dedupe_key のイベントは、セッション内で 1 回だけ書く（再起動しても既存のファイルから鍵を読み直す）。
- 分からない項目は null のまま。推測で埋めない。
"""

from __future__ import annotations

import collections
import datetime
import json
import pathlib
import uuid
from typing import Any

SCHEMA_VERSION = "bpb-event/1"
CATEGORIES = {"system": "SYSTEM", "pennant": "PENNANT", "roster": "ROSTER"}
REQUIRED = ("schema_version", "event_id", "seq", "timestamp", "session_id", "event_type", "category", "source", "confidence")
PENDING_LIMIT = 1000
SOURCES = ("host", "lua", "analyzer", "tool")  # tool：Export・Import の道具（work/iolog/。WI-0070）

# 表示用の文（日本語）。ここに無い event_type は event_type そのものを出す。
TEMPLATES = {
    "system.session_started": "セッション開始（ROM {rom}、セーブ {save}）",
    "system.session_ended": "セッション終了（{reason}。イベント {written} 件、書けなかった {failed} 件）",
    "system.emulator_launched": "FCEUX を起動（pid {pid}）",
    "system.emulator_connected": "FCEUX と接続（監視スクリプト {monitor}）",
    "system.emulator_disconnected": "FCEUX と切断（{reason}）",
    "system.heartbeat_lost": "FCEUX からの応答が {seconds} 秒ありません",
    "system.monitor_stopped": "監視スクリプトが終了（{reason}。書込み失敗 {write_failures} 回）",
    "system.fceux_placed": "FCEUX の窓を左上に置いた（{w}×{h}、物理ピクセル。UI の表示だけで、ログには書かない）",
    "system.savestate_saved": "ステートを保存（{how}）",
    "system.savestate_loaded": "ステートを読込み（{how}）",
    "system.rollback_detected": "フレームの不連続を検出（{direction}：{from_frame} → {to_frame}、タイムライン {timeline}）",
    "system.savestate_load_attempted": "ステートの読込みの操作を検出（FCEUX の取り消し用の控え {undo_backup}）",
    "system.previous_session_incomplete": "前回のセッションに終了の記録がない（{file}、最後は {last_event}）",
    "system.battery_save_written": "バッテリーセーブのファイルが書かれた（{size} バイト、中身の変化 {content_changed}）",
    "system.snapshot_created": "スナップショットを作成（{name}）",
    "system.warning": "警告：{message}",
    "system.error": "エラー：{message}",
    "pennant.standings_observed": "順位表の変化を観測（試合数の合計 {total_games}）",
    "pennant.game_finished": "試合終了：{score}（勝 {winner}・負 {loser}・引分け {draw}。照合の不一致 {failed_checks}）",
    "pennant.games_batch_observed": "複数の試合をまとめて観測（{games_in_batch} 試合。組合せは割り当てない）",
    "pennant.game_started": "試合開始：{away}（先攻）対 {home}（後攻）",
    "pennant.phase_observed": "画面の状態の候補が {meaning} に変わった（$00FB={phase}）",
    "system.battery_save_changed": "バッテリーセーブの中身が変わった（{diff}）",
    "system.test_capture": "試験：結果の画面を保存（{n} 枚目）",
    "system.test_input": "試験：自動の進行で {button} を押した（{screen}）",
    "pennant.screen_observed": "画面の判定が {meaning} に変わった",
    # 撮影用の自動操作（scripts/shoot.py。docs/design/event-log.md §7）
    "system.shoot_run_started": "撮影の実行を開始（{scenario}、{params}）",
    "system.shoot_run_started_lua": "駆動役が手順を読んだ（{steps} 段）",
    "system.shoot_operation": "操作 {op_id}（{actor}・{kind}・{goal}）：{input} → {result}",
    "system.shoot_point_reached": "撮影の地点 {point} に到達して停止（{time}）",
    "system.shoot_point_resumed": "撮影の地点 {point} から再開（{how}）",
    "system.shoot_observed": "観測：{what}",
    "system.shoot_game_event": "試合：{what}（{n} 回目）",
    "system.shoot_halted": "入力を止めた（{result}：{detail}）",
    "system.shoot_run_ended": "駆動役が終了（{reason}）",
    "system.shoot_run_finished": "撮影の実行が終了（完了 {completed}、停止 {halted}、{seconds} 秒）",
}


def now_iso() -> str:
    return datetime.datetime.now().astimezone().isoformat(timespec="milliseconds")


def render(event: dict) -> str:
    """人が読む 1 行の文。足りない値は「?」にする（推測で埋めない）。"""
    template = TEMPLATES.get(event.get("event_type", ""))
    if not template:
        return event.get("event_type", "?")

    class Missing(dict):
        def __missing__(self, key: str) -> str:
            return "?"
    return template.format_map(Missing(event.get("payload") or {}))


class EventLog:
    """1 セッション分の JSONL を書く。スレッドは使わない（呼び出し側の 1 本の流れから使う）。"""

    def __init__(self, path: pathlib.Path, session_id: str | None = None, input_info: dict | None = None,
                 save_id: str | None = None) -> None:
        self.path = pathlib.Path(path)
        self.session_id = session_id or uuid.uuid4().hex
        self.input = dict(input_info or {})
        self.save_id = save_id
        self.seq = 0
        self.timeline = 0
        self.written = 0
        self.failed = 0
        self.dropped = 0
        self.duplicates = 0
        self.pending: collections.deque[str] = collections.deque()
        self.keys: set[str] = set()
        self._load_existing_keys()

    def _load_existing_keys(self) -> None:
        try:
            with open(self.path, encoding="utf-8") as f:
                for line in f:
                    try:
                        ev = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if ev.get("session_id") == self.session_id:
                        self.seq = max(self.seq, int(ev.get("seq", 0)))
                        self.timeline = max(self.timeline, int(ev.get("timeline", 0)))
                        if ev.get("dedupe_key"):
                            self.keys.add(ev["dedupe_key"])
        except OSError:
            pass

    def emit(self, event_type: str, payload: dict | None = None, *, source: str = "host", confidence: str = "CONFIRMED",
             frame: int | None = None, dedupe_key: str | None = None, season_id: str | None = None,
             game_id: str | None = None, input_override: dict | None = None) -> dict | None:
        """イベントを 1 件書く。重複なら None。書けなくても例外は出さない（戻り値の event は作る）。"""
        try:
            if dedupe_key and dedupe_key in self.keys:
                self.duplicates += 1
                return None
            self.seq += 1
            event: dict[str, Any] = {
                "schema_version": SCHEMA_VERSION,
                "event_id": f"{self.session_id}-{self.seq:06d}",
                "seq": self.seq,
                "timestamp": now_iso(),
                "session_id": self.session_id,
                "event_type": event_type,
                "category": CATEGORIES[event_type.split(".", 1)[0]],
                "source": source,
                "confidence": confidence,
                "save_id": self.save_id,
                "season_id": season_id,
                "game_id": game_id,
                "timeline": self.timeline,
                "frame": frame,
                "dedupe_key": dedupe_key,
                "input": dict(self.input, **(input_override or {})),
                "payload": payload or {},
            }
            if dedupe_key:
                self.keys.add(dedupe_key)
            self._write(json.dumps(event, ensure_ascii=False, separators=(",", ":")))
            return event
        except Exception:  # noqa: BLE001 ログのせいで呼び出し側を止めない
            self.failed += 1
            return None

    def new_timeline(self) -> int:
        self.timeline += 1
        return self.timeline

    def _write(self, line: str) -> None:
        self.pending.append(line)
        while len(self.pending) > PENDING_LIMIT:
            self.pending.popleft()
            self.dropped += 1
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with open(self.path, "a", encoding="utf-8", newline="\n") as f:
                while self.pending:
                    f.write(self.pending[0] + "\n")
                    self.pending.popleft()
                    self.written += 1
                f.flush()
        except OSError:
            self.failed += 1

    def stats(self) -> dict:
        return {"written": self.written, "failed": self.failed, "pending": len(self.pending),
                "dropped": self.dropped, "duplicates": self.duplicates}


def validate(event: dict) -> list[str]:
    """スキーマの要点だけを確かめる（jsonschema が無くても動くように）。問題の一覧を返す。"""
    problems = [f"{k} が無い" for k in REQUIRED if k not in event]
    if event.get("schema_version") != SCHEMA_VERSION:
        problems.append("schema_version が違う")
    et = str(event.get("event_type", ""))
    if et.split(".", 1)[0] not in CATEGORIES:
        problems.append(f"event_type の分類が不明: {et}")
    elif event.get("category") != CATEGORIES[et.split(".", 1)[0]]:
        problems.append("category と event_type が合わない")
    if event.get("source") not in SOURCES:
        problems.append("source が不正")
    if event.get("confidence") not in ("CONFIRMED", "PROBABLE", "HYPOTHESIS"):
        problems.append("confidence が不正")
    if not str(event.get("event_id", "")).startswith(str(event.get("session_id", ""))):
        problems.append("event_id が session_id で始まらない")
    allowed = {"schema_version", "event_id", "seq", "timestamp", "session_id", "event_type", "category", "source",
               "confidence", "save_id", "season_id", "game_id", "timeline", "frame", "dedupe_key", "input", "payload"}
    extra = set(event) - allowed
    if extra:
        problems.append(f"定義に無い項目: {sorted(extra)}")
    if "message" in event:
        problems.append("人向けの文はイベントに入れない")
    return problems


def read(path: pathlib.Path) -> list[dict]:
    """壊れた行は飛ばして読む（飛ばした数は戻り値に含めない。呼び出し側で行数と比べる）。"""
    out = []
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                try:
                    out.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
    except OSError:
        pass
    return out
