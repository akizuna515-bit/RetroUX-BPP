"""2026 年参考データ 第 1 版を、人が FCEUX で試遊するための専用の環境で起動する（2026-12-06、WI-0086）。

    PYTHONUTF8=1 python scripts/playtest_ed1.py A            A：開幕前の第 1 版で起動する（scripts/playtest_ed1_A.cmd）
    PYTHONUTF8=1 python scripts/playtest_ed1.py B            B：1 シーズン終了後で起動する（scripts/playtest_ed1_B.cmd）
    PYTHONUTF8=1 python scripts/playtest_ed1.py A --reset    試遊のセーブを元の写しに戻してから起動する（前のセーブは backup/ に退避）
    PYTHONUTF8=1 python scripts/playtest_ed1.py A --check    起動の自己試験（数秒で自動で終わる。人の操作は要らない）
    PYTHONUTF8=1 python scripts/playtest_ed1.py A --info     置き場所とハッシュを出すだけ
    PYTHONUTF8=1 python scripts/playtest_ed1.py A --export   試遊のセーブを BP00・球団表示 JSON に書き出す（scripts/playtest_ed1_export_A.cmd）

決まり:
- 試遊の環境は work/playtest-ed1/A・B だけ。FCEUX の実行ファイル・DLL・設定・ROM を、ここへ写して使う。
  tools/fceux/（実プレイの環境）・原本の ROM・第 1 版の保存資料（work/archive/ref2026-ed1-20261206/、読み取り専用）は読むだけ。
- 試遊の起動では Lua を付けない（自動操作・ターボ無し。速度は FCEUX の通常）。
- 試遊のセーブは work/playtest-ed1/<A|B>/sav/bpbs_prg0.sav。初回は保存資料のセーブの写し。2 回目からは前の続き。
- FCEUX は .sav を「ROM を閉じたとき・FCEUX を終了したとき」に書く。終了はメニューの File → Exit で行う。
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

ROOT = pathlib.Path(__file__).resolve().parents[1]
FCEUX_SRC = ROOT / "tools" / "fceux"
FCEUX_FILES = ("fceux64.exe", "lua5.1.dll", "lua51.dll", "7z_64.dll", "auxlib.lua", "fceux.cfg")
ROM_SRC = ROOT / "work" / "rom" / "pristine" / "bpbs_prg0.nes"
ARCHIVE = ROOT / "work" / "archive" / "ref2026-ed1-20261206" / "saves"
SOURCES = {"A": ARCHIVE / "ref2026_ed1_opening.sav", "B": ARCHIVE / "ed1_season_end.sav"}
LABELS = {"A": "開幕前の第 1 版（全球団 COM）", "B": "1 シーズン終了後（全球団 SKP のまま）"}
PRG0_SHA256 = "d7928460aece064406c404b9dacdd05114eaa79e2b9e742b25b46b826895ff3c"
CHECK_TOUR = "wait 600\npress start 2 120\nshot check_menu\nwait 60\n"


def sha256(p: pathlib.Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def protected() -> dict[str, str]:
    files = list(SOURCES.values()) + [ROM_SRC] + [f for sub in ("sav", "fcs") for f in (FCEUX_SRC / sub).glob("*") if f.is_file()]
    return {str(f.relative_to(ROOT)): sha256(f) for f in files}


def prepare(kind: str, reset: bool, use: pathlib.Path | None = None) -> dict:
    env = ROOT / "work" / "playtest-ed1" / kind
    sav = env / "sav" / "bpbs_prg0.sav"
    src = SOURCES[kind]
    if use is not None:  # Import で作ったセーブなどで遊ぶ：いまの試遊のセーブを退避し、指定のセーブの写しに置き換える
        if not use.is_file() or use.stat().st_size != 32768:
            raise SystemExit(f"32768 バイトの .sav を指定してください: {use}")
        src, reset = use.resolve(), True
    if sha256(ROM_SRC) != PRG0_SHA256:
        raise SystemExit("原本の ROM のハッシュが PRG0 と違います。起動しません")
    if not src.exists():
        raise SystemExit(f"保存資料のセーブがありません: {src}（scripts/archive_ed1.py を先に）")
    for sub in ("sav", "fcs", "snaps", "movies", "cheats", "backup"):
        (env / sub).mkdir(parents=True, exist_ok=True)
    for name in FCEUX_FILES:
        shutil.copy2(FCEUX_SRC / name, env / name)
    rom = env / ROM_SRC.name
    if not rom.exists() or sha256(rom) != PRG0_SHA256:
        shutil.copyfile(ROM_SRC, rom)
    action = "kept"
    if reset and sav.exists():
        dest = env / "backup" / datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
        dest.mkdir(parents=True)
        shutil.copy2(sav, dest / sav.name)
        for f in (env / "fcs").glob("*"):
            shutil.copy2(f, dest / f.name)
            f.unlink()
        sav.unlink()
        action = f"reset（前のセーブは {dest.relative_to(ROOT)}）"
    if not sav.exists():
        shutil.copyfile(src, sav)
        os.chmod(sav, 0o666)  # 保存資料は読み取り専用なので、写しは書けるようにする
        action = action if action != "kept" else "created"
    return {"kind": kind, "label": LABELS[kind], "env": str(env.relative_to(ROOT)), "sav": str(sav.relative_to(ROOT)), "sav_action": action,
            "sav_sha256": sha256(sav), "source": str(src.relative_to(ROOT) if src.is_relative_to(ROOT) else src), "source_sha256": sha256(src), "sav_is_source_copy": sha256(sav) == sha256(src)}


def log(env: pathlib.Path, entry: dict) -> None:
    with open(env / "launch_log.jsonl", "a", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("kind", choices=("A", "B"))
    ap.add_argument("--reset", action="store_true")
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--info", action="store_true")
    ap.add_argument("--export", action="store_true", help="試遊のセーブを BP00 テキストと球団表示 JSON に書き出す（読むだけ）")
    ap.add_argument("--use", type=pathlib.Path, help="この .sav（Import の出力など）の写しを試遊のセーブにして起動する（前のセーブは退避）")
    args = ap.parse_args()
    env = ROOT / "work" / "playtest-ed1" / args.kind
    before = protected()
    if args.info:
        print(json.dumps({"kind": args.kind, "label": LABELS[args.kind], "env": str(env.relative_to(ROOT)), "protected": before}, ensure_ascii=False, indent=1))
        return 0
    info = prepare(args.kind, args.reset, args.use)
    stamp = datetime.datetime.now().astimezone().isoformat(timespec="seconds")
    if args.export:
        out = ROOT / "work" / "playtest-ed1" / "exports" / f"{args.kind}-{datetime.datetime.now().strftime('%Y%m%d-%H%M%S')}"
        p = subprocess.run([sys.executable, "-X", "utf8", str(ROOT / "scripts" / "bp00_export.py"), str(ROOT / info["sav"]), "--all", "--out", str(out)],
                           capture_output=True, text=True, encoding="utf-8")
        res = {"export": True, "exit_code": p.returncode, "out": str(out.relative_to(ROOT)),
               "files": sorted(f.name for f in out.glob("*")) if out.exists() else [], "sav_unchanged": sha256(ROOT / info["sav"]) == info["sav_sha256"],
               "protected_unchanged": before == protected()}
        log(env, {"at": stamp, "mode": "export"} | res)
        print(json.dumps(res, ensure_ascii=False, indent=1))
        if p.returncode:
            print(p.stdout[-2000:], p.stderr[-2000:])
        return p.returncode
    exe, rom = env / "fceux64.exe", env / ROM_SRC.name
    if args.check:
        out = env / "check" / datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
        out.mkdir(parents=True)
        (out / "tour.txt").write_text(CHECK_TOUR, encoding="utf-8", newline="\n")
        e = dict(os.environ, BPB_OUT=str(out), BPB_STATE="boot", BPB_TOUR=str(out / "tour.txt"))
        proc = subprocess.Popen([str(exe), "-lua", str(ROOT / "scripts" / "lua" / "input_tour.lua"), str(rom)], cwd=str(env), env=e)
        start = time.time()
        while proc.poll() is None and time.time() - start < 60:
            time.sleep(0.5)
        if proc.poll() is None:
            proc.terminate()  # 自分が起動した試遊用の FCEUX だけを止める
            proc.wait(10)
        res = {"check": True, "exit_code": proc.returncode, "seconds": round(time.time() - start, 1), "protected_unchanged": before == protected(),
               "screenshot": str((out / "check_menu.png").relative_to(ROOT)) if (out / "check_menu.png").exists() else None} | info
        log(env, {"at": stamp, "mode": "check"} | res)
        print(json.dumps(res, ensure_ascii=False, indent=1))
        return 0 if res["protected_unchanged"] and res["screenshot"] else 1
    subprocess.Popen([str(exe), str(rom)], cwd=str(env))  # Lua なし・通常の速度
    log(env, {"at": stamp, "mode": "play"} | info)
    print(f"試遊用の FCEUX を起動しました：{LABELS[args.kind]}")
    print("終了はメニューの File → Exit（このときにセーブが書かれます）。元に戻すときは playtest_ed1_reset_" + args.kind + ".cmd")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
