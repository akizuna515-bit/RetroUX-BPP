"""RetroUX-BPB のセッション管理：FCEUX を起動して監視し、イベントログ（JSONL）とスナップショットを残す（WI-0016 試作）。

    python -X utf8 -I scripts/bpb_session.py --mode sandbox [--state <ステート>] [--sav <.sav>] [--autotest]
    python -X utf8 -I scripts/bpb_session.py --mode play          # 実プレイ用の tools/fceux で起動
    （--turbo-dir <フォルダ> を付けると、監視とターボを一緒に動かす scripts/lua/bpb_play.lua で起動する）

- sandbox: tools/fceux の実行ファイルだけを work/tmp/fceux-session/ に複製して起動する（試験・解析用）。
- play   : tools/fceux をそのまま使う（利用者のプレイ。セーブは FCEUX が書く。このスクリプトは読むだけ）。
- ログ: <log-dir>/<日時>_<session_id 先頭 8 桁>.jsonl（既定 work/logs/）。スナップショット: <log-dir>/snapshots/。
- ゲームのセーブ（.sav・ステート）には書き込まない。止めるのは自分が起動した FCEUX だけ。
- 同じフォルダの FCEUX（同じセーブを使う）がすでに動いていれば、起動しない（終了コード 3。WI-0119）。
  ほぼ同時に起動したセッションの取り合いは、フォルダごとの鍵（work/locks/）で防ぐ。
  2 つが同じセーブを使うと、後から終わったほうが、もう一方の進み具合を上書きする。別のフォルダに写した FCEUX は数えない
- イベントの一覧と意味: docs/design/event-log.md
"""

from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import os
import pathlib
import shutil
import subprocess
import sys
import time
import zlib

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
import bpb_log  # noqa: E402
import fcs  # noqa: E402
from bpb_ui import win32  # noqa: E402

FCEUX_DIR = ROOT / "tools" / "fceux"
FCEUX_FILES = ("fceux64.exe", "lua5.1.dll", "lua51.dll", "7z_64.dll", "auxlib.lua")
SESSION_SANDBOX = ROOT / "work" / "tmp" / "fceux-session"
ROM = ROOT / "work" / "rom" / "pristine" / "bpbs_prg0.nes"
MONITOR = HERE / "lua" / "bpb_monitor.lua"
PLAY_LUA = HERE / "lua" / "bpb_play.lua"   # 監視とターボを一緒に動かす入口（--turbo-dir のとき。WI-0104）
HEARTBEAT_TIMEOUT = 5.0
EXIT_ALREADY_RUNNING = 3
FOREIGN_WAIT = 3.0   # セーブが変わってから、自分の FCEUX が動き続けていれば別のプロセスの書き込みとみなすまでの秒数
POLL = 0.25
LOCK_DIR = ROOT / "work" / "locks"   # FCEUX のフォルダごとのセッションの鍵（ほぼ同時に起動したときの取り合いを防ぐ。WI-0119）


def lock_path(fceux_dir: pathlib.Path) -> pathlib.Path:
    """FCEUX のフォルダ（＝使うセーブ）ごとの鍵のファイル。同じフォルダなら書き方が違っても同じ名前になる。"""
    key = os.path.normcase(os.path.realpath(str(fceux_dir)))
    return LOCK_DIR / f"fceux-{hashlib.sha256(key.encode('utf-8')).hexdigest()[:16]}.lock"


def acquire_lock(path: pathlib.Path):
    """鍵を取る。取れたら開いたファイル（セッションの終わりまで持つ。プロセスが終われば OS が外す）、他が持っていれば None。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    f = open(path, "a+b")   # noqa: SIM115 セッションの間ずっと開いておく
    try:
        if sys.platform == "win32":
            import msvcrt
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        return None
    return f


def state_identity(path: pathlib.Path | None) -> dict | None:
    """ステートのファイルの状態ハッシュ（fcs.identity）。ファイルが無い・書込み中で読めないときは理由を返す（推測で埋めない）。WI-0020"""
    if path is None:
        return None
    try:
        return {"file": path.name, **fcs.identity(path)}
    except FileNotFoundError:
        return {"file": path.name, "error": "ファイルが無い"}
    except Exception as exc:  # noqa: BLE001 状態ハッシュが取れなくても監視は止めない
        return {"file": path.name, "error": f"読めない（{type(exc).__name__}）"}


def sha256(path: pathlib.Path) -> str | None:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


SAV_REGIONS = [  # (WRAM の .sav 内オフセットの範囲, 名前)。output/phase1/sram-map.md による
    (0x0000, 0x0200, "bank0 作業用"), (0x0200, 0x02C0, "順位表"), (0x02C0, 0x0300, "署名・進行"),
    (0x0300, 0x1B00, "球団・選手"), (0x1B00, 0x2000, "成績の作業用の写し"), (0x2200, 0x4000, "シーズン成績"),
    (0x4000, 0x8000, "bank2・3"),
]


def sav_diff_summary(before: bytes, after: bytes) -> dict:
    """.sav の 2 つの版の違いを、領域ごとのバイト数にまとめる（中身そのものは出さない）。"""
    counts: dict[str, int] = {}
    total = 0
    for i, (x, y) in enumerate(zip(before, after)):
        if x != y:
            total += 1
            name = next((n for s, e, n in SAV_REGIONS if s <= i < e), "その他")
            counts[name] = counts.get(name, 0) + 1
    return {"changed_bytes": total, "by_region": counts}


def rom_identity(path: pathlib.Path) -> dict:
    data = path.read_bytes()
    return {"rom_prg_crc32": f"{zlib.crc32(data[16:16 + 0x40000]) & 0xFFFFFFFF:08X}", "rom_sha256": hashlib.sha256(data).hexdigest()}


def fceux_arg(path: pathlib.Path, cwd: pathlib.Path) -> str:
    """FCEUX のコマンド行に渡すパス。cwd からの相対が ASCII だけなら相対を、そうでなければ絶対パスを返す（WI-0115）。"""
    try:
        rel = os.path.relpath(path, cwd)
    except ValueError:   # 別のドライブ
        return str(path)
    return rel if rel.isascii() else str(path)


class Session:
    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
        # FCEUX は自分のフォルダを作業フォルダにして動くので、Lua に渡すパスは必ず絶対パスにする
        self.log_dir = pathlib.Path(args.log_dir).resolve()
        self.snap_dir = self.log_dir / "snapshots"
        # 隔離先は既定の work/tmp/fceux-session か、--sandbox-dir（work/tmp の下だけ）。WI-0025
        self.sandbox = pathlib.Path(getattr(args, "sandbox_dir", None) or SESSION_SANDBOX).resolve()
        if args.mode == "sandbox":
            self.fceux_dir = self.sandbox
        else:
            self.fceux_dir = FCEUX_DIR
        self.sav_path = self.fceux_dir / "sav" / f"{ROM.stem}.sav"
        self.lua_events = self.log_dir / f"{stamp}_lua_events.jsonl"
        ident = rom_identity(ROM)
        self.log = bpb_log.EventLog(self.log_dir / "pending.jsonl", input_info={
            **ident, "save_path": None, "save_sha256": None, "state_path": str(args.state) if args.state else None,
            "fceux": "FCEUX 2.6.6 win64"}, save_id=self.sav_path.name)
        self.log.path = self.log_dir / f"{stamp}_{self.log.session_id[:8]}.jsonl"
        self.proc: subprocess.Popen | None = None
        self.offset = 0
        self.last_msg = None
        self.hb_lost = False
        self.connected = False
        self.sav_sig = None
        self.snap_hashes: set[str] = set()
        self.bye_seen = False   # Lua の終わりの知らせ（FCEUX はこの後でセーブを書く）
        self.foreign: tuple[str, float] | None = None   # 動いている間に変わったセーブ（ハッシュ、気づいた時刻）

    # --- 準備 ---
    def prepare(self) -> None:
        self.log_dir.mkdir(parents=True, exist_ok=True)
        if self.args.mode == "sandbox":
            if self.sandbox.exists():
                shutil.rmtree(self.sandbox)
            self.sandbox.mkdir(parents=True)
            for name in FCEUX_FILES:
                shutil.copy2(FCEUX_DIR / name, self.sandbox / name)
            for sub in ("sav", "fcs", "snaps"):
                (self.sandbox / sub).mkdir()
            if getattr(self.args, "copy_cfg", False) and (FCEUX_DIR / "fceux.cfg").exists():
                # 実プレイと同じ設定で試すとき（試験用）。実プレイの cfg は読むだけで、書き換えない
                shutil.copy2(FCEUX_DIR / "fceux.cfg", self.sandbox / "fceux.cfg")
            if self.args.sav:
                shutil.copyfile(self.args.sav, self.sav_path)
            if getattr(self.args, "seed_fcs", None):
                # 試験用：前の隔離セッションのステートを置いて、セッションをまたいだ再開を試す（WI-0020）
                for f in pathlib.Path(self.args.seed_fcs).glob(f"{ROM.stem}.fc[0-9]"):
                    shutil.copy2(f, self.sandbox / "fcs" / f.name)
        else:
            # 実プレイ: 起動の前に、いまの .sav とステートを work/saves/<日時>/ に退避する（play.py と同じ。世代は消さない）
            import play
            dest = play.backup()
            self._backup_dir = str(dest.relative_to(ROOT)) if dest else None
        self.sav_sig = self._sav_signature()
        try:
            self._sav_bytes = self.sav_path.read_bytes()
        except OSError:
            self._sav_bytes = None
        self.log.input["save_path"] = str(self.sav_path.relative_to(ROOT)) if self.sav_path.exists() else None
        self.log.input["save_sha256"] = sha256(self.sav_path) if self.sav_path.exists() else None

    def _sav_signature(self):
        try:
            st = self.sav_path.stat()
            return (st.st_size, st.st_mtime_ns)
        except OSError:
            return None

    # --- 実行 ---
    def same_save_fceux(self) -> list[int]:
        """このセッションが起動する FCEUX と同じ実行ファイル（＝同じ sav フォルダ）で、すでに動いている FCEUX の pid（WI-0119）。"""
        try:
            return win32.processes_by_image(self.fceux_dir / "fceux64.exe")
        except OSError as exc:   # 一覧を取れないときは起動を止めない（記録だけ残す）
            self.log_dir.mkdir(parents=True, exist_ok=True)
            self.log.emit("system.warning", {"message": f"動いている FCEUX を確かめられませんでした（{exc}）"})
            return []

    def run(self) -> int:
        # 1. 鍵：同じフォルダのセッションが、確かめてから起動するまでの間に、もう 1 つ起動するのを防ぐ
        self._lock = acquire_lock(lock_path(self.fceux_dir))
        if self._lock is None:
            msg = ("同じセーブを使う別のセッションが起動の途中か、動いています。"
                   "2 つの FCEUX が同じセーブを使うと、後から終わったほうが上書きするため、起動しません")
            print(msg, file=sys.stderr)
            self.log_dir.mkdir(parents=True, exist_ok=True)
            self.log.emit("system.error", {"message": msg, "lock": str(lock_path(self.fceux_dir)), "fceux_dir": str(self.fceux_dir)})
            self.finish("already-running")
            return EXIT_ALREADY_RUNNING
        # 2. プロセス：セッションを通さずに動いている FCEUX（手で起動した・前のセッションが残した）も数える
        others = self.same_save_fceux()
        if others:
            msg = (f"同じセーブを使う FCEUX がすでに動いています（pid {', '.join(map(str, others))}）。"
                   "2 つの FCEUX が同じセーブを使うと、後から終わったほうが上書きするため、起動しません。"
                   "前の FCEUX を File → Exit で終えてから、もう一度起動してください")
            print(msg, file=sys.stderr)
            self.log_dir.mkdir(parents=True, exist_ok=True)
            self.log.emit("system.error", {"message": msg, "pids": others, "fceux_dir": str(self.fceux_dir)})
            self.finish("already-running")
            return EXIT_ALREADY_RUNNING
        self.prepare()
        prev = self.previous_session()
        self.log.emit("system.session_started", {
            "mode": self.args.mode, "rom": self.log.input.get("rom_prg_crc32"), "save": self.log.input.get("save_sha256", None) and self.log.input["save_sha256"][:12],
            "log_file": self.log.path.name, "lua_events_file": self.lua_events.name,
            "backup_dir": getattr(self, "_backup_dir", None)})
        if prev:
            self.log.emit("system.previous_session_incomplete", prev)
            if prev.get("last_save_sha256") and self.log.input.get("save_sha256") and prev["last_save_sha256"] != self.log.input["save_sha256"]:
                self.log.emit("system.battery_save_changed", {"sha256_before": prev["last_save_sha256"], "sha256_after": self.log.input["save_sha256"],
                                                              "diff": None, "note": "前回のセッションの記録が途切れた後に変化（FCEUX の終了時に書かれた可能性）"},
                              confidence="PROBABLE", dedupe_key=f"sav-changed:{self.log.input['save_sha256']}")
        env = dict(os.environ, BPB_LUA_EVENTS=str(self.lua_events), BPB_AUTOTEST="1" if self.args.autotest else "0")
        if self.args.mode == "sandbox" and (getattr(self.args, "test_state", None) or getattr(self.args, "test_boot", False)):
            shots = getattr(self.args, "test_shots", None)
            if shots:
                pathlib.Path(shots).mkdir(parents=True, exist_ok=True)
            env.update(BPB_TEST_STATE=str(pathlib.Path(self.args.test_state).resolve()) if self.args.test_state else "",
                       BPB_TEST_FROM_BOOT="1" if getattr(self.args, "test_boot", False) else "0",
                       BPB_TEST_ADVANCE_AFTER=str(getattr(self.args, "test_advance_after", None) or ""),
                       BPB_TEST_PRESS=self.args.test_press or "", BPB_TEST_EXIT=str(self.args.test_exit or ""),
                       BPB_TEST_ADVANCE="1" if getattr(self.args, "test_advance", False) else "0",
                       BPB_TEST_SHOTS=str(pathlib.Path(shots).resolve()) if shots else "",
                       BPB_TEST_SPEED=getattr(self.args, "test_speed", None) or "",
                       BPB_TEST_ADVANCE_EVERY=str(getattr(self.args, "test_advance_every", None) or ""))
        lua = MONITOR
        turbo_dir = getattr(self.args, "turbo_dir", None)
        if turbo_dir:
            env["BPB_TURBO_DIR"] = str(pathlib.Path(turbo_dir).resolve())
            lua = PLAY_LUA
        # Lua と ROM は FCEUX のフォルダからの相対パスで渡す（WI-0115）。FCEUX 2.6.6 は、日本語を含む絶対パスの ROM を開けない
        # （黒い画面のまま・Lua も動かない。2026-12-20 に「…\ポータブル 試験\…」で確認）。RetroUX-BPP のフォルダの中なら相対は ASCII だけになる
        cmd = [str(self.fceux_dir / "fceux64.exe"), "-lua", fceux_arg(lua, self.fceux_dir), fceux_arg(ROM, self.fceux_dir)]
        try:
            self.proc = subprocess.Popen(cmd, cwd=str(self.fceux_dir), env=env)
        except OSError as exc:
            self.log.emit("system.error", {"message": f"FCEUX を起動できません: {exc}"})
            return self.finish("launch-failed")
        self.log.emit("system.emulator_launched", {"pid": self.proc.pid, "fceux_dir": str(self.fceux_dir.relative_to(ROOT))})
        if self.args.state:
            self.log.emit("system.warning", {"message": "--state の自動読込みは未実装。FCEUX のメニューから読み込むこと"})
        start = time.time()
        try:
            while True:
                self.poll_lua()
                self.poll_sav()
                self.check_foreign()
                self.poll_states()
                self.check_heartbeat()
                if self.proc.poll() is not None:
                    break
                if self.args.timeout and time.time() - start > self.args.timeout:
                    self.log.emit("system.warning", {"message": f"制限時間 {self.args.timeout} 秒に達したので、起動した FCEUX を止める"})
                    self.proc.terminate()
                    self.proc.wait(10)
                    break
                time.sleep(POLL)
        except KeyboardInterrupt:
            self.log.emit("system.warning", {"message": "利用者の中断（Ctrl+C）"})
        time.sleep(0.5)
        self.poll_lua()
        code = self.proc.poll()
        self.log.emit("system.emulator_disconnected", {"reason": f"プロセス終了（終了コード {code}）", "exit_code": code,
                                                       "was_connected": self.connected})
        self.poll_sav()
        return self.finish("normal" if code == 0 else f"exit-code-{code}")

    def check_foreign(self) -> None:
        """自分の FCEUX が動いている間に別のプロセスがセーブを書いたら、知らせる（poll_sav が候補を置く。WI-0119）。
        自分の FCEUX を終えると、その中の古い進み具合で上書きされる（いま書かれたセーブはスナップショットに残る）。"""
        if not self.foreign or time.time() - self.foreign[1] < FOREIGN_WAIT:
            return
        digest, _ = self.foreign
        self.foreign = None
        if self.proc is None or self.proc.poll() is not None or self.bye_seen:
            return   # 自分の FCEUX が終わるときの書き込みだった
        self.log.emit("system.warning", {
            "message": "ゲームの動いている間に、別のプロセスがいつものセーブを書きました。このゲームを終えると、そのセーブは"
                       "このゲームの進み具合で上書きされます（書かれたセーブはスナップショットに残します）",
            "sha256": digest}, dedupe_key=f"sav-foreign:{digest}")

    def previous_session(self) -> dict | None:
        """同じログのフォルダで、直前のセッションが session_ended なしで終わっていれば、その要約を返す。"""
        logs = sorted(p for p in self.log_dir.glob("*.jsonl") if "lua_events" not in p.name and p != self.log.path)
        if not logs:
            return None
        evs = bpb_log.read(logs[-1])
        if not evs or evs[-1].get("event_type") == "system.session_ended":
            return None
        last_sha = next((e.get("input", {}).get("save_sha256") for e in reversed(evs) if e.get("input", {}).get("save_sha256")), None)
        return {"file": logs[-1].name, "last_event": evs[-1].get("event_type"), "last_timestamp": evs[-1].get("timestamp"),
                "last_save_sha256": last_sha,
                "note": "前回のセッションは終了の記録がない（コマンドの窓を先に閉じた・異常終了など）"}

    def finish(self, reason: str) -> int:
        st = self.log.stats()
        self.log.emit("system.session_ended", {"reason": reason, "written": st["written"] + 1, "failed": st["failed"],
                                               "dropped": st["dropped"], "duplicates": st["duplicates"]})
        print(json.dumps({"log": str(self.log.path), "session_id": self.log.session_id, **self.log.stats()}, ensure_ascii=False))
        return 0

    # --- Lua からのメッセージ ---
    def poll_lua(self) -> None:
        try:
            with open(self.lua_events, "rb") as f:
                f.seek(self.offset)
                data = f.read()
        except OSError:
            return
        if not data:
            return
        end = data.rfind(b"\n")
        if end < 0:
            return
        self.offset += end + 1
        for raw in data[:end].split(b"\n"):
            try:
                msg = json.loads(raw.decode("utf-8", "replace"))
            except json.JSONDecodeError:
                self.log.emit("system.warning", {"message": "監視スクリプトから読めない行を受け取った", "bytes": len(raw)})
                continue
            self.last_msg = time.time()
            self.handle(msg)

    def handle(self, msg: dict) -> None:
        kind = msg.get("t")
        frame = msg.get("frame")
        if self.hb_lost:
            self.hb_lost = False
            self.log.emit("system.warning", {"message": "FCEUX からの応答が戻った"}, frame=frame)
        if kind == "hello":
            self.connected = True
            self.log.emit("system.emulator_connected", {"monitor": msg.get("monitor"), "rom_file": msg.get("rom"),
                                                        "rom_md5": msg.get("md5") or None, "autotest": msg.get("autotest")},
                          source="lua", frame=frame, dedupe_key="connected")
        elif kind == "state_saved":
            self.log.emit("system.savestate_saved", {"slot": msg.get("slot"), "how": msg.get("how")}, source="lua", frame=frame)
        elif kind == "state_loaded":
            # 読み込んだステートの状態ハッシュ。スロットの番号ならそのファイル、試験の読込みなら渡したファイルを読む（WI-0020）
            slot = str(msg.get("slot"))
            if slot.isdigit():
                path = self.fceux_dir / "fcs" / f"{ROM.stem}.fc{slot}"
            elif slot == "test-state" and getattr(self.args, "test_state", None):
                path = pathlib.Path(self.args.test_state)
            else:
                path = None
            self.log.emit("system.savestate_loaded", {"slot": msg.get("slot"), "how": msg.get("how"),
                                                      "loaded_state": state_identity(path)}, source="lua", frame=frame)
            self._load_attempt = None
            self._last_load = time.time()
        elif kind == "rollback":
            tl = self.log.new_timeline()
            self.log.emit("system.rollback_detected", {"from_frame": msg.get("from_frame"), "to_frame": msg.get("to_frame"),
                                                       "direction": msg.get("direction") or "back", "timeline": tl},
                          source="lua", frame=msg.get("to_frame"))
            self._load_attempt = None
            self._last_load = time.time()
        elif kind == "standings":
            prev_tl, prev = getattr(self, "_last_standings", (None, None))
            role = "baseline" if prev is None or prev_tl != self.log.timeline else "update"
            self.log.emit("pennant.standings_observed", {
                "role": role, "total_games": msg.get("total_games"), "games": msg.get("games"), "wins": msg.get("wins"),
                "losses": msg.get("losses"), "draws": msg.get("draws"), "at_bats": msg.get("at_bats"), "hits": msg.get("hits"),
                "outs": msg.get("outs"), "progress_62EA": msg.get("progress"), "phase": msg.get("phase"),
                "result_entries_since_last": msg.get("result_entries")},
                source="lua", confidence="CONFIRMED", frame=frame,
                dedupe_key=f"standings:{self.log.timeline}:{msg.get('total_games')}")
            self.derive_game(msg, frame)
        elif kind == "phase":
            # 値の意味は SKP の試合での候補（毎試合 0→7→3→15→11→15→0）。COM の試合中は同じ値が何度も出るので、画面の判定には使わない。
            # 記録だけ残し、確度は HYPOTHESIS にする（WI-0026。画面の判定は screen を使う）
            names = {15: "メニュー・対戦カード（SKP での候補）", 11: "対戦カード（途中、SKP での候補）", 0: "試合中（SKP での候補）",
                     7: "結果の画面（SKP での候補）", 3: "結果の画面を抜けた直後（SKP での候補）"}
            self.log.emit("pennant.phase_observed", {"phase": msg.get("phase"), "previous": msg.get("previous"),
                                                     "meaning": names.get(msg.get("phase"), "不明"), "result_flag": msg.get("result_flag")},
                          source="lua", confidence="HYPOTHESIS", frame=frame)
            # 試合開始は $00FB では判定しない（COM の試合中にも 15→0 が出て誤検出した。WI-0026）。screen の移り変わりで判定する
        elif kind == "screen":
            # 判定の確度：メニュー・対戦カード・結果・試合中は全フレームの記録で確かめた（PROBABLE）。リーグデータ・日程表・確認の窓は 1〜2 回の観測（HYPOTHESIS）
            known = {"menu_official": "メニュー（カーソルが公式戦）", "menu_other": "メニュー（公式戦以外）", "card": "対戦カード", "in_game": "試合中",
                     "result": "結果の画面", "league_data": "リーグデータ", "schedule": "日程表", "confirm_dialog": "確認の窓"}
            name = msg.get("screen")
            conf = "PROBABLE" if name in ("menu_official", "menu_other", "card", "in_game", "result") else "HYPOTHESIS"
            self.log.emit("pennant.screen_observed", {"screen": name, "meaning": known.get(name, "不明"), "previous": msg.get("previous") or None,
                                                      "values": {k: msg.get(k) for k in ("fb", "s31", "s45", "s301", "s372")}},
                          source="lua", confidence=conf, frame=frame)
            valid = all(isinstance(msg.get(k), int) and msg[k] <= 11 for k in ("away_team", "home_team")) and msg.get("away_team") != msg.get("home_team")
            if name == "in_game" and msg.get("previous") == "card" and valid:
                at = lambda k: self.TEAMS[msg[k]] if isinstance(msg.get(k), int) and msg[k] <= 11 else None
                self.log.emit("pennant.game_started", {"away": at("away_team"), "home": at("home_team"),
                                                       "score_at_start": [msg.get("away_runs"), msg.get("home_runs")],
                                                       "rule": "画面の判定が対戦カードから試合中（$0372＝2）に変わった（WI-0026）"},
                              source="analyzer", confidence="PROBABLE", frame=frame)
        elif kind == "auto_press":
            self.log.emit("system.test_input", {"button": "A", "screen": msg.get("screen")}, source="lua", frame=frame)
        elif kind == "test_halt":
            self.log.emit("system.warning", {"message": f"試験の自動の進行を止めた（{msg.get('reason')}：{msg.get('screen')}）",
                                             "screen": msg.get("screen")}, source="lua", frame=frame)
        elif kind == "test_shot":
            self.log.emit("system.test_capture", {"n": msg.get("n"), "away_team": msg.get("away_team"), "away_runs": msg.get("away_runs"),
                                                  "home_team": msg.get("home_team"), "home_runs": msg.get("home_runs")},
                          source="lua", frame=frame)
        elif kind == "bye":
            self.bye_seen = True
            self.log.emit("system.monitor_stopped", {"reason": msg.get("reason") or "FCEUX 側の終了",
                                                     "write_failures": msg.get("write_failures")},
                          source="lua", frame=frame, dedupe_key=f"bye:{self.log.timeline}:{msg.get('reason')}")
        elif kind == "hb":
            pass  # 生存通知はログに書かない（RAM のフレーム単位の変化を記録しない方針）
        else:
            self.log.emit("system.warning", {"message": f"知らない種類のメッセージ: {kind}"}, source="lua", frame=frame)

    TEAMS = ["C", "D", "S", "G", "W", "T", "L", "Bu", "B", "F", "H", "M"]

    def derive_game(self, msg: dict, frame: int | None) -> None:
        """同じ timeline の直前の順位表との差から試合の終了を導く（WI-0017）。

        - その timeline の最初の観測は基準値（baseline）として持つだけで、試合の発生とは見なさない。
        - 巻き戻しをまたいで差を取らない（timeline が変わったら直前の値を捨てる）。累計を足し合わせない。
        - 試合数が 1 ずつ増えた球団がちょうど 2 つなら「1 試合」として、次の照合を全部記録する：
            games（試合数の型）、result（勝・敗・分の増え方が 1 試合ぶん）、stats（両球団の打数と投球アウトが増えた）、
            score（RAM $0201/$0202 の大小が勝敗と合う。引分けなら同点）、screen（前回の観測から結果の画面に入った）。
          games と result が通らなければ記録しない（警告だけ）。残りに通らないものがあれば確度を HYPOTHESIS に下げる。
        - 3 球団以上・2 以上増えた球団があれば、複数の試合をまとめて観測したもの（games_batch_observed）として残し、
          どの試合がどの結果かは割り当てない。
        - どの timeline の結果を正史とするかは決めない（canon は unresolved。正史の確定は別の設計で行う）。
        """
        prev_tl, prev = getattr(self, "_last_standings", (None, None))
        self._last_standings = (self.log.timeline, msg)
        if prev is None or prev_tl != self.log.timeline or not prev.get("games") or not msg.get("games"):
            return
        dg = [b - a for a, b in zip(prev["games"], msg["games"])]
        changed = [i for i, d in enumerate(dg) if d != 0]
        if not changed:
            return
        if any(d < 0 for d in dg):
            self.log.emit("system.warning", {"message": f"順位表の試合数が減った（巻き戻し以外での減少は想定外）：{dg}"},
                          source="analyzer", frame=frame)
            return
        dwin = [b - a for a, b in zip(prev["wins"], msg["wins"])]
        dloss = [b - a for a, b in zip(prev["losses"], msg["losses"])]
        ddraw = [b - a for a, b in zip(prev.get("draws") or [0] * 12, msg.get("draws") or [0] * 12)]
        if len(changed) != 2 or any(dg[i] != 1 for i in changed):
            games_total = sum(dg)
            consistent = all(dwin[i] + dloss[i] + ddraw[i] == dg[i] for i in range(12)) and games_total % 2 == 0
            self.log.emit("pennant.games_batch_observed", {
                "games_delta": dg, "wins_delta": dwin, "losses_delta": dloss, "draws_delta": ddraw,
                "games_in_batch": games_total // 2 if games_total % 2 == 0 else None, "consistent": consistent,
                "result_entries_since_last": msg.get("result_entries"), "canon": "unresolved",
                "note": "複数の試合をまとめて観測した。どの組合せで何試合あったかは割り当てない"},
                source="analyzer", confidence="PROBABLE" if consistent else "HYPOTHESIS", frame=frame,
                dedupe_key=f"batch:{self.log.timeline}:{msg.get('total_games')}")
            return
        a, b = changed
        checks: dict[str, bool | None] = {"games": True}
        if dwin[a] == 1 and dloss[b] == 1 and dloss[a] == 0 and dwin[b] == 0 and ddraw[a] == ddraw[b] == 0:
            winner, loser, draw = a, b, False
        elif dwin[b] == 1 and dloss[a] == 1 and dloss[b] == 0 and dwin[a] == 0 and ddraw[a] == ddraw[b] == 0:
            winner, loser, draw = b, a, False
        elif dwin[a] == dwin[b] == dloss[a] == dloss[b] == 0 and ddraw[a] == ddraw[b] == 1:
            winner, loser, draw = None, None, True
        else:
            self.log.emit("system.warning", {"message": f"勝敗の増え方が 1 試合ぶんとして読めない（勝 {dwin}、敗 {dloss}、分 {ddraw}）"},
                          source="analyzer", frame=frame)
            return
        checks["result"] = True
        if msg.get("at_bats") and prev.get("at_bats") and msg.get("outs") and prev.get("outs"):
            checks["stats"] = all(msg["at_bats"][i] > prev["at_bats"][i] and msg["outs"][i] > prev["outs"][i] for i in (a, b))
        else:
            checks["stats"] = None
        if isinstance(msg.get("r_frame"), int) and msg["r_frame"] >= 0:
            # 結果の画面に入った瞬間に控えた対戦と得点（早送りで RAM が次の試合に変わっていても正しい）
            away, home, ar, hr_ = msg.get("r_away_team"), msg.get("r_home_team"), msg.get("r_away_runs"), msg.get("r_home_runs")
            score_source = f"結果の画面に入った瞬間（frame {msg['r_frame']}）"
        else:
            away, home = msg.get("away_team"), msg.get("home_team")
            ar, hr_ = msg.get("away_runs"), msg.get("home_runs")
            score_source = "順位表を観測した時点の RAM（結果の画面に入るところを見ていない）"
        if away is None or home is None or away > 11 or home > 11:
            checks["teams"] = None
            checks["score"] = None
        else:
            checks["teams"] = {away, home} == {a, b}
            if draw:
                checks["score"] = ar == hr_
            else:
                checks["score"] = (ar > hr_ and away == winner) or (hr_ > ar and home == winner)
        entries = msg.get("result_entries")
        checks["screen"] = None if entries is None else entries >= 1
        result = {
            "teams": [self.TEAMS[a], self.TEAMS[b]], "draw": draw,
            "winner": None if draw else self.TEAMS[winner], "loser": None if draw else self.TEAMS[loser],
            "away": {"team": self.TEAMS[away] if away is not None and away <= 11 else None, "runs": ar},
            "home": {"team": self.TEAMS[home] if home is not None and home <= 11 else None, "runs": hr_},
            "score": f"{self.TEAMS[away] if away is not None and away <= 11 else '?'} {ar} - {hr_} {self.TEAMS[home] if home is not None and home <= 11 else '?'}",
            "checks": checks, "score_source": score_source,
            "failed_checks": [k for k, v in checks.items() if v is False],
            "total_games_after": msg.get("total_games"), "progress_62EA": msg.get("progress"), "canon": "unresolved",
            "rule": "順位表の差（同じ timeline）＋打数・投球アウトの増加＋ RAM の対戦と得点（$0200/$0201/$0280/$0281）＋結果の画面（$00FB＝7）の照合"}
        confidence = "PROBABLE" if not result["failed_checks"] else "HYPOTHESIS"
        self.log.emit("pennant.game_finished", result, source="analyzer", confidence=confidence, frame=frame,
                      dedupe_key=f"game:{self.log.timeline}:{msg.get('total_games')}")

    def check_heartbeat(self) -> None:
        if self.connected and self.last_msg and not self.hb_lost and time.time() - self.last_msg > HEARTBEAT_TIMEOUT:
            self.hb_lost = True
            self.log.emit("system.heartbeat_lost", {"seconds": round(time.time() - self.last_msg, 1)}, confidence="CONFIRMED")

    # --- ステートのファイル（利用者の F5 などの保存。Lua の registersave が呼ばれない場合の受け皿） ---
    def poll_states(self) -> None:
        current = {}
        for f in (self.fceux_dir / "fcs").glob(f"{ROM.stem}.fc[0-9]"):
            try:
                st = f.stat()
                current[f.name] = (st.st_size, st.st_mtime_ns)
            except OSError:
                continue
        bak = self.fceux_dir / "fcs" / f"{ROM.stem}.bak.fc0"
        try:
            bak_sig = (bak.stat().st_size, bak.stat().st_mtime_ns)
        except OSError:
            bak_sig = None
        if not hasattr(self, "_states"):
            self._states = current
            self._bak_sig = bak_sig
            return
        if bak_sig and bak_sig != getattr(self, "_bak_sig", None):
            # FCEUX はステートを読み込む直前に、いまの状態を <ROM>.bak.fc0 に控える（読込みの取り消し用）。読込みの操作の証拠として使う
            confirmed = time.time() - getattr(self, "_last_load", 0) <= 3
            # 控えは「読み込む直前の状態」＝読込みで離れた側の最後の状態。その状態ハッシュも残す（WI-0020）
            self.log.emit("system.savestate_load_attempted", {"undo_backup": bak.name,
                                                              "state_changed": True if confirmed else None,
                                                              "undo_state": state_identity(bak)},
                          confidence="PROBABLE", dedupe_key=f"bak:{bak_sig[1]}")
            # 読込みのフック・フレームの不連続がすでに来ていれば確認済み。来ていなければ 3 秒待って、来なければ警告する
            self._load_attempt = None if confirmed else time.time()
        self._bak_sig = bak_sig
        if getattr(self, "_load_attempt", None) and time.time() - self._load_attempt > 3:
            self.log.emit("system.warning", {"message": "ステートの読込みの操作はあったが、状態は変わらなかった（選択中のスロットにステートのファイルが無い可能性）"},
                          confidence="PROBABLE")
            self._load_attempt = None
        for name, sig in current.items():
            if self._states.get(name) != sig:
                digest = sha256(self.fceux_dir / "fcs" / name)
                ident = state_identity(self.fceux_dir / "fcs" / name) or {}
                self.log.emit("system.savestate_saved", {"slot": name[-1], "how": "ステートのファイルの更新を検出", "file": name,
                                                         "sha256": digest, "state_hash": ident.get("state_hash"),
                                                         "state_frame": ident.get("frame"), "wram_sha256": ident.get("wram_sha256"),
                                                         "identity_error": ident.get("error")},
                              dedupe_key=f"fcs:{name}:{digest}")
        self._states = current

    # --- バッテリーセーブ ---
    def poll_sav(self) -> None:
        sig = self._sav_signature()
        if sig is None or sig == self.sav_sig:
            return
        self.sav_sig = sig
        digest = sha256(self.sav_path)
        if digest is None:
            self.log.emit("system.warning", {"message": "バッテリーセーブを読めない（書込み中の可能性）"})
            self.sav_sig = None
            return
        # ファイルが書かれたこと（written）と、中身が変わったこと（changed）を分けて記録する
        try:
            data = self.sav_path.read_bytes()
        except OSError:
            data = b""
        before = getattr(self, "_sav_bytes", None)
        changed = digest != self.log.input.get("save_sha256")
        self.log.emit("system.battery_save_written", {"size": sig[0], "sha256": digest, "content_changed": changed},
                      dedupe_key=f"sav-written:{sig[1]}", input_override={"save_sha256": digest})
        if changed:
            summary = sav_diff_summary(before, data) if before is not None and len(before) == len(data) else None
            self.log.emit("system.battery_save_changed", {"sha256_before": self.log.input.get("save_sha256"), "sha256_after": digest,
                                                          "diff": summary}, dedupe_key=f"sav-changed:{digest}",
                          input_override={"save_sha256": digest})
        if self.proc is not None and self.proc.poll() is None and not self.bye_seen:
            # FCEUX はセーブを終わるときにだけ書く。自分の FCEUX が動いている間に変わったなら、別のプロセスが書いた（WI-0119）。
            # 自分の FCEUX が終わる途中の書き込み（Lua が動いていない・終わりの知らせが遅れた）と区別するため、
            # FOREIGN_WAIT 秒たっても自分の FCEUX が動いていたら知らせる（check_foreign）
            self.foreign = (digest, time.time())
        self._sav_bytes = data
        self.log.input["save_sha256"] = digest
        if digest in self.snap_hashes:
            return
        try:
            self.snap_dir.mkdir(parents=True, exist_ok=True)
            name = f"{datetime.datetime.now():%Y%m%d-%H%M%S}_{digest[:12]}.sav"
            target = self.snap_dir / name
            if not target.exists():
                shutil.copy2(self.sav_path, target)
            if sha256(target) != digest:
                self.log.emit("system.warning", {"message": "スナップショットのハッシュが元と合わない（書込み中に複製した可能性）"})
                return
            self.snap_hashes.add(digest)
            self.log.emit("system.snapshot_created", {"name": name, "sha256": digest, "kind": "battery-sav"},
                          dedupe_key=f"snap:{digest}", input_override={"save_sha256": digest})
        except OSError as exc:
            self.log.emit("system.error", {"message": f"スナップショットを作れない: {exc}"})


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=("sandbox", "play"), default="sandbox")
    ap.add_argument("--state", type=pathlib.Path)
    ap.add_argument("--sav", type=pathlib.Path)
    ap.add_argument("--log-dir", default=str(ROOT / "work" / "logs"))
    ap.add_argument("--autotest", action="store_true")
    ap.add_argument("--timeout", type=float, default=0)
    ap.add_argument("--test-state", help="試験用（sandbox だけ）：監視スクリプトが最初に読み込むステート")
    ap.add_argument("--test-press", help='試験用：読込み後のフレームで押すボタン（例 "A:60,A:200"）')
    ap.add_argument("--test-exit", type=int, help="試験用：読込み後このフレーム数で終わる")
    ap.add_argument("--test-advance", action="store_true", help="試験用：試合中以外は A を押して試合を進める")
    ap.add_argument("--test-shots", help="試験用：結果の画面を保存するフォルダ")
    ap.add_argument("--test-speed", help="試験用：emu.speedmode（maximum など）")
    ap.add_argument("--test-advance-every", type=int, help="試験用：A を押す間隔（フレーム。既定 150）")
    ap.add_argument("--sandbox-dir", help="試験用（sandbox だけ）：隔離先のフォルダ（work/tmp の下だけ。起動のたびに作り直す）")
    ap.add_argument("--test-boot", action="store_true", help="試験用（sandbox だけ）：ステートを読まず、電源を入れたところから --test-press などの操作をする")
    ap.add_argument("--test-advance-after", type=int, help="試験用：このフレームまでは試合を進める A を押さない")
    ap.add_argument("--seed-fcs", help="試験用（sandbox だけ）：このフォルダのステート（<ROM>.fc0〜9）を隔離環境に置いてから起動する")
    ap.add_argument("--turbo-dir", help="ターボの指示と状態のフォルダ。付けると監視に加えてターボ（turbo_agent.lua）も動かす（メイン画面が付ける。WI-0104）")
    ap.add_argument("--copy-cfg", action="store_true", help="試験用（sandbox だけ）：実プレイの fceux.cfg を隔離環境へ写して起動する")
    args = ap.parse_args()
    if args.mode == "play" and args.sav:
        print("play モードでは --sav を使わない（利用者のセーブをそのまま使う）", file=sys.stderr)
        return 2
    if args.mode == "play" and args.seed_fcs:
        print("play モードでは --seed-fcs を使わない（利用者のステートに触れない）", file=sys.stderr)
        return 2
    if args.sandbox_dir:
        tmp = (ROOT / "work" / "tmp").resolve()
        sd = pathlib.Path(args.sandbox_dir).resolve()
        if args.mode != "sandbox" or tmp not in sd.parents:
            print(f"--sandbox-dir は sandbox モードで work/tmp の下だけ: {sd}", file=sys.stderr)
            return 2
    if (args.test_boot or args.test_advance_after) and args.mode != "sandbox":
        print("--test-boot などの試験の操作は sandbox モードだけ", file=sys.stderr)
        return 2
    if args.seed_fcs and not list(pathlib.Path(args.seed_fcs).glob(f"{ROM.stem}.fc[0-9]")):
        print(f"--seed-fcs にステート（{ROM.stem}.fc0〜9）が無い: {args.seed_fcs}", file=sys.stderr)
        return 2
    return Session(args).run()


if __name__ == "__main__":
    raise SystemExit(main())
