"""球速の補正値（現代の球速と FC 版の内部の球速の差）の共通の設定と変換（WI-0094、2026-12-07）。

補正値はここだけで決める（生成・Import／Export・Lua の表示が同じ値を使う。ほかの場所に数字を書かない）。
- 既定の補正値 DEFAULT_OFFSET＝0km/h（2026 年参考データの標準。依頼者の決定 2026-12-07、BPP-000092 への回答 §1）。
  実測の直球平均をそのまま内部の球速にしたとき、現代の NPB の成績に最も近い（output/ref2026/20261207-velocity-offset-eval.md）。
  8km/h は、歴史的な球速の水準（ROM 初期データ平均 139.7 と現代の実測の差）に合わせる参考の設定（利用者が 0〜20 で選べる）。
- 補正値の変更は、表示と、これからの換算（Import／Export・生成）だけを変える。既存のセーブの内部の能力値を作り直すのは、
  生成（work/research/velocity-offset/velocity_offsets.py 等）をやり直す別の操作で、補正値の設定の変更では起きない。
- 利用者の設定は work/settings/velocity.json（{"offset": 8}）。無ければ既定。GUI（ターボ進行パネル・Import／Export）から変える。
- 設定を変えても、既存のセーブの内部の能力値は変えない（変わるのは、これから行う生成・Import／Export の換算と表示だけ）。

    PYTHONUTF8=1 python scripts/velocity_param.py               いまの補正値を出す
    PYTHONUTF8=1 python scripts/velocity_param.py --set 6       補正値を 6 にする

換算（offset＝補正値）:
- 実測 → 内部：実測 − offset を 2km/h 刻みの最も近い値（ちょうど中間は速い側）、120〜158 で止める（r2 の生成と同じ丸め）
- 内部 → 現代表示・現代形式の書き出し：内部 ＋ offset
- 現代形式の取り込み → 内部：現代 − offset（120〜158 の 2 刻みでなければ問題として返す）
"""
from __future__ import annotations

import argparse
import datetime
import json
import math
import os
import pathlib

ROOT = pathlib.Path(__file__).resolve().parents[1]
SETTINGS = ROOT / "work" / "settings" / "velocity.json"
DEFAULT_OFFSET = 0
OFFSET_MIN, OFFSET_MAX = 0, 20  # 内部の範囲 120〜158 に足して 3 桁（120〜178）に収まり、表示の処理（$8347 は 0〜255）でも問題ない範囲
INTERNAL_MIN, INTERNAL_MAX, STEP = 120, 158, 2  # FC 版の能力の球速（取扱説明書の値域、セーブの byte＝(km/h−120)/2、0〜19）


class VelocityParamError(ValueError):
    pass


def validate_offset(offset: int) -> int:
    if not isinstance(offset, int) or isinstance(offset, bool) or not OFFSET_MIN <= offset <= OFFSET_MAX:
        raise VelocityParamError(f"球速の補正は {OFFSET_MIN}〜{OFFSET_MAX} km/h で選んでください（{offset!r}）")
    return offset


def load_offset(path: pathlib.Path = SETTINGS) -> int:
    """利用者の設定の補正値。ファイルが無いときは既定。壊れているときは例外（黙って既定に戻さない）。"""
    if not path.exists():
        return DEFAULT_OFFSET
    try:
        return validate_offset(json.loads(path.read_text(encoding="utf-8"))["offset"])
    except (ValueError, KeyError, TypeError) as exc:
        raise VelocityParamError(f"球速の補正の設定を読めません（{path}：{exc}）") from exc


def save_offset(offset: int, path: pathlib.Path = SETTINGS) -> None:
    validate_offset(offset)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"offset": offset, "updated_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds")},
                              ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    os.replace(tmp, path)


def real_to_internal(real_kmh: float, offset: int) -> tuple[int, bool]:
    """実測 → 内部。戻り値は（内部の km/h、上限・下限で止めたか）。"""
    validate_offset(offset)
    n = math.floor((real_kmh - offset - INTERNAL_MIN) / STEP + 0.5)
    c = max(0, min((INTERNAL_MAX - INTERNAL_MIN) // STEP, n))
    return INTERNAL_MIN + STEP * c, c != n


def internal_to_modern(internal_kmh: int, offset: int) -> int:
    validate_offset(offset)
    if not (INTERNAL_MIN <= internal_kmh <= INTERNAL_MAX and internal_kmh % STEP == 0):
        raise VelocityParamError(f"ゲーム内の球速 {internal_kmh} が範囲（{INTERNAL_MIN}〜{INTERNAL_MAX} km/h）の外です")
    return internal_kmh + offset


def modern_to_internal(modern_kmh: int, offset: int) -> int:
    """現代の球速 → 内部。ちょうど内部の値（120〜158 の 2 刻み）にならなければ例外（勝手に丸めない）。"""
    validate_offset(offset)
    v = modern_kmh - offset
    if not INTERNAL_MIN <= v <= INTERNAL_MAX:
        raise VelocityParamError(_out_of_range(modern_kmh, offset))
    if (v - INTERNAL_MIN) % STEP:
        raise VelocityParamError(f"球速 {modern_kmh} は補正 {offset} km/h ではゲームの {STEP} km/h 刻みに合いません")
    return v


def _out_of_range(modern_kmh: int, offset: int) -> str:
    return f"球速 {modern_kmh} は補正 {offset} km/h ではゲームの範囲（{INTERNAL_MIN}〜{INTERNAL_MAX} km/h）を超えます"


def modern_to_internal_rounded(modern_kmh: int, offset: int) -> tuple[int, bool]:
    """現代の球速 → 内部（現代球速形式の取り込み。依頼者の決定 2026-12-07）。
    現代 − 補正値が 120〜158 の外なら例外（端に寄せない）。範囲内で 2 刻みでなければ、最も近い値へ丸める（中間は速い側。
    実測からの生成 real_to_internal と同じ丸め）。戻り値は（内部の km/h、丸めたか）。例：現代 147・補正値 8 → 139 → 140。"""
    validate_offset(offset)
    v = modern_kmh - offset
    if not INTERNAL_MIN <= v <= INTERNAL_MAX:
        raise VelocityParamError(_out_of_range(modern_kmh, offset))
    internal = INTERNAL_MIN + STEP * math.floor((v - INTERNAL_MIN) / STEP + 0.5)
    return internal, internal != v


def modern_range(offset: int) -> tuple[int, int]:
    return INTERNAL_MIN + validate_offset(offset), INTERNAL_MAX + offset


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--set", type=int)
    args = ap.parse_args()
    if args.set is not None:
        save_offset(args.set)
    off = load_offset()
    lo, hi = modern_range(off)
    print(json.dumps({"offset": off, "default": DEFAULT_OFFSET, "settings": str(SETTINGS.relative_to(ROOT)), "settings_exists": SETTINGS.exists(),
                      "modern_range": [lo, hi], "internal_range": [INTERNAL_MIN, INTERNAL_MAX]}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
