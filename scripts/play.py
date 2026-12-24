"""実プレイ用に、このプロジェクトの FCEUX で HSP-BS を起動する。

    PYTHONUTF8=1 python scripts/play.py        （scripts/play.cmd をダブルクリックでも同じ）

- FCEUX は tools/fceux/（RetroUX_Wiz の 2.6.6 win64 を 2026-10-26 に複製。docs/tool-manifest.md）。
- ROM は work/rom/pristine/bpbs_prg0.nes（読み取り専用）をそのまま読む。
- バッテリーセーブは tools/fceux/sav/bpbs_prg0.sav、ステートは tools/fceux/fcs/bpbs_prg0.fc0〜9。
  FCEUX は .sav を「ROM を閉じたとき・FCEUX を終了したとき」に書く。終了はメニューの File → Exit で行う。
- 起動の前に、いまの .sav とステートを work/saves/<日時>/ に退避する（世代は消さない）。
- 解析（scripts/sandbox.py）はこのセーブを直接使わず、退避した複製を --sav で渡して使う。
"""

from __future__ import annotations

import datetime
import hashlib
import json
import pathlib
import shutil
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
FCEUX = ROOT / "tools" / "fceux"
ROM = ROOT / "work" / "rom" / "pristine" / "bpbs_prg0.nes"
SAVES = ROOT / "work" / "saves"
PRG0_SHA256 = "d7928460aece064406c404b9dacdd05114eaa79e2b9e742b25b46b826895ff3c"


def new_backup_dir(now: datetime.datetime, root: pathlib.Path | None = None) -> pathlib.Path:
    """控えのフォルダ（<日時>、同じ秒に 2 回目なら <日時>-2 …）を作って返す。前の控えは上書きしない。
    インポートの「このセーブで遊ぶ」は、差し替える前の控えと、起動のときの控えを同じ秒に取る（WI-0116 の実機の指摘：
    同じ名前で mkdir が FileExistsError になり、FCEUX を起動する前にセッションが落ちていた）。"""
    base = (root or SAVES) / now.strftime("%Y%m%d-%H%M%S")
    base.parent.mkdir(parents=True, exist_ok=True)
    dest, n = base, 1
    while True:
        try:
            dest.mkdir()
            return dest
        except FileExistsError:
            n += 1
            dest = base.with_name(f"{base.name}-{n}")


def backup() -> pathlib.Path | None:
    files = [FCEUX / "sav" / f"{ROM.stem}.sav"]
    files += sorted((FCEUX / "fcs").glob(f"{ROM.stem}.fc*"))
    files = [f for f in files if f.is_file()]
    if not files:
        return None
    dest = new_backup_dir(datetime.datetime.now())
    manifest = {}
    for f in files:
        shutil.copy2(f, dest / f.name)
        manifest[f.name] = hashlib.sha256(f.read_bytes()).hexdigest()
    (dest / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8", newline="")
    return dest


def main() -> int:
    exe = FCEUX / "fceux64.exe"
    if not exe.is_file():
        print(f"FCEUX が見つかりません（{exe}）", file=sys.stderr)
        return 2
    if hashlib.sha256(ROM.read_bytes()).hexdigest() != PRG0_SHA256:
        print(f"ROM の版が違います。PRG0 の ROM を使ってください（{ROM}）", file=sys.stderr)
        return 2
    dest = backup()
    if dest:
        print(f"セーブの控え：{dest}")
    subprocess.Popen([str(exe), str(ROM)], cwd=str(FCEUX))
    print("ゲームを起動しました。終わるときは File → Exit（ここでセーブされます）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
