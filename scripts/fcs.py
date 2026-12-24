"""FCEUX のセーブステート（.fc0〜.fc9、パス指定の .fcs）を読み取り専用で解く（WI-0002 / WI-0005）。

    python -X utf8 -I scripts/fcs.py <state> [--dump-dir <出力フォルダ>]

形式（FCEUX 2.6.6 の state.cpp と、実ファイルの観測による）:
- 先頭 16 バイト: "FCSX"、展開後の総サイズ(4, LE)、版(4, LE)、圧縮後サイズ(4, LE)。
  圧縮後サイズが 0xFFFFFFFF なら無圧縮（Lua の savestate.create(パス) で作ったもの）、それ以外は zlib。
- 本体は「セクション（種別 1 バイト＋長さ 4 バイト LE）」の並び。各セクションの中は
  「チャンク（名前 4 バイト＋長さ 4 バイト LE＋データ）」の並び。
- HSP-BS（MMC1、SXROM 32KB WRAM）では WRAM チャンクが 32768 バイトで、.sav と同じ並び
  （WRAM バンク 0〜3 を順に連結）。CPU RAM は "RAM" チャンク（2048 バイト）、MMC1 のレジスタは "DREG"（4 バイト）。

--dump-dir を付けると、各チャンクを <名前>.bin として書き出し、chunks.json に一覧を残す。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import pathlib
import struct
import zlib

HEADER = 16


def load(path: pathlib.Path) -> tuple[dict, bytes]:
    raw = path.read_bytes()
    if raw[:4] != b"FCSX":
        raise SystemExit(f"FCSX ではありません: {path}")
    total, version, comp = struct.unpack_from("<III", raw, 4)
    body = raw[HEADER:] if comp == 0xFFFFFFFF else zlib.decompress(raw[HEADER:])
    header = {"total": total, "version": version, "compressed_size": comp,
              "compressed": comp != 0xFFFFFFFF, "body_size": len(body)}
    if len(body) != total:
        header["warning"] = f"展開後の長さ {len(body)} がヘッダの総サイズ {total} と違う"
    return header, body


def chunks(body: bytes) -> list[dict]:
    out = []
    pos = 0
    while pos + 5 <= len(body):
        sec_type = body[pos]
        sec_len = struct.unpack_from("<I", body, pos + 1)[0]
        sec_start, sec_end = pos + 5, pos + 5 + sec_len
        if sec_end > len(body):
            out.append({"section": sec_type, "error": "section overruns body", "offset": pos})
            break
        p = sec_start
        while p + 8 <= sec_end:
            name = body[p:p + 4].rstrip(b"\x00").decode("latin-1")
            size = struct.unpack_from("<I", body, p + 4)[0]
            out.append({"section": sec_type, "name": name, "offset": p + 8, "size": size})
            p += 8 + size
        pos = sec_end
    return out


def get(body: bytes, entries: list[dict], name: str) -> bytes:
    for e in entries:
        if e.get("name") == name:
            return body[e["offset"]:e["offset"] + e["size"]]
    raise KeyError(name)


def identity(path: pathlib.Path) -> dict:
    """ステートの状態ハッシュ（WI-0020）。比べるための値だけを返す。読めないときは例外を出す。

    - frame：FRAM チャンク（フレーム番号。実プレイのステート 5 個でログのフレームと一致、2026-10-26）
    - state_hash：FRAM・RAM・WRAM を順に連結した SHA-256。同じフレームでも中身が違えば変わる。ファイルの圧縮の違いに左右されない
    - wram_sha256：WRAM（32768 バイト）の SHA-256。.sav の SHA-256 と同じものを比べられる（ペナントの進行の同一性）
    """
    raw = path.read_bytes()
    _, body = load(path)
    entries = chunks(body)
    fram, ram, wram = get(body, entries, "FRAM"), get(body, entries, "RAM"), get(body, entries, "WRAM")
    return {"file_sha256": hashlib.sha256(raw).hexdigest(), "frame": struct.unpack("<I", fram)[0],
            "state_hash": hashlib.sha256(fram + ram + wram).hexdigest(), "wram_sha256": hashlib.sha256(wram).hexdigest()}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("state", type=pathlib.Path)
    ap.add_argument("--dump-dir", type=pathlib.Path)
    args = ap.parse_args()
    header, body = load(args.state)
    entries = chunks(body)
    for e in entries:
        if "name" in e:
            e["sha256"] = hashlib.sha256(body[e["offset"]:e["offset"] + e["size"]]).hexdigest()
    result = {"file": str(args.state), "header": header, "chunks": entries}
    if args.dump_dir:
        args.dump_dir.mkdir(parents=True, exist_ok=True)
        for e in entries:
            if "name" in e:
                safe = "".join(c if c.isalnum() else "_" for c in e["name"]) or "noname"
                (args.dump_dir / f"s{e['section']:02d}_{safe}.bin").write_bytes(body[e["offset"]:e["offset"] + e["size"]])
        (args.dump_dir / "chunks.json").write_text(json.dumps(result, indent=2), encoding="utf-8", newline="")
    print(json.dumps(result, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
