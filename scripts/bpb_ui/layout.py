"""画面の割り付けの計算（Qt に依存しない。WI-0018、配置は WI-0104 で改めた）。

左上に FCEUX（外部の窓）、その右に上端から下端までのサイドパネル、FCEUX の下にログを置く。座標はすべて論理ピクセル。
- FCEUX の大きさは FCEUX 自身の倍率で決まるので、ここでは受け取った大きさを動かさず、残りを右と下に割り付ける。
  受け取る大きさは「見える枠」（Windows 11 の見えない枠を除いた DWM の枠）。見えない枠の分は呼ぶ側（Win32 を扱うところ）で足し引きする。
- ログは FCEUX の真下で、幅は FCEUX と同じ。ログを隠したときは何も置かない（サイドパネルは初めから下端まで使う）。
- NES の画面の縦横比は FCEUX が保つ（この計算では FCEUX の大きさを変えないことで保つ）。
RetroUX_Wiz `ui/layout.py`（Qt に依存しない compute の型）を参考に、BPB の配置に書き直した。
配置は WI-0103 の実機の確認（1920×1080・拡大率 150% 相当）で依頼者が決めたもの（docs/20-decision-log.md の 2026-12-15）。
"""

from __future__ import annotations

from dataclasses import dataclass

GAP = 6
PANEL_MIN_W = 320
LOG_MIN_H = 120
# FCEUX を 2 倍で表示したときの窓の見える枠（枠・タイトル・メニューを含む）。FCEUX は DPI に対応していないので、論理の大きさは拡大率によらない。
# 採取：2026-12-15、1920×1200・拡大率 150% の実機で DWM の枠を測った値（物理 770×750 ÷ 1.5）。実物が測れるまでの仮の値として使う
DEFAULT_FCEUX = (513, 500)


@dataclass(frozen=True)
class Rect:
    x: int
    y: int
    w: int
    h: int

    @property
    def right(self) -> int:
        return self.x + self.w

    @property
    def bottom(self) -> int:
        return self.y + self.h


@dataclass(frozen=True)
class Layout:
    fceux: Rect
    panel: Rect
    log: Rect
    warnings: tuple[str, ...]


def compute(area: Rect, fceux_size: tuple[int, int] | None = None, log_visible: bool = False) -> Layout:
    """作業領域 `area` に 3 つの領域を割り付ける。FCEUX の大きさは変えない。ログの警告はログを出すときだけ出す。"""
    fw, fh = fceux_size or DEFAULT_FCEUX
    warnings: list[str] = []
    fceux = Rect(area.x, area.y, fw, fh)
    panel_x = fceux.right + GAP
    panel_w = area.right - panel_x
    if panel_w < PANEL_MIN_W:
        warnings.append(f"画面が狭いため、右の表示が切れています。FCEUX の表示倍率（Options → Video）を下げてください（幅 {panel_w}、最小 {PANEL_MIN_W}）")
        panel_w = max(panel_w, 0)
    panel = Rect(panel_x, area.y, panel_w, area.h)
    log_y = fceux.bottom + GAP
    log_h = area.bottom - log_y
    if log_visible and log_h < LOG_MIN_H:
        warnings.append(f"画面が狭いため、ログが切れています。FCEUX の表示倍率（Options → Video）を下げてください（ログの高さ {log_h}、最小 {LOG_MIN_H}）")
    log = Rect(area.x, log_y, fw, max(log_h, 0))
    return Layout(fceux, panel, log, tuple(warnings))


def to_physical(rect: Rect, ratio: float) -> Rect:
    """Win32 に渡す物理座標へ直す（変換は Win32 を呼ぶところだけで行う）。"""
    return Rect(round(rect.x * ratio), round(rect.y * ratio), round(rect.w * ratio), round(rect.h * ratio))


def to_logical(size: tuple[int, int], ratio: float) -> tuple[int, int]:
    return (round(size[0] / ratio), round(size[1] / ratio))
