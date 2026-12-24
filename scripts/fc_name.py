"""選手名を HSP-BS（FC 版）の表示名にできるかを調べ、候補を作る（WI-0015。名前変換の設計の検証用）。

    python -X utf8 -I scripts/fc_name.py <名前> [<名前> ...]

方針（output/npb-recent/name-conversion-spec.md）:
- 漢字の表記・読み仮名・FC 表示名を別々に持つ。この道具が扱うのは「読み仮名またはカタカナ → FC 表示名の候補」まで。
  漢字 → 読みの変換はしない（読みは例外辞書・利用者の確認から入れる）。
- FC の文字は scripts/hspbs_charset.json（観測した 99 文字。CONFIRMED）を基本にし、表の並びから推定したコード
  （INFERRED。HYPOTHESIS）だけで書ける名前は「要確認」にする。どちらにも無い文字は書けない（置き換えは人が決める）。
- 5 文字を超える名前は、切り詰めた候補を出すが必ず「要確認」にする（FC の初期データに切り詰めの例は無い）。
"""

from __future__ import annotations

import json
import pathlib
import sys
import unicodedata

HERE = pathlib.Path(__file__).resolve().parent
MAX_CHARS = 5

# 観測した文字の並び（8 文字ずつの行）から推定したコード。ゲームで確かめるまでは HYPOTHESIS。
INFERRED_HIRAGANA = {
    0x1D: "へ", 0x2C: "ぱ", 0x2F: "ゃ", 0x33: "ぢ", 0x34: "ぴ", 0x35: "び", 0x42: "ぜ", 0x43: "で",
    0x44: "ぺ", 0x46: "れ", 0x4A: "ぞ", 0x4C: "ぽ", 0x4F: "ー",
}


def load_tables() -> tuple[dict[str, int], dict[str, int], dict[str, int]]:
    """（観測 CONFIRMED、派生 PROBABLE、推定 HYPOTHESIS）の 3 段の文字表。

    派生：観測した文字の ひらがな⇔カタカナ を ±$80 で写したもの。観測した 31 組すべてで「カタカナ＝ひらがな＋$80」
    が成り立った（2026-10-26）。推定：表の並びから位置を当てただけのもの。
    """
    data = json.loads((HERE / "hspbs_charset.json").read_text(encoding="utf-8"))
    observed = {ch: int(code, 16) for code, ch in data["table"].items()}
    derived: dict[str, int] = {}
    for ch, code in observed.items():
        if "ぁ" <= ch <= "ゖ" and code < 0x80:
            twin, twin_code = to_katakana(ch), code + 0x80
        elif "ァ" <= ch <= "ヶ" and code >= 0x80:
            twin, twin_code = chr(ord(ch) - 0x60), code - 0x80
        else:
            continue
        if twin not in observed:
            derived[twin] = twin_code
    inferred: dict[str, int] = {}
    for code, ch in INFERRED_HIRAGANA.items():
        for c, glyph in ((code, ch), (code + 0x80, to_katakana(ch))):
            if glyph not in observed and glyph not in derived:
                inferred[glyph] = c
    return observed, derived, inferred


def to_katakana(text: str) -> str:
    return "".join(chr(ord(c) + 0x60) if "ぁ" <= c <= "ゖ" else c for c in text)


def normalize(name: str) -> str:
    """半角カタカナ・全角英数を揃える（NFKC）。中黒・空白・ピリオドは取り除く。"""
    text = unicodedata.normalize("NFKC", name)
    return "".join(c for c in text if c not in "・. 　")


def classify(name: str) -> str:
    kinds = set()
    for ch in name:
        n = unicodedata.name(ch, "")
        if "CJK UNIFIED" in n:
            kinds.add("kanji")
        elif "HIRAGANA" in n:
            kinds.add("hiragana")
        elif "KATAKANA" in n:
            kinds.add("katakana")
        elif ch.isascii() and ch.isalpha():
            kinds.add("latin")
    return "+".join(sorted(kinds)) or "other"


def candidate(name: str) -> dict:
    """FC 表示名の候補と、人の確認が要る理由。"""
    observed, derived, inferred = load_tables()
    text = normalize(name)
    kind = classify(text)
    flags: list[str] = []
    if "kanji" in kind or "latin" in kind:
        return {"input": name, "normalized": text, "kind": kind, "fc_name": None, "codes": None,
                "status": "needs_reading", "flags": ["漢字または英字を含む：読み仮名（例外辞書か人の入力）が要る"]}
    codes, unknown, guessed, twins = [], [], [], []
    for ch in text:
        if ch in observed:
            codes.append(observed[ch])
        elif ch in derived:
            codes.append(derived[ch])
            twins.append(ch)
        elif ch in inferred:
            codes.append(inferred[ch])
            guessed.append(ch)
        else:
            unknown.append(ch)
    if twins:
        flags.append("派生コードを使う文字：" + "".join(dict.fromkeys(twins)) + "（ひらがな⇔カタカナ ±$80。PROBABLE）")
    if unknown:
        flags.append("FC で書けない文字：" + "".join(dict.fromkeys(unknown)) + "（置き換えを人が決める）")
    if guessed:
        flags.append("推定コードを使う文字：" + "".join(dict.fromkeys(guessed)) + "（ゲームで表示を確かめる）")
    fc = text
    if len(text) > MAX_CHARS:
        fc = text[:MAX_CHARS]
        codes = codes[:MAX_CHARS] if not unknown else codes
        flags.append(f"{len(text)} 文字で 5 文字を超える：切り詰め候補「{fc}」（人が決める）")
    if unknown:
        status = "blocked"
    elif guessed or len(text) > MAX_CHARS:
        status = "review"
    elif twins:
        status = "ok_derived"
    else:
        status = "ok"
    return {"input": name, "normalized": text, "kind": kind, "fc_name": None if unknown else fc,
            "codes": None if unknown else [f"{c:02X}" for c in codes[:MAX_CHARS]], "status": status, "flags": flags}


def main(argv: list[str]) -> int:
    for name in argv:
        print(json.dumps(candidate(name), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
