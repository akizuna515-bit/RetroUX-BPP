"""ターボ進行パネルの処理（Qt に依存しない。WI-0088、2026-12-06）。

FCEUX に常駐する scripts/lua/turbo_agent.lua と、フォルダの 2 つのファイルでやり取りする：
- command.txt：パネルが書く（seq・action・mode・target）。書き換えは一時ファイルからの置き換えで行う（途中の内容を読ませない）。
- status.json：Lua が 30 フレームごとに書く。読めないとき（書き換えの途中など）は None を返し、前の表示を残す。
"""
from __future__ import annotations

import json
import os
import pathlib
import time
from dataclasses import dataclass

STATE_LABELS = {"idle": "待機中", "running": "進行中", "stopping": "止めています（この試合の後で止まります）",
                "done": "完了", "stopped": "停止しました", "error": "止まりました（下の理由を確認）"}
STALE_SECONDS = 10.0  # 状態のファイルがこの秒数より古ければ、FCEUX（Lua）が動いていないとみなす


@dataclass(frozen=True)
class Command:
    seq: int
    action: str  # start / stop
    mode: str = ""  # season / games
    target: int = 0  # 1 球団当たりの試合数（games のとき）

    def text(self) -> str:
        if self.action not in ("start", "stop"):
            raise ValueError(f"action が不正です: {self.action}")
        if self.action == "start" and self.mode not in ("season", "games"):
            raise ValueError(f"mode が不正です: {self.mode}")
        if self.action == "start" and self.mode == "games" and not 1 <= self.target <= 200:
            raise ValueError(f"試合数が不正です: {self.target}")
        return f"seq={self.seq}\naction={self.action}\nmode={self.mode}\ntarget={self.target}\n"


def write_command(folder: pathlib.Path, cmd: Command, tries: int = 20, wait: float = 0.05) -> None:
    """置き換えは、Lua が command.txt を開いている瞬間だと Windows で PermissionError になるので、少し待って繰り返す。
    最後まで失敗したら OSError をそのまま上げる（パネルが利用者に知らせる）。"""
    tmp = folder / "command.tmp"
    tmp.write_text(cmd.text(), encoding="utf-8", newline="\n")
    for i in range(tries):
        try:
            os.replace(tmp, folder / "command.txt")
            return
        except PermissionError:
            if i == tries - 1:
                raise
            time.sleep(wait)


def next_seq(folder: pathlib.Path) -> int:
    """前の指示より大きい番号（Lua は番号が変わったときだけ指示を読む）。"""
    seq = int(time.time())
    try:
        for line in (folder / "command.txt").read_text(encoding="utf-8").splitlines():
            if line.startswith("seq="):
                seq = max(seq, int(line[4:]) + 1)
    except (OSError, ValueError):
        pass
    return seq


def read_status(folder: pathlib.Path) -> dict | None:
    try:
        data = json.loads((folder / "status.json").read_text(encoding="utf-8"))
        data["_age"] = time.time() - (folder / "status.json").stat().st_mtime
        return data
    except (OSError, ValueError):
        return None


def in_series(status: dict | None) -> bool:
    """日本シリーズ中か（このときは「指定の試合数まで」は使えない。WI-0117）。"""
    return bool(status and (status.get("season") or {}).get("series"))


def describe(status: dict | None) -> list[str]:
    """パネルに出す行。"""
    if status is None:
        return ["ゲームの起動を待っています。ゲームが起動していなければ、起動してください"]
    lines = []
    if status.get("_age", 0) > STALE_SECONDS:
        lines.append(f"⚠ ゲームからの応答が {status['_age']:.0f} 秒ありません（終了したか、一時停止していませんか）")
    lines.append(f"状態：{STATE_LABELS.get(status.get('state'), status.get('state'))}")
    lines.append(status.get("message", ""))
    s = status.get("season")
    if s:
        if s.get("series_done"):
            lines.append("日本シリーズは終わっています")
        elif s.get("series"):   # WI-0117：日本シリーズもターボで進める（1 日＝1 試合）
            lines.append(f"日本シリーズ：{s['days_done']} 試合終了（「シーズン終了まで進める」で最後まで進めます）")
        else:
            per_team = s["scheduled_per_team"]
            done = s["league_total_done"]
            lines.append(f"日程：{per_team} 試合制")
            lines.append(f"進行：各球団 {s['days_done']} 試合目まで終了")
        g = s.get("standings_games", [])
        if g and s.get("series") and not s.get("series_done") and not s.get("days_done"):   # シーズン終了時だけ（WI-0102 の T-18）
            lines.append("最終戦は、成績表を開くと順位表に反映されます")
        modes = s.get("team_modes", [])
        counts = {m: modes.count(m) for m in ("SKP", "COM", "MAN") if modes.count(m)}
        lines.append("球団のモード：" + "・".join(f"{m} {n}" for m, n in counts.items()))
        if counts.get("MAN"):
            lines.append("MAN の球団があるため進められません。リーグデータでモードを COM か SKP にしてください")
    if status.get("velocity_display"):
        off = status.get("velocity_offset")
        lines.append("球速の表示：" + VELOCITY_LABELS.get(status["velocity_display"], status["velocity_display"])
                     + (f"（補正 {off} km/h）" if off is not None and status["velocity_display"] == "modern" else ""))
    if status.get("state") in ("running", "stopping"):
        lines.append(f"目標：各球団 {status.get('target_per_team')} 試合目まで（今回 {status.get('results_seen')} 試合）")
    return lines


def can_start(status: dict | None) -> tuple[bool, str]:
    if status is None or status.get("_age", 0) > STALE_SECONDS:
        return False, "ゲームが応答していません"
    if status.get("state") in ("running", "stopping"):
        return False, "進行中です"
    s = status.get("season")
    if s and s.get("series_done"):
        return False, "日本シリーズは終わっています"
    if s and "MAN" in s.get("team_modes", []):
        return False, "MAN の球団があります"
    return True, ""


# 球速の表示（WI-0093・WI-0094）：display.txt に velocity=modern|original と offset=<補正値>。
# 表示の ON／OFF（velocity）と補正値（offset）は別の値で、片方を書いてももう片方は残す。補正値の元は scripts/velocity_param.py の設定
def read_display(folder: pathlib.Path) -> dict:
    out: dict = {"velocity": "modern", "offset": None}
    try:
        for line in (folder / "display.txt").read_text(encoding="utf-8").splitlines():
            key, _, value = line.strip().partition("=")
            if key == "velocity" and value in ("modern", "original"):
                out["velocity"] = value
            elif key == "offset" and value.isdigit():
                out["offset"] = int(value)
    except OSError:
        pass
    return out


def write_display(folder: pathlib.Path, velocity: str | None = None, offset: int | None = None, tries: int = 20, wait: float = 0.05) -> None:
    cur = read_display(folder)
    if velocity is not None:
        if velocity not in ("modern", "original"):
            raise ValueError(f"球速の表示が不正です: {velocity}")
        cur["velocity"] = velocity
    if offset is not None:
        cur["offset"] = offset
    text = f"velocity={cur['velocity']}\n" + (f"offset={cur['offset']}\n" if cur["offset"] is not None else "")
    tmp = folder / "display.tmp"
    tmp.write_text(text, encoding="utf-8", newline="\n")
    for i in range(tries):
        try:
            os.replace(tmp, folder / "display.txt")
            return
        except PermissionError:
            if i == tries - 1:
                raise
            time.sleep(wait)


def read_source_offset(folder: pathlib.Path) -> int | None:
    """試遊の環境の元のセーブを生成したときの補正値（起動ファイルが <folder>/source.json に書く）。分からなければ None。"""
    try:
        v = json.loads((folder / "source.json").read_text(encoding="utf-8")).get("generation_offset")
        return v if isinstance(v, int) else None
    except (OSError, ValueError):
        return None


def read_velocity_display(folder: pathlib.Path) -> str:
    return read_display(folder)["velocity"]


def write_velocity_display(folder: pathlib.Path, mode: str) -> None:
    write_display(folder, velocity=mode)


VELOCITY_LABELS = {"modern": "現代の数字", "original": "ゲーム本来の数字", "off": "差し替えなし（試験用）"}   # off は試験の設定でだけ出る
