"""Import の出力の書き込み：排他的な確保・上書きしない置き方・失敗の後の復旧（WI-0065、2026-12-01、BPP-000026）。

設計は output/io/20261130-import-output-race-design.md。bp00_import.run() が呼ぶ。土台は読むだけ。

- 予約のファイル `<out>.lock` を O_CREAT|O_EXCL で作る（OS が保証する排他）。中に、取り込みの ID・プロセス ID・開始の日時・
  作る予定のファイルの名前と SHA-256 を書く。正常に終われば最後に消す
- 一時ファイル（`.partial`）は既にあれば作らない。置くときは上書きしない（Windows は os.rename、それ以外は os.link）。
  どちらも失敗したら止める（os.replace には切り替えない）
- 置いた後に 3 つのファイルを読み直し、予定のハッシュと比べる（ほかの書き手の検出）
- 失敗したら、この実行で作ったファイルのうち、ハッシュが予定と一致するものだけを消す。全部消せたら予約も消す。
  消せないものがあれば予約を残す（次の実行は拒否し、recover() で片付ける）
- recover()：予約を作ったプロセスが動いていないことを確かめ、予約に書いたハッシュと一致するファイルだけを消す。
  3 つがそろって予定どおりなら、完了した取り込みとみなして成果物を残し、予約と一時ファイルだけを消す
"""
from __future__ import annotations

import datetime
import hashlib
import json
import os
import pathlib
import re
import uuid
from typing import Callable

LOCK_VERSION = "bp00-import-lock/1"


class OutputError(Exception):
    def __init__(self, problems: list[str]) -> None:
        super().__init__(f"{len(problems)} 件の問題")
        self.problems = problems


def output_files(out: pathlib.Path) -> tuple[pathlib.Path, pathlib.Path, pathlib.Path]:
    """取り込みが作る 3 つのファイル：出力・土台の控え・記録。"""
    return out, out.with_name(out.stem + ".base-backup.sav"), out.with_name(out.stem + ".import.json")


def partial_of(path: pathlib.Path) -> pathlib.Path:
    return path.with_name(path.name + ".partial")


def lock_of(out: pathlib.Path) -> pathlib.Path:
    """予約のファイル。控え・記録と同じく stem で名前を作る（--out x.sav と x.bin は同じ控え・記録を使うので、予約も同じにする）。"""
    return out.with_name(out.stem + ".import.lock")


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def leftovers(out: pathlib.Path) -> list[pathlib.Path]:
    """出力・控え・記録・その一時ファイル・予約のうち、いまあるもの。"""
    finals = output_files(out)
    return [t for t in finals + tuple(partial_of(t) for t in finals) + (lock_of(out),) if t.exists()]


def describe_lock(out: pathlib.Path) -> str:
    try:
        info = json.loads(lock_of(out).read_text(encoding="utf-8"))
        return f"取り込み {info.get('import_id', '?')}、プロセス {info.get('pid', '?')}、開始 {info.get('started_at', '?')}"
    except (OSError, ValueError):
        return "中身を読めない予約のファイル"


def place_no_overwrite(tmp: pathlib.Path, final: pathlib.Path, use_link: bool | None = None) -> None:
    """tmp を final へ、上書きせずに置く。final が既にあれば FileExistsError。

    Windows の os.rename は置き先があれば必ず失敗する（上書きしない）。POSIX の rename は上書きするので、os.link（置き先があれば失敗）を使う。
    ハードリンクが使えないファイルシステムでは OSError のまま止める（os.replace には切り替えない）。"""
    if use_link is None:
        use_link = os.name != "nt"
    if use_link:
        os.link(tmp, final)
        os.unlink(tmp)
    else:
        os.rename(tmp, final)


def pid_alive(pid: int) -> bool:
    """プロセスが動いているか。分からなければ True（安全側：動いているとみなして片付けない）。"""
    if type(pid) is not int or pid <= 0:
        return True
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        kernel32.GetExitCodeProcess.restype = wintypes.BOOL
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return ctypes.get_last_error() != 87  # ERROR_INVALID_PARAMETER（存在しない）のときだけ「動いていない」
        try:
            code = wintypes.DWORD()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return True
            return code.value == 259  # STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _remove_if_ours(path: pathlib.Path, expected: str | None) -> str | None:
    """path が予定のハッシュと一致するときだけ消す。消せなかった・ほかのファイルだったときは理由を返す。"""
    if not path.exists():
        return None
    try:
        if expected is not None and sha256(path.read_bytes()) != expected:
            return f"{path}（中身が予定と違う。ほかの書き手のファイルとみなして残した）"
        path.unlink()
    except OSError as exc:
        return f"{path}（消せない：{exc}）"
    return None


def write_outputs(out: pathlib.Path, new: bytes, base_now: bytes, report: dict,
                  verify_out: Callable[[pathlib.Path], None] | None = None) -> None:
    """出力・控え・記録を、そろって置くか、1 つも置かないかのどちらかにする。失敗は OutputError か OSError で返す。

    verify_out は、出力の一時ファイルを置く前に呼ぶ検査（例外を出せば止める）。"""
    _, backup, record = output_files(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    import_id = uuid.uuid4().hex
    report["import_id"] = import_id
    report["backup"] = str(backup)
    body = (json.dumps(report, ensure_ascii=False, indent=1) + "\n").encode("utf-8")
    staged = [(backup, base_now), (record, body), (out, new)]
    plan = {"version": LOCK_VERSION, "import_id": import_id, "pid": os.getpid(),
            "started_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
            "files": {final.name: sha256(content) for final, content in staged}}
    lock = lock_of(out)
    # 予約は、別名の一時ファイルに書き終えてから、上書きしない置き方で公開する（空・途中の予約が残らない。公開は排他的）
    staging = lock.with_name(f"{lock.name}.{import_id}.tmp")
    try:
        with open(staging, "xb") as fh:
            fh.write((json.dumps(plan, ensure_ascii=False, indent=1) + "\n").encode("utf-8"))
        place_no_overwrite(staging, lock)
    except FileExistsError:
        staging.unlink(missing_ok=True)
        raise OutputError([f"別の取り込みが同じ出力先を使っています（{describe_lock(out)}）。終わるのを待つか、"
                           f"止まった取り込みなら --recover で片付けてください: {lock}"]) from None
    except BaseException:
        staging.unlink(missing_ok=True)
        raise
    created: list[pathlib.Path] = []
    placed: list[pathlib.Path] = []
    try:
        for final, content in staged:
            tmp = partial_of(final)
            with open(tmp, "xb") as fh:  # 既にあれば FileExistsError（前からあるファイルを上書きしない）
                created.append(tmp)
                fh.write(content)
            if tmp.read_bytes() != content:
                raise OutputError([f"読み戻しが書いた内容と違います: {tmp}"])
        if verify_out is not None:
            verify_out(partial_of(out))
        for final, _ in staged:
            place_no_overwrite(partial_of(final), final)
            created.remove(partial_of(final))
            placed.append(final)
        changed = [final.name for final, content in staged if sha256(final.read_bytes()) != sha256(content)]
        if changed:
            raise OutputError([f"置いた後に中身が変わっています（ほかの書き手がいた可能性）: {', '.join(changed)}"])
    except BaseException as exc:
        left = [m for m in (_remove_if_ours(p, plan["files"].get(p.name) if p in placed else None) for p in placed + created) if m]
        if left:
            raise OutputError([f"書き込みに失敗し、片付けられないファイルがあります（{exc}）。予約 {lock.name} は残しました"
                               f"（--recover で片付けられます）", *left]) from exc
        lock.unlink(missing_ok=True)
        raise
    lock.unlink()


def recover(out: pathlib.Path) -> list[str]:
    """止まった取り込みの跡を片付ける。片付けた内容（または残した理由）を返す。予定と違うファイルは消さない。"""
    lock = lock_of(out)
    if not lock.exists():
        found = leftovers(out)
        if found:
            raise OutputError(["予約のファイルが無いので、どの取り込みの跡か確かめられません。自動では消しません", *map(str, found)])
        return ["片付けるものはありません"]
    try:
        plan = json.loads(lock.read_text(encoding="utf-8"))
        files = dict(plan["files"])
        pid = plan["pid"]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise OutputError([f"予約のファイルを読めません。自動では消しません: {lock}（{exc}）"]) from exc
    names = {f.name for f in output_files(out)}
    if set(files) != names or not all(isinstance(v, str) and re.fullmatch(r"[0-9a-f]{64}", v) for v in files.values()):
        raise OutputError([f"予約に書いたファイルの一覧が、この出力先の 3 つと合いません。自動では消しません: {lock}"])
    if pid_alive(pid):
        raise OutputError([f"予約を作ったプロセス {pid} が動いているか、確かめられません。終わってから実行してください（{describe_lock(out)}）"])
    finals = output_files(out)
    done = []
    complete = all(f.exists() and sha256(f.read_bytes()) == files.get(f.name) for f in finals)
    left = []
    for f in finals:
        part = partial_of(f)
        if part.exists():
            # 一時ファイルは、排他的な予約の下で、既にあれば作らない形（xb）で作る。予約のプロセスは動いていないので、
            # 途中までしか書けていなくても、その取り込みのもの（電源断で途中までの一時ファイルが残るので、ハッシュは見ない）
            msg = _remove_if_ours(part, None)
            (left if msg else done).append(msg or f"一時ファイルを消した: {part.name}")
        if not complete and f.exists():
            msg = _remove_if_ours(f, files[f.name])
            (left if msg else done).append(msg or f"途中の成果物を消した: {f.name}")
    if left:
        raise OutputError(["片付けられないファイルがあります。予約は残しました", *left])
    lock.unlink()
    done.append("3 つのファイルがそろって予定どおりなので、完了した取り込みとして残した" if complete else "取り込みの跡を片付けた（同じ --out で再実行できます）")
    done.append(f"予約を消した: {lock.name}")
    return done
