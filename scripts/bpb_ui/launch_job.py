"""Import したセーブで FCEUX を起動する導線（WI-0089）。Qt に依存しない（試験しやすくするため）。

- 実プレイの環境（tools/fceux。sav・fcs を含む）は読むだけ。起動のたびに work/playtest-import/<日時>-<セーブの名前>/ を
  新しく作り、FCEUX の実行ファイル・DLL・設定・原本の ROM の写しと、セーブの**写し**を置いて、そこで起動する
  （scripts/playtest_ed1.py --use と同じ考え方。ただし試遊の A・B の環境も変えない）
- 元のセーブ（Import の出力）は読むだけ。ゲームで遊んだ結果は、写しの sav/bpbs_prg0.sav にだけ書かれる
- 同じ環境で続きを遊ぶための play.cmd（ASCII だけ）も置く。起動ファイルへ渡す方式の代わりに、場所を示すだけでもよい
- 作る前と後で、tools/fceux の sav・fcs と原本の ROM のハッシュが変わっていないことを確かめる
- Lua は付けない（自動操作・ターボなし。速度は FCEUX の通常）
- パネルから使うときは、写しの環境は作らない（FCEUX が 2 つ起動してしまうため。WI-0116）。adopt() で取り込んだセーブを
  いつものセーブ（tools/fceux/sav/bpbs_prg0.sav）にし、パネルのゲームをそのセーブで起動し直す。前のいつものセーブは
  work/saves/<日時>/ に控える（play.backup と同じ）。写しの環境（prepare・start）は、パネルの外（試験・確認の道具）で使う
"""
from __future__ import annotations

import datetime
import hashlib
import json
import os
import pathlib
import shutil
import subprocess
import sys
from dataclasses import dataclass
from typing import Callable

HERE = pathlib.Path(__file__).resolve().parent
SCRIPTS = HERE.parent
ROOT = SCRIPTS.parent
sys.path.insert(0, str(SCRIPTS))
import hspbs  # noqa: E402
from bpb_ui import win32  # noqa: E402
import play  # noqa: E402  控え（play.backup）だけを使う
import playtest_ed1  # noqa: E402  定数（FCEUX の写すファイル・原本の ROM・PRG0 のハッシュ）だけを使う。関数は変えない

PLAY_ROOT = ROOT / "work" / "playtest-import"
FCEUX_SRC = playtest_ed1.FCEUX_SRC
FCEUX_FILES = playtest_ed1.FCEUX_FILES
ROM_SRC = playtest_ed1.ROM_SRC
PRG0_SHA256 = playtest_ed1.PRG0_SHA256
SAV_SIZE = 32768
SAV_NAME = "bpbs_prg0.sav"
DEFAULT_SAV = FCEUX_SRC / "sav" / SAV_NAME   # いつものセーブ（export_job.DEFAULT_SAVE と同じ場所）
PLAY_CMD = ("@echo off\r\nrem Play this copied save with the copied FCEUX in this folder (no Lua, normal speed).\r\n"
            "rem Quit with File - Exit so that the save is written to sav\\bpbs_prg0.sav in this folder.\r\n"
            "cd /d \"%~dp0\"\r\nstart \"\" fceux64.exe bpbs_prg0.nes\r\n")


class LaunchError(Exception):
    pass


@dataclass(frozen=True)
class Env:
    env: pathlib.Path
    exe: pathlib.Path
    rom: pathlib.Path
    sav: pathlib.Path
    source: pathlib.Path
    source_sha256: str
    cmd_file: pathlib.Path


def sha256(p: pathlib.Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def protected() -> dict[str, str]:
    """実プレイの環境のセーブ・ステートと原本の ROM のハッシュ（起動の準備の前後で比べる）。"""
    files = [ROM_SRC] + [f for sub in ("sav", "fcs") for f in (FCEUX_SRC / sub).glob("*") if f.is_file()]
    return {str(f): sha256(f) for f in files if f.exists()}


def check_save(sav: pathlib.Path) -> str:
    """遊べる .sav か（32768 バイト・電池のセーブとして読める）。SHA-256 を返す。"""
    if not sav.is_file():
        raise LaunchError(f"セーブが見つかりません（{sav}）")
    if sav.stat().st_size != SAV_SIZE:
        raise LaunchError("セーブとして読めないファイルです")
    try:
        _, info = hspbs.load_wram(sav)
    except hspbs.DecodeError as exc:
        raise LaunchError("セーブとして読めないファイルです") from exc
    if info["format"] != "battery-sav":
        raise LaunchError("セーブ（.sav）を選んでください。ステートでは起動できません")
    return info["sha256"]


def new_env_dir(sav: pathlib.Path, now: datetime.datetime | None = None, root: pathlib.Path | None = None) -> pathlib.Path:
    root = root or PLAY_ROOT
    stamp = (now or datetime.datetime.now()).strftime("%Y%m%d-%H%M%S")
    base = root / f"{stamp}-{sav.stem}"
    out, n = base, 1
    while out.exists():
        n += 1
        out = base.with_name(f"{base.name}-{n}")
    return out


def prepare(sav: pathlib.Path, now: datetime.datetime | None = None, root: pathlib.Path | None = None) -> Env:
    """新しい環境のフォルダを作り、FCEUX・ROM・セーブの写しを置く。起動はしない。失敗したら作りかけのフォルダを消す。"""
    sav = sav.resolve()
    src_sha = check_save(sav)
    if sav.is_relative_to(FCEUX_SRC.resolve()):
        raise LaunchError("いつものセーブは選べません。反映したセーブなど、別の場所のセーブを選んでください")
    if not ROM_SRC.is_file() or sha256(ROM_SRC) != PRG0_SHA256:
        raise LaunchError("ROM が見つからないか、対応していない版です（PRG0 が必要）")
    missing = [n for n in FCEUX_FILES if not (FCEUX_SRC / n).is_file()]
    if missing:
        raise LaunchError(f"FCEUX のファイルが見つかりません（{'・'.join(missing)}）")
    before = protected()
    env = new_env_dir(sav, now, root)
    try:
        env.mkdir(parents=True)
        for sub in ("sav", "fcs", "snaps", "movies", "cheats"):
            (env / sub).mkdir()
        for name in FCEUX_FILES:
            shutil.copy2(FCEUX_SRC / name, env / name)
        rom = env / ROM_SRC.name
        shutil.copyfile(ROM_SRC, rom)
        dst = env / "sav" / SAV_NAME
        shutil.copyfile(sav, dst)
        dst.chmod(0o666)
        cmd_file = env / "play.cmd"
        cmd_file.write_bytes(PLAY_CMD.encode("ascii"))
        if sha256(dst) != src_sha or sha256(sav) != src_sha:
            raise LaunchError("セーブの写しを作る間に元のセーブが変わりました")
        if sha256(rom) != PRG0_SHA256:
            raise LaunchError("ROM の写しを作れませんでした")
        if protected() != before:
            raise LaunchError("準備の間にゲームが動いていたようです。ゲームを終了してからやり直してください")
        result = Env(env, env / "fceux64.exe", rom, dst, sav, src_sha, cmd_file)
        log(result, "prepared")
        return result
    except BaseException:
        shutil.rmtree(env, ignore_errors=True)
        raise


@dataclass(frozen=True)
class Adopted:
    source: pathlib.Path
    sha256: str
    dest: pathlib.Path
    backup: pathlib.Path | None   # 前のいつものセーブの控えのフォルダ。前のセーブが無ければ None


def adopt(sav: pathlib.Path, dest: pathlib.Path | None = None,
          backup: Callable[[], pathlib.Path | None] | None = None,
          running: Callable[[pathlib.Path], list[int]] | None = None) -> Adopted:
    """取り込んだセーブ（sav）を、いつものセーブ（dest）にする（WI-0116）。ゲーム（FCEUX）を終えてから呼ぶこと。

    1. sav が遊べるセーブか確かめる（check_save）
    2. いまのいつものセーブ（とステート）を控える（既定は play.backup → work/saves/<日時>/）。控えられなければ何も変えない
    3. 同じフォルダの一時ファイルに写してから置き換える（途中で止まっても、壊れたセーブを残さない）
    4. 置き換えた後のハッシュが sav と同じか確かめる
    そのセーブを使う FCEUX（dest の 1 つ上のフォルダの fceux64.exe）が動いていれば、何も変えずに断る（終わるときに上書きされるため。WI-0119）
    """
    dest = dest or DEFAULT_SAV
    exe = dest.parent.parent / "fceux64.exe"
    try:
        busy = (running or win32.processes_by_image)(exe)
    except OSError as exc:
        raise LaunchError(f"動いている FCEUX を確かめられないため、いつものセーブを置き換えません（{exc}）") from exc
    if busy:
        raise LaunchError("このセーブを使う FCEUX が動いています。FCEUX の File → Exit で終えてから、もう一度押してください"
                          "（いつものセーブは変わっていません）")
    sav = sav.resolve()
    src_sha = check_save(sav)
    if sav == dest.resolve():
        raise LaunchError("いつものセーブそのものです。反映して保存した新しいセーブを選んでください")
    backup_dir = (backup or play.backup)() if dest.exists() else None
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".adopt-tmp")
    try:
        shutil.copyfile(sav, tmp)
        if sha256(tmp) != src_sha:
            raise LaunchError("セーブを写す間に、元のセーブが変わりました")
        os.replace(tmp, dest)
    finally:
        tmp.unlink(missing_ok=True)
    if sha256(dest) != src_sha:
        raise LaunchError("いつものセーブを置き換えられませんでした")
    return Adopted(sav, src_sha, dest, backup_dir)


def describe_adopted(a: Adopted) -> list[str]:
    lines = [f"反映したセーブ（{a.source.name}）を、いつものセーブにしました：{a.dest}"]
    lines.append(f"前のいつものセーブの控え：{a.backup}" if a.backup else "前のいつものセーブはありませんでした（控えは作っていません）")
    lines += ["パネルのゲームを、このセーブで起動し直しました。",
              "終わるときは、パネルを閉じるか FCEUX の File → Exit で終了してください（このときセーブされます）"]
    return lines


def log(e: Env, mode: str, extra: dict | None = None) -> None:
    entry = {"at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"), "mode": mode,
             "source": str(e.source), "source_sha256": e.source_sha256, "sav": str(e.sav)} | (extra or {})
    with open(e.env / "launch_log.jsonl", "a", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")


def start(e: Env) -> subprocess.Popen:
    """写しの環境で FCEUX を起動する（Lua なし・通常の速度）。待たない。"""
    # ROM は写しの環境（cwd）の中なので、名前だけで渡す（WI-0115。FCEUX 2.6.6 は日本語を含む絶対パスの ROM を開けない）
    proc = subprocess.Popen([str(e.exe), e.rom.name if e.rom.parent == e.env else str(e.rom)], cwd=str(e.env))
    log(e, "play", {"pid": proc.pid})
    return proc


def describe(e: Env) -> list[str]:
    return [f"続きから遊ぶときは {e.cmd_file} をダブルクリックしてください。",
            "終わるときは FCEUX の File → Exit で終了してください（このときセーブされます）"]
