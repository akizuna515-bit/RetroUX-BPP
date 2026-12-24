"""FCEUX の窓を扱う最小の Win32 の道具（WI-0018）。ctypes だけを使う。

RetroUX_Wiz `src/retroux_wiz/emulator/win32.py`（RXW-000004）から、BPB に要る関数だけを移植した（2026-10-26）。
- 窓は**プロセス ID で**探す（題名で探すと別の FCEUX に触る）。
- 座標は物理ピクセル（Qt の論理座標を渡さない。呼ぶ側が拡大率を掛ける）。
- 動かすのは位置だけ（`SWP_NOSIZE`）。FCEUX の大きさは fceux.cfg の倍率のまま。フォーカスは奪わない（`SWP_NOACTIVATE`）。
- Windows 以外では `available()` が False で、他の関数は空を返す。
"""

from __future__ import annotations

import sys

SWP_NOSIZE = 0x0001
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
SW_MINIMIZE = 6
FCEUX_CLASS = "FCEUXWindowClass"
LUA_CONSOLE_CLASS = "#32770"


def available() -> bool:
    return sys.platform == "win32"


def _user32():
    import ctypes

    return ctypes.windll.user32


def windows_of_pid(pid: int) -> list[tuple[int, str, str]]:
    """そのプロセスが持つ、見えているトップレベルの窓 `(handle, クラス名, 題名)`。"""
    if not available() or not pid:
        return []
    import ctypes
    from ctypes import wintypes

    user32 = _user32()
    found: list[tuple[int, str, str]] = []

    @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def visit(hwnd, _lparam):
        owner = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value == pid and user32.IsWindowVisible(hwnd):
            length = user32.GetWindowTextLengthW(hwnd)
            title = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, title, length + 1)
            cls = ctypes.create_unicode_buffer(256)
            user32.GetClassNameW(hwnd, cls, 256)
            found.append((int(hwnd), cls.value, title.value))
        return True

    user32.EnumWindows(visit, 0)
    return found


def window_rect(handle: int) -> tuple[int, int, int, int] | None:
    """窓の外形（物理座標）`(x, y, w, h)`。取れなければ None。"""
    if not available():
        return None
    import ctypes
    from ctypes import wintypes

    r = wintypes.RECT()
    if not _user32().GetWindowRect(handle, ctypes.byref(r)):
        return None
    return (r.left, r.top, r.right - r.left, r.bottom - r.top)


def visible_rect(handle: int) -> tuple[int, int, int, int] | None:
    """窓の見える枠（DWM の枠。Windows 11 の見えない枠を除く。物理座標）`(x, y, w, h)`。取れなければ None（WI-0104）。"""
    if not available():
        return None
    import ctypes
    from ctypes import wintypes

    r = wintypes.RECT()
    dwm = ctypes.windll.dwmapi
    res = dwm.DwmGetWindowAttribute(wintypes.HWND(handle), 9, ctypes.byref(r), ctypes.sizeof(r))  # DWMWA_EXTENDED_FRAME_BOUNDS
    if res != 0 or r.right <= r.left:
        return None
    return (r.left, r.top, r.right - r.left, r.bottom - r.top)


def move_only(handle: int, x: int, y: int) -> bool:
    """位置だけ変える。大きさ・重なり順・フォーカスは変えない。"""
    if not available():
        return False
    return bool(_user32().SetWindowPos(handle, 0, x, y, 0, 0, SWP_NOSIZE | SWP_NOZORDER | SWP_NOACTIVATE))


def minimize(handle: int) -> bool:
    if not available():
        return False
    return bool(_user32().ShowWindow(handle, SW_MINIMIZE))


def close(handle: int) -> bool:
    """窓に WM_CLOSE を送る（FCEUX ではメニューの File → Exit と同じく、セーブを書いてから終わる。WI-0104）。"""
    if not available():
        return False
    return bool(_user32().PostMessageW(handle, 0x0010, 0, 0))


def processes_by_image(exe) -> list[int]:
    """その実行ファイル（フルパス）で動いているプロセスの ID（WI-0119）。Windows 以外は []。

    FCEUX は実行ファイルのフォルダの sav にセーブを書くので、同じ fceux64.exe のプロセスは同じセーブを使う。
    別のフォルダに写した FCEUX（隔離環境・並列の試験）は数えない。中を見られないプロセス（他の利用者・管理者権限）は数えない。
    """
    if not available():
        return []
    import ctypes
    import os
    from ctypes import wintypes

    def norm(path: str) -> str:   # 8.3 の短い名前・ジャンクション・大文字小文字の違いをそろえる
        return os.path.normcase(os.path.realpath(path))

    want = norm(str(exe))
    want_name = os.path.normcase(os.path.basename(want))
    psapi = ctypes.WinDLL("psapi", use_last_error=True)   # ctypes.windll の共有の関数の型を変えないよう、専用に読む
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    psapi.EnumProcesses.argtypes = [ctypes.POINTER(wintypes.DWORD), wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    psapi.EnumProcesses.restype = wintypes.BOOL
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
    kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel32.CloseHandle.restype = wintypes.BOOL
    size = 4096
    while True:
        pids = (wintypes.DWORD * size)()
        used = wintypes.DWORD()
        if not psapi.EnumProcesses(pids, ctypes.sizeof(pids), ctypes.byref(used)):
            raise OSError("プロセスの一覧を取れません（EnumProcesses）")
        if used.value < ctypes.sizeof(pids):
            break
        size *= 2
    found: list[int] = []
    buf = ctypes.create_unicode_buffer(32768)
    for pid in pids[: used.value // ctypes.sizeof(wintypes.DWORD)]:
        if not pid:
            continue
        handle = kernel32.OpenProcess(0x1000, False, pid)   # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            continue
        try:
            n = wintypes.DWORD(len(buf))
            if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(n)):
                if os.path.normcase(os.path.basename(buf.value)) == want_name and norm(buf.value) == want:
                    found.append(int(pid))
        finally:
            kernel32.CloseHandle(handle)
    return found


def close_process_windows(pid: int) -> bool:
    """そのプロセスの FCEUX の窓に WM_CLOSE を送る（File → Exit と同じく、セーブを書いてから終わる）。送れたら True。"""
    sent = False
    for h, cls, _ in windows_of_pid(pid):
        if cls == FCEUX_CLASS:
            sent = close(h) or sent
    return sent
