"""UI の BP00（ベストプレープロ野球'00 形式）テキストと球団表示 JSON の入出力（WI-0089）。Qt に依存しない（試験しやすくするため）。

- 書き出しの中身は scripts/bp00_export.py の build_all() と team_display（CLI の `bp00_export.py --all` と同じバイト列）。
  CLI と違うのは、置き方だけ：一時フォルダに全部書き、元のセーブが変わっていないことを確かめてから出力先の名前に変える
  （途中までの出力を残さない。既存のファイルは上書きしない。新しいフォルダか空のフォルダだけ。bpp_export.export() と同じ決まり）
- 書く前に、できたテキストを bp00_import.parse() で読み直し、Import で読める形であることを確かめる。書式の検査（report）か
  読み直しのどちらかが通らなければ、何も書かない
- 「両方」（BP00＋成績・能力の CSV・JSON）のときは、CSV・JSON を出力先の tables/ に bpp_export.export() で書く（同じ一時フォルダの中）
- Import の後の確認：取り込んだテキストと、取り込んだセーブを書き出したテキストの選手・監督の行を比べる（compare_texts）
- 変換の要点：BP00 → FC で落ちる・変わる項目を、取り込む前のテキストから数える（conversion_notes）
- 球速の形式（WI-0094）：既定は現代球速形式（内部＋補正値）。内部球速形式も選べる。補正値は呼ぶ側が渡す（省くと
  velocity_param の設定）。先頭にメタデータの行を書く（bp00_velocity.render）。現代球速表示の ON／OFF は読まない
"""
from __future__ import annotations

import hashlib
import json
import pathlib
import shutil
import sys
import uuid
from dataclasses import dataclass, field

HERE = pathlib.Path(__file__).resolve().parent
SCRIPTS = HERE.parent
ROOT = SCRIPTS.parent
sys.path.insert(0, str(SCRIPTS))
import bp00_export  # noqa: E402
import bp00_import  # noqa: E402
import bp00_velocity  # noqa: E402
import bpp_export  # noqa: E402
import hspbs  # noqa: E402
import team_display  # noqa: E402
import velocity_param  # noqa: E402

from bpb_ui.export_job import JobResult, missing_save_lines  # noqa: E402

KIND_LABELS = {"bp00": "選手データ（BP00 テキスト）＋球団設定", "both": "選手データ＋球団設定＋成績表（CSV）", "tables": "成績表（CSV）だけ"}
SPEED_TEXT = {"modern": "現代の球速", "internal": "ゲーム内の球速"}   # 画面に出す球速の書き方の名前
LABEL = "all"
TABLES_DIR = "tables"
SHOW_DIFFS = 20


class Bp00JobError(Exception):
    pass


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def build_files(save: pathlib.Path, speed_format: str = "modern", offset: int | None = None) -> tuple[dict[str, bytes], dict]:
    """セーブから 4 つのファイル（BP00・球団表示 JSON・sidecar・report）のバイト列を作る。書かない。

    BP00 は speed_format（modern／internal）と offset（省くと velocity_param の設定）で決まる。"""
    offset = velocity_param.load_offset() if offset is None else velocity_param.validate_offset(offset)
    before = sha256_bytes(save.read_bytes())
    wram, info = hspbs.load_wram(save)
    if info["sha256"] != before:
        raise bpp_export.SourceChangedError(f"元のセーブが読んでいる間に変わりました（{before} → {info['sha256']}）")
    text, sidecar, report = bp00_export.build_all(wram, None, bp00_import.SKIP_PITCHER_ROW, info)
    again, _, _ = bp00_export.build_all(wram, None, bp00_import.SKIP_PITCHER_ROW, info)
    report["checks"].append({"check": "同じ入力から 2 回作って同じバイト列", "ok": text == again, "detail": ""})
    internal = text
    try:
        text = bp00_velocity.render(internal, speed_format, offset)
    except bp00_velocity.VelocityError as exc:
        raise bp00_export.ExportError("；".join(exc.problems)) from exc
    speed = bp00_export.speed_info(speed_format, offset)
    report["speed"] = speed
    sidecar.setdefault("conventions", {})["speed"] = speed
    report["checks"].append({"check": "球速の形式を戻すと内部球速形式のテキストとバイト単位で同じ", "ok": bp00_velocity.roundtrip_ok(text, internal),
                             "detail": f"{speed_format}, offset={offset}"})
    layout = hspbs.load_layout("PRG0")
    reread = bp00_import.parse(bp00_velocity.strip_meta(internal), layout)
    report["checks"].append({"check": "Import（bp00_import.parse）で問題なく読める", "ok": not reread.problems,
                             "detail": reread.problems[0] if reread.problems else ""})
    report["passed"] = all(c["ok"] for c in report["checks"])
    rows = team_display.read(wram, layout)
    lg_ok, lg_bad = team_display.export_leagues(wram, layout)
    doc = team_display.to_document(rows, {"save_sha256": info.get("sha256")}, lg_ok)
    if lg_bad:
        doc["unconfirmed_leagues"] = lg_bad
    files = {f"{LABEL}.bp00.txt": text,
             f"{LABEL}.team-display.json": team_display.encode(doc),
             f"{LABEL}.sidecar.json": json.dumps(sidecar, ensure_ascii=False, indent=1).encode("utf-8") + b"\n",
             f"{LABEL}.report.json": json.dumps(report, ensure_ascii=False, indent=1).encode("utf-8") + b"\n"}
    meta = {"source_sha256": before, "report": report, "sidecar": sidecar, "display": doc, "speed": speed,
            "unknown_letters": [r.id for r in rows if not r.letter], "unconfirmed_leagues": sorted(lg_bad)}
    return files, meta


def write_folder(out: pathlib.Path, save: pathlib.Path, files: dict[str, bytes], source_sha256: str,
                 tables: tuple[str, bool, bool] | None = None) -> dict | None:
    """一時フォルダに書き、元のセーブが変わっていないことを確かめてから out にする。失敗したら何も残さない。

    tables を渡すと、一時フォルダの tables/ に bpp_export.export() で成績・能力も書く（その結果を返す）。"""
    bpp_export.check_out_dir(out, save)
    created = [d for d in [out.parent, *out.parent.parents] if not d.exists()]
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(f".{out.name}.tmp-{uuid.uuid4().hex[:8]}")
    removed_empty_out = False
    table_res = None
    try:
        tmp.mkdir()
        for name, data in files.items():
            with open(tmp / name, "xb") as fh:   # "x"：既存のファイルがあれば失敗する
                fh.write(data)
        if tables is not None:
            table_res = bpp_export.export(save, tmp / TABLES_DIR, write_csv=tables[1], write_json=tables[2], tables=tables[0])
        if sha256_bytes(save.read_bytes()) != source_sha256:
            raise bpp_export.SourceChangedError(f"元のセーブのハッシュが変わりました（{source_sha256} → 別の値）")
        if out.exists():
            out.rmdir()   # 空であることは check_out_dir で確かめた
            removed_empty_out = True
        tmp.rename(out)
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        if removed_empty_out and not out.exists():
            out.mkdir()
        for d in sorted(created, key=lambda x: len(x.parts), reverse=True):
            try:
                d.rmdir()
            except OSError:
                break
        raise
    return table_res


def run(save: pathlib.Path, out: pathlib.Path, with_tables: bool = False, tables: str = "all",
        write_csv: bool = True, write_json: bool = True, speed_format: str = "modern", offset: int | None = None) -> JobResult:
    """BP00 テキストと球団表示 JSON を（with_tables なら成績・能力の CSV・JSON も）書き出す。例外は外に出さない。"""
    try:
        return _run(save, out, with_tables, tables, write_csv, write_json, speed_format, offset)
    except Exception as exc:  # noqa: BLE001 UI を落とさない
        return JobResult(False, "エクスポートできませんでした。ファイルは作っていません。下の内容を添えて報告してください",
                         [f"{type(exc).__name__}: {exc}"], level="error", reason="unexpected")


def _run(save: pathlib.Path, out: pathlib.Path, with_tables: bool, tables: str, write_csv: bool, write_json: bool,
         speed_format: str = "modern", offset: int | None = None) -> JobResult:
    if not save.is_file():
        return JobResult(False, "セーブが見つかりません", missing_save_lines(save), level="error", reason="missing_file")
    try:
        files, meta = build_files(save, speed_format, offset)
        report = meta["report"]
        if not report["passed"]:
            bad = [f"{c['check']}{'：' + c['detail'] if c['detail'] else ''}" for c in report["checks"] if not c["ok"]]
            return JobResult(False, "エクスポートするテキストに問題が見つかったため、保存していません。報告してください", bad,
                             level="error", reason="checks_failed")
        table_res = write_folder(out, save, files, meta["source_sha256"], (tables, write_csv, write_json) if with_tables else None)
    except bpp_export.SourceChangedError as exc:
        return JobResult(False, "セーブが書き換え中でした。ゲームを終了（File → Exit）してから、もう一度エクスポートしてください", [],
                         level="error", reason="SourceChangedError")
    except (bpp_export.ExportError, bp00_export.ExportError) as exc:
        return JobResult(False, "エクスポートできませんでした", [str(exc)], level="error", reason="ExportError")
    except hspbs.DecodeError as exc:
        return JobResult(False, "セーブとして読めないファイルです", [str(exc)], level="error", reason="DecodeError")
    except velocity_param.VelocityParamError as exc:
        return JobResult(False, "球速の補正の設定を読めないため、エクスポートしていません。補正を選んで「保存」してください", [str(exc)],
                         level="error", reason="VelocityParamError")
    except OSError as exc:
        return JobResult(False, "ファイルを読み書きできませんでした（場所・空き容量を確認してください）", [str(exc)], level="error", reason="OSError")
    return _describe(out, files, meta, table_res)


def _describe(out: pathlib.Path, files: dict[str, bytes], meta: dict, table_res: dict | None) -> JobResult:
    names = list(files) + ([f"{TABLES_DIR}/{n}" for n in table_res["files"]] if table_res else [])
    warnings: list[str] = []
    if meta["unknown_letters"]:
        warnings.append(f"球団 {'・'.join(meta['unknown_letters'])} の表示の文字が分からないため、球団設定に入れていません。このままではインポートできません")
    if meta["unconfirmed_leagues"]:
        warnings.append(f"{'・'.join(meta['unconfirmed_leagues'])} の延長回数は対応外の値のため、球団設定に入れていません")
    if table_res:
        warnings += [f"（成績表）{w}" for w in table_res["warnings"]]
    speed = meta["speed"]
    lines = [f"保存先：{out}（{len(names)} 個のファイル）",
             (f"球速：現代の球速（補正 {speed['offset']} km/h）でエクスポートしました" if speed["format"] == "modern"
              else "球速：ゲーム内の球速でエクスポートしました"),
             "インポートに使えることを確認しました",
             "元のセーブは変更していません"]
    if table_res:
        lines.append(f"成績表：{len(table_res['files'])} 個のファイル")
    lines += [f"確認：{w}" for w in warnings]
    level = "warn" if warnings else "info"
    title = "エクスポートしました" if level == "info" else "エクスポートしました（確認してほしい点があります）"
    record = {"out": str(out), "files": names, "source_sha256": meta["source_sha256"], "speed": meta["speed"], "tables": "bp00" + ("+" + table_res["tables"] if table_res else ""),
              "phase": table_res["phase"] if table_res else None, "checks": table_res["checks"] if table_res else {"checked": 0, "mismatched": []},
              "warnings": warnings}
    return JobResult(True, title, lines, out, level, record=record)


# --- Import の後・前の確認 ---------------------------------------------------------------

@dataclass
class Comparison:
    total: int = 0
    same: int = 0
    diffs: list[str] = field(default_factory=list)
    expected: int = 0   # 投手の 6 行目など、変換の決まりで違って当然のもの

    @property
    def unexpected(self) -> int:
        return self.total - self.same - self.expected


def _rows(data: bytes) -> dict[str, dict[str, list[tuple[int, bytes]]]]:
    problems: list[str] = []
    teams = bp00_import.split_teams(data, problems, [])
    if problems:
        raise Bp00JobError(problems[0])
    return {t.code: {"監督": [t.manager] if t.manager else [], "野手": t.fielders, "投手": t.pitchers} for t in teams}


def compare_texts(before: bytes, after: bytes) -> Comparison:
    """取り込んだテキストと、取り込んだ結果を書き出したテキストの、監督・野手・投手の行を球団ごとに比べる。

    行末の `;` 以降は比べない（Import は読まない）。監督の行は空白で区切った値で比べる（桁の位置は Import も見ない）。"""
    a, b = _rows(before), _rows(after)
    res = Comparison()
    for code in a:
        for kind in ("監督", "野手", "投手"):
            xs, ys = a[code][kind], b.get(code, {}).get(kind, [])
            for k in range(max(len(xs), len(ys))):
                res.total += 1
                x = bp00_import.strip_extra(xs[k][1]) if k < len(xs) else None
                y = bp00_import.strip_extra(ys[k][1]) if k < len(ys) else None
                same = x is not None and y is not None and (x.split() == y.split() if kind == "監督" else x == y)
                if same:
                    res.same += 1
                    continue
                where = f"{code} {kind} {k + 1} 行目（インポートしたデータの {xs[k][0] if k < len(xs) else '-'} 行目）"
                if kind == "投手" and k == bp00_import.SKIP_PITCHER_ROW:
                    res.expected += 1
                    note = "投手の 12 人目（ゲームに無い）"
                else:
                    note = "ゲームで使えない値を近い値に変えたもの"
                if len(res.diffs) < SHOW_DIFFS:
                    res.diffs.append(f"{where}：{note}")
    return res


def comparison_lines(cmp: Comparison) -> list[str]:
    lines = [f"照合：{cmp.total} 行中 {cmp.same} 行が一致（違い {cmp.total - cmp.same} 行）"]
    lines += [f"  {d}" for d in cmp.diffs]
    if cmp.total - cmp.same > len(cmp.diffs):
        lines.append(f"  （ほか {cmp.total - cmp.same - len(cmp.diffs)} 行。先頭の {SHOW_DIFFS} 行だけ表示）")
    return lines


def conversion_notes(data: bytes) -> list[str]:
    """BP00 → FC で反映されない項目の知らせ（値の変換の警告は bp00_import の warnings が出す）。テキストを区切れないときは出さない。

    項目ごとの件数は出さない（UI の文言の整理 2026-12-14。詳しくはヘルプ）。"""
    problems: list[str] = []
    bp00_import.split_teams(data, problems, [])
    if problems:
        return []
    return ["■ 反映されない項目：球場名・ユニフォームのファイル名、投手の 12 人目、行末のメモ"
            "（球団設定は球団設定ファイルで反映します。成績・日程はセーブのまま）"]


def sibling_display(text: pathlib.Path) -> pathlib.Path | None:
    """<名前>.bp00.txt の隣の <名前>.team-display.json（Export がセットで作るもの）。無ければ None。"""
    name = text.name
    stem = name[: -len(".bp00.txt")] if name.endswith(".bp00.txt") else text.stem
    cand = text.with_name(f"{stem}.team-display.json")
    return cand if cand.is_file() else None


def after_import_out(sav: pathlib.Path) -> pathlib.Path:
    """Import の出力（work/imports/<名前>.sav）の BP00 の書き出し先：同じ場所の <名前>.bp00/（あれば番号を足す）。"""
    base = sav.with_name(f"{sav.stem}.bp00")
    out, n = base, 1
    while out.exists():
        n += 1
        out = sav.with_name(f"{sav.stem}.bp00-{n}")
    return out


def export_after_import(sav: pathlib.Path, text: pathlib.Path, text_sha256: str | None, speed: dict | None = None) -> JobResult:
    """取り込んだセーブを BP00 で書き出し、取り込んだテキスト（検証した時と同じ内容のときだけ）と比べる。

    speed は取り込みの記録の "speed"（bp00_velocity.ImportPlan）。取り込んだ時と同じ形式・補正値で書き出すので、
    行の比べ方は変わらない（メタデータの行は `;` で始まるので比べない）。省くと現代球速形式・設定の補正値。"""
    out = after_import_out(sav)
    fmt, off = "modern", None
    if speed:
        fmt = speed["format"]
        off = speed["offset_used"] if fmt == "modern" else speed.get("text_offset")
    res = run(sav, out, speed_format=fmt, offset=off)
    if not res.ok:
        return res
    try:
        data = text.read_bytes()
        if text_sha256 and sha256_bytes(data) != text_sha256:
            res.lines.append("照合：インポートしたデータが確認の後に変わったため、照合していません")
        else:
            cmp = compare_texts(data, (out / f"{LABEL}.bp00.txt").read_bytes())
            res.lines += comparison_lines(cmp)
            if cmp.unexpected:
                res.level = "warn"
                res.title = "エクスポートしました（インポートしたデータと違う行があります）"
    except (OSError, Bp00JobError) as exc:
        res.lines.append(f"照合できませんでした：{exc}")
        res.level = "warn"
    return res
