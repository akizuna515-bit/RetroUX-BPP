"""初回設定の確認と配置（WI-0115、2026-12-20）。画面（setup_dialog.py）から使う。Qt を使わない。

- 確かめるもの：tools/fceux の FCEUX 2.6.6 win64（必須の 5 ファイルが公式 ZIP と同じ SHA-256）と、
  work/rom/pristine/bpbs_prg0.nes（PRG0 版の SHA-256）。どちらも以前の setup.ps1 と同じ基準
- FCEUX の指定：公式の ZIP（fceux-2.6.6-win64.zip）か、展開済みの fceux64.exe。写すのは、公式 ZIP の一覧
  （fceux_266_win64.json）にあって SHA-256 が合うファイルだけ。セーブ（sav・fcs）や fceux.cfg などの個人の設定は写さない。
  ZIP の中の名前は、一覧の名前と照らして使うので、ZIP の中の「../」などで tools/fceux の外に書くことはない
- ROM の指定：名前は自由。PRG0 版の SHA-256 と合えば bpbs_prg0.nes の名前で写す。元のファイルは読むだけ
- 書くときは、隣に一時ファイルを書いてから置き換える（途中で失敗しても、前のファイルが壊れた中途半端な状態にしない）。
  セーブ・ステート・設定は消さない・上書きしない
"""
from __future__ import annotations

import hashlib
import json
import os
import pathlib
import stat
import zipfile
from dataclasses import dataclass

ROOT = pathlib.Path(__file__).resolve().parents[2]
FCEUX_REL = pathlib.PurePosixPath("tools/fceux")
ROM_REL = pathlib.PurePosixPath("work/rom/pristine/bpbs_prg0.nes")
REQUIRED = ("fceux64.exe", "lua5.1.dll", "lua51.dll", "7z_64.dll", "auxlib.lua")   # bpb_session.FCEUX_FILES と同じ
PRG0_SHA256 = "d7928460aece064406c404b9dacdd05114eaa79e2b9e742b25b46b826895ff3c"     # play.PRG0_SHA256 と同じ
FCEUX_DOWNLOAD_URL = "https://github.com/TASEmulators/fceux/releases/tag/v2.6.6"
MAX_ROM_BYTES = 4 * 1024 * 1024
MAX_FCEUX_BYTES = 64 * 1024 * 1024      # 公式 ZIP の中身は合わせて約 9 MB
RUNTIME_MANIFEST = "runtime/python/RUNTIME-MANIFEST.txt"
_MANIFEST = json.loads((pathlib.Path(__file__).with_name("fceux_266_win64.json")).read_text(encoding="utf-8"))
FCEUX_FILES: dict[str, str] = _MANIFEST["files"]          # 相対パス（/ 区切り）→ SHA-256
_LOWER = {k.lower(): k for k in FCEUX_FILES}


class SetupError(Exception):
    """利用者に見せる理由（日本語）を持つ失敗。"""


@dataclass(frozen=True)
class Status:
    ok: bool
    detail: str


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def fceux_status(root: pathlib.Path = ROOT) -> Status:
    base = root / FCEUX_REL
    missing = [n for n in REQUIRED if not (base / n).is_file()]
    if missing:
        return Status(False, "未設定" if len(missing) == len(REQUIRED) else f"足りないファイルがあります（{'、'.join(missing)}）")
    bad = [n for n in REQUIRED if sha256((base / n).read_bytes()) != FCEUX_FILES[n]]
    if bad:
        return Status(False, f"FCEUX 2.6.6 win64 のファイルと違います（{'、'.join(bad)}）")
    return Status(True, "設定済み（FCEUX 2.6.6 win64）")


def rom_status(root: pathlib.Path = ROOT) -> Status:
    rom = root / ROM_REL
    if not rom.is_file():
        return Status(False, "未設定")
    if rom.stat().st_size > MAX_ROM_BYTES or sha256(rom.read_bytes()) != PRG0_SHA256:
        return Status(False, "置いてある ROM が、対応する ROM（PRG0 版）と違います")
    return Status(True, "設定済み（PRG0 版）")


def _safe_member(name: str) -> str | None:
    """ZIP の中の名前を / 区切りの相対パスにする。絶対パス・ドライブ・「..」を含むものは None（使わない）。"""
    n = name.replace("\\", "/")
    parts = n.split("/")
    if n.startswith("/") or ":" in n or any(p in ("..",) for p in parts):
        return None
    return n


def _fceux_from_zip(path: pathlib.Path) -> dict[str, bytes]:
    try:
        z = zipfile.ZipFile(path)
    except (zipfile.BadZipFile, OSError) as exc:
        raise SetupError(f"ZIP として読めません（{exc}）") from exc
    with z:
        infos = [i for i in z.infolist() if not i.is_dir()]
        names = {i.filename: _safe_member(i.filename) for i in infos}
        exe = [i for i in infos if names[i.filename] and names[i.filename].lower().rsplit("/", 1)[-1] == "fceux64.exe"]
        if not exe:
            others = [n for n in names.values() if n and n.lower().rsplit("/", 1)[-1] in ("fceux.exe", "qfceux.exe")]
            if others:
                raise SetupError("この ZIP には fceux64.exe がありません。32 ビット版か QtSDL 版の FCEUX です。"
                                 "「fceux-2.6.6-win64.zip」（64 ビット版）を指定してください")
            raise SetupError("この ZIP には fceux64.exe がありません。FCEUX の ZIP（fceux-2.6.6-win64.zip）を指定してください")
        if len(exe) > 1:
            raise SetupError("この ZIP には fceux64.exe が複数あります。fceux-2.6.6-win64.zip をそのまま指定してください")
        prefix = names[exe[0].filename][: -len("fceux64.exe")]
        if sum(i.file_size for i in infos if (names[i.filename] or "").startswith(prefix)) > MAX_FCEUX_BYTES:
            raise SetupError("ZIP の中身が大きすぎます。FCEUX の ZIP（fceux-2.6.6-win64.zip）を指定してください")
        out: dict[str, bytes] = {}
        for i in infos:
            n = names[i.filename]
            if not n or not n.startswith(prefix):
                continue
            rel = _LOWER.get(n[len(prefix):].lower())
            if rel is None:
                continue
            data = z.read(i)
            if sha256(data) == FCEUX_FILES[rel]:
                out[rel] = data
        return out


def _fceux_from_exe(path: pathlib.Path) -> dict[str, bytes]:
    if path.name.lower() != "fceux64.exe":
        raise SetupError(f"「{path.name}」は fceux64.exe ではありません。FCEUX 2.6.6 の 64 ビット版の fceux64.exe を指定してください"
                         "（fceux.exe は 32 ビット版か QtSDL 版です）")
    base = path.parent
    out: dict[str, bytes] = {}
    for rel, digest in FCEUX_FILES.items():
        p = base / rel
        if p.is_file() and p.stat().st_size <= MAX_FCEUX_BYTES:
            data = p.read_bytes()
            if sha256(data) == digest:
                out[rel] = data
    return out


def read_fceux(path: pathlib.Path) -> dict[str, bytes]:
    """指定された ZIP か fceux64.exe から、写す FCEUX のファイル（相対パス → 中身）を読む。合わなければ SetupError。"""
    if not path.is_file():
        raise SetupError(f"ファイルが見つかりません（{path}）")
    files = _fceux_from_zip(path) if path.suffix.lower() == ".zip" else _fceux_from_exe(path)
    if "fceux64.exe" not in files:
        raise SetupError("fceux64.exe が FCEUX 2.6.6 の 64 ビット版（win64）のものと違います。別の版か QtSDL 版の可能性があります。"
                         "「fceux-2.6.6-win64.zip」を指定してください")
    missing = [n for n in REQUIRED if n not in files]
    if missing:
        raise SetupError(f"FCEUX の動作に要るファイルが足りないか、2.6.6 win64 のものと違います（{'、'.join(missing)}）。"
                         "fceux-2.6.6-win64.zip を指定するか、ZIP の中身をすべて展開したフォルダの fceux64.exe を指定してください")
    return files


def read_rom(path: pathlib.Path) -> bytes:
    """指定された ROM を読む。PRG0 版でなければ SetupError。"""
    if not path.is_file():
        raise SetupError(f"ファイルが見つかりません（{path}）")
    if path.stat().st_size > MAX_ROM_BYTES:
        raise SetupError("ファミコンの ROM としては大きすぎます。ベストプレープロ野球スペシャルの ROM（.nes）を指定してください")
    data = path.read_bytes()
    if not data.startswith(b"NES\x1a"):
        raise SetupError("ファミコンの ROM（iNES 形式の .nes）ではありません。ZIP に入っている場合は、展開してから .nes を指定してください")
    if sha256(data) != PRG0_SHA256:
        raise SetupError("対応していない ROM です。RetroUX-BPP は「ベストプレープロ野球スペシャル」の PRG0 版だけに対応しています"
                         "（別の版・別のゲーム・改変した ROM は使えません）")
    return data


def _write_atomic(dst: pathlib.Path, data: bytes) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(dst.name + ".setup-tmp")
    tmp.write_bytes(data)
    if dst.exists() and not os.access(dst, os.W_OK):
        os.chmod(dst, stat.S_IWRITE | stat.S_IREAD)
    os.replace(tmp, dst)


def install_fceux(files: dict[str, bytes], root: pathlib.Path = ROOT) -> int:
    """tools/fceux に写す。中身が同じファイルは書かない。ほかのファイル（sav・fcs・fceux.cfg など）には触れない。書いた数を返す。"""
    base = root / FCEUX_REL
    written = 0
    for rel in sorted(files, key=lambda r: (r == "fceux64.exe", r)):   # 本体の exe は最後（途中で止まったら「未設定」に見える）
        dst = base / rel
        if dst.is_file() and sha256(dst.read_bytes()) == FCEUX_FILES[rel]:
            continue
        _write_atomic(dst, files[rel])
        written += 1
    return written


def install_rom(data: bytes, root: pathlib.Path = ROOT) -> None:
    if sha256(data) != PRG0_SHA256:
        raise SetupError("対応していない ROM です")
    _write_atomic(root / ROM_REL, data)


def location_problem(root: pathlib.Path = ROOT) -> str | None:
    """RetroUX-BPP のフォルダの場所が、FCEUX でセーブを書けない場所なら、その理由（日本語）。問題が無ければ None。

    FCEUX 2.6.6 win64 は、自分のフォルダの場所に日本語などの ASCII でない文字があると、終了の時に電池のセーブ（sav）を
    書かない（2026-12-20 の実測：「…\\ポータブル3\\…」ではセーブが作られず、「…\\portable space2\\…」では作られた）。
    遊んだ結果が消えるので、起動の前に止める。空白は問題ない。"""
    text = str(root.resolve())
    if text.isascii():
        return None
    bad = "".join(sorted({c for c in text if not c.isascii()}))[:10]
    return (f"RetroUX-BPP のフォルダの場所に、半角英数字でない文字（{bad}）が含まれています。\n{text}\n\n"
            "このような場所では、FCEUX 2.6.6 がゲームのセーブを書けず、遊んだ結果が消えてしまいます。\n"
            "RetroUX-BPP を閉じてから、フォルダごと C:\\RetroUX-BPP のような、半角英数字だけの場所へ移して起動してください"
            "（空白は使えます。設定のやり直しはいりません）。")


def runtime_leftovers(root: pathlib.Path = ROOT) -> list[str]:
    """同梱の Python のフォルダにある、配布物の一覧（RUNTIME-MANIFEST.txt）に無いファイル。上書きの更新で残った古い部品を見つける。"""
    manifest = root / RUNTIME_MANIFEST
    if not manifest.is_file():
        return []
    known = {line.split("  ", 1)[1].strip() for line in manifest.read_text(encoding="utf-8").splitlines() if "  " in line}
    base = manifest.parent
    return sorted(p.relative_to(base).as_posix() for p in base.rglob("*")
                  if p.is_file() and p.name != manifest.name and "__pycache__" not in p.parts
                  and p.relative_to(base).as_posix() not in known)
