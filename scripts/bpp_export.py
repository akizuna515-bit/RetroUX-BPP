"""セーブ（.sav・ステート）から、個人・球団の成績を CSV と JSON に書き出す（WI-0063。読むだけ）。

    python -X utf8 -I scripts/bpp_export.py <.sav または .fc0 等> --out <新しいフォルダ> [--json-only | --csv-only]

- 出力（成績、IO-3）：season.csv、teams.csv、batting.csv、pitching.csv、team_stats.csv
- 出力（能力・編成、IO-2）：players.csv、lineup.csv、fielder_abilities.csv、pitcher_abilities.csv、managers.csv、team_settings.csv
- 共通：columns.csv（列の定義）、
  bpp-data.json（モデル全体）、manifest.json（版・元のセーブのハッシュ・ファイルの一覧）
- CSV は UTF-8 BOM 付き・CRLF（Excel で開けるように）。JSON は BOM なしの UTF-8
- 欠損は CSV では空欄、JSON では null。理由は各行の missing_reasons 列（CSV）・missing（JSON）に書く
- 文字列の先頭が = + - @ タブ CR のときは ' を前に付ける（CSV の数式インジェクション対策）
- 元のセーブは開いて読むだけ。読む前と書いた後でハッシュを比べ、変わっていれば終了コード 3
- 一時フォルダに全部書いてから出力先の名前に変える（途中までの出力は残らない）。既存のファイルは上書きしない。input/・tools/・work/rom/・work/saves/ の下には書かない
- 実名・成績を含むことがあるので、出力は work/ の下に置く（docs/design/npb-data-use-policy.md）
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import pathlib
import shutil
import sys
import uuid

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(HERE))
import bpp_model  # noqa: E402
import bpp_model_roster  # noqa: E402
import hspbs  # noqa: E402
import io_eventlog  # noqa: E402

TABLES = ("season", "teams", "batting", "pitching", "team_stats")  # 成績（IO-3、WI-0063）
ROSTER_TABLES = tuple(bpp_model_roster.ROSTER_COLUMNS)  # 能力・編成（IO-2、WI-0062）
ALL_COLUMNS = {**bpp_model.COLUMNS, **bpp_model_roster.ROSTER_COLUMNS}
PROTECTED = ("input", "tools", "work/rom", "work/saves")
FORMULA_PREFIX = ("=", "+", "-", "@", "\t", "\r")


class ExportError(Exception):
    pass


class SourceChangedError(ExportError):
    """元のセーブが読んでいる間に変わった（終了コード 3）。"""


def safe_cell(value: object) -> object:
    """CSV のセルの値。None は空欄。文字列の先頭が数式の記号なら ' を付ける。数値はそのまま。"""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, str) and value.startswith(FORMULA_PREFIX) and value not in ("-", "+"):
        # 1 文字だけの "-"（守れない）・"+" は数式にならないので、そのまま（BP00 と同じ記号を保つ）
        return "'" + value
    return value


def format_value(column: bpp_model.Column, value: object) -> object:
    """decimal の列は、定義の桁数でそろえて書く（例：0.300、2.30）。"""
    if value is not None and column.decimals is not None:
        return f"{value:.{column.decimals}f}"
    return safe_cell(value)


def csv_text(columns: list[bpp_model.Column], rows: list[dict]) -> str:
    buf = io.StringIO(newline="")
    w = csv.writer(buf, lineterminator="\r\n")
    w.writerow([c.name for c in columns] + ["missing_reasons"])
    for r in rows:
        reasons = ";".join(f"{k}={v}" for k, v in r["missing"].items())
        w.writerow([format_value(c, r[c.name]) for c in columns] + [safe_cell(reasons)])
    return buf.getvalue()


def columns_text(tables: str = "all") -> str:
    buf = io.StringIO(newline="")
    w = csv.writer(buf, lineterminator="\r\n")
    w.writerow(["file", "column", "type", "unit", "origin", "confidence", "description"])
    groups = {"all": ALL_COLUMNS, "stats": bpp_model.COLUMNS, "roster": bpp_model_roster.ROSTER_COLUMNS}[tables]
    for table, cols in groups.items():
        for c in cols:
            w.writerow([safe_cell(x) for x in (f"{table}.csv", c.name, c.type, c.unit, c.origin, c.confidence, c.description)])
        w.writerow([f"{table}.csv", "missing_reasons", "text", "-", "meta", "-",
                    "欠損の理由（列=理由コード をセミコロン区切り）。コードの意味は manifest.json の missing_reasons"])
    return buf.getvalue()


def check_out_dir(out: pathlib.Path, save: pathlib.Path) -> None:
    out = out.resolve()
    for p in PROTECTED:
        base = (ROOT / p).resolve()
        if out == base or base in out.parents:
            raise ExportError(f"このフォルダには書きません（保護）: {out}")
    if out == save.resolve().parent:
        raise ExportError("元のセーブと同じフォルダには書きません")
    if out.exists() and not out.is_dir():
        raise ExportError(f"出力先がファイルです: {out}")
    if out.exists() and any(out.iterdir()):
        raise ExportError(f"出力先が空ではありません（上書きしない）: {out}")


def sha256(path: pathlib.Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


TABLE_GROUPS = ("all", "stats", "roster")  # stats＝成績（IO-3）、roster＝能力・編成（IO-2）


def export(save: pathlib.Path, out: pathlib.Path, write_csv: bool = True, write_json: bool = True,
           exported_at: str | None = None, tables: str = "all") -> dict:
    """書き出す。tables で対象を選ぶ（all／stats／roster）。UI（bpb_ui）もこの関数を呼ぶので、CLI と同じ出力になる。"""
    if tables not in TABLE_GROUPS:
        raise ExportError(f"tables は {'・'.join(TABLE_GROUPS)} のどれか（{tables}）")
    if not (write_csv or write_json):
        raise ExportError("CSV と JSON のどちらも選ばれていません")
    want_stats, want_roster = tables in ("all", "stats"), tables in ("all", "roster")
    check_out_dir(out, save)
    before = sha256(save)
    wram, info = hspbs.load_wram(save)
    if info["sha256"] != before:
        raise SourceChangedError(f"元のセーブが読んでいる間に変わりました（{before} → {info['sha256']}）")
    try:
        model = bpp_model.build(wram, info, exported_at=exported_at)
        roster = bpp_model_roster.build_roster(hspbs.decode(wram, hspbs.load_layout("PRG0")))
    except bpp_model.ModelError as exc:
        raise ExportError(str(exc)) from exc
    files: dict[str, str] = {}
    if write_csv:
        if want_stats:
            for t in TABLES:
                rows = model[t] if isinstance(model[t], list) else [model[t]]
                files[f"{t}.csv"] = csv_text(bpp_model.COLUMNS[t], rows)
        if want_roster:
            for t in ROSTER_TABLES:
                files[f"{t}.csv"] = csv_text(bpp_model_roster.ROSTER_COLUMNS[t], roster[t])
        files["columns.csv"] = columns_text(tables)
    if want_roster:
        model["roster"] = {t: roster[t] for t in ROSTER_TABLES}
        model["warnings"] = model["warnings"] + roster["warnings"]
    if not want_stats:
        for t in TABLES + ("checks",):
            model.pop(t, None)
    if tables != "all":  # all のときは、これまでの出力（JSON・manifest）を変えない
        model["tables"] = tables
    if write_json:
        files["bpp-data.json"] = json.dumps(model, ensure_ascii=False, indent=1) + "\n"
    manifest = {"format": bpp_model.FORMAT, "source": model["source"], "missing_reasons": bpp_model.MISSING,
                "files": sorted(files), "csv_encoding": "UTF-8 BOM 付き・CRLF", "json_encoding": "UTF-8（BOM なし）",
                "checks": model.get("checks"), "warnings": model["warnings"]}
    if tables != "all":
        manifest["tables"] = tables
    if want_roster:  # speed_kmh_modern_display の計算に使った球速の補正値（WI-0094）
        manifest["velocity_offset"] = roster["velocity_offset"]
    files["manifest.json"] = json.dumps(manifest, ensure_ascii=False, indent=1) + "\n"

    # 一時フォルダに全部書き、元のセーブが変わっていないことを確かめてから、出力先の名前に変える。
    # 失敗したら一時フォルダごと消すので、途中までの出力は残らない
    created = [d for d in [out.parent, *out.parent.parents] if not d.exists()]  # 失敗したら、作った親フォルダも消す
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(f".{out.name}.tmp-{uuid.uuid4().hex[:8]}")
    removed_empty_out = False
    try:
        tmp.mkdir()
        for name, text in files.items():
            enc = "utf-8-sig" if name.endswith(".csv") else "utf-8"
            with open(tmp / name, "x", encoding=enc, newline="") as fh:  # "x"：既存のファイルがあれば失敗する
                fh.write(text)
        after = sha256(save)
        if after != before:
            raise SourceChangedError(f"元のセーブのハッシュが変わりました（{before} → {after}）")
        if out.exists():
            out.rmdir()  # 空であることは check_out_dir で確かめた。空でなければ OSError で止まる
            removed_empty_out = True
        tmp.rename(out)
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        if removed_empty_out and not out.exists():
            out.mkdir()  # 利用者が選んだ空のフォルダは、元どおりに残す
        for d in sorted(created, key=lambda x: len(x.parts), reverse=True):
            try:
                d.rmdir()
            except OSError:
                break
        raise
    return {"out": str(out), "files": sorted(files), "source_sha256": before,
            "checks": model.get("checks") or {"checked": 0, "mismatched": []},
            "phase": model["season"]["phase"] if want_stats else None, "warnings": list(model["warnings"]), "tables": tables}


def _log(args: argparse.Namespace, event_type: str, result: str, body: "io_eventlog.Payload", save_sha256: str | None = None) -> None:
    """Export の結果をイベントログ（work/iolog/）に残す。書けなくても終了コードは変えず、そのことだけを知らせる。"""
    io_eventlog.log_export("bpp-export", "bpp_export", event_type, result, args.save, args.out, body, save_sha256)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("save", type=pathlib.Path)
    ap.add_argument("--out", type=pathlib.Path, required=True)
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--csv-only", action="store_true")
    g.add_argument("--json-only", action="store_true")
    ap.add_argument("--tables", choices=TABLE_GROUPS, default="all", help="all（既定）／stats（成績）／roster（能力・編成）")
    args = ap.parse_args()
    try:
        return _export(args)
    except Exception as exc:
        # 想定していない例外も、失敗として記録してから、これまでどおり外へ出す
        _log(args, "system.export_failed", "failed", {"reason": type(exc).__name__})
        raise


def _export(args: argparse.Namespace) -> int:
    try:
        res = export(args.save, args.out, write_csv=not args.json_only, write_json=not args.csv_only, tables=args.tables)
    except SourceChangedError as exc:
        print(f"書き出せません: {exc}", file=sys.stderr)
        _log(args, "system.export_failed", "failed", {"reason": "SourceChangedError"})
        return 3
    except (ExportError, hspbs.DecodeError, OSError) as exc:
        print(f"書き出せません: {exc}", file=sys.stderr)
        _log(args, "system.export_failed", "failed", {"reason": type(exc).__name__})
        return 2
    bad = res["checks"]["mismatched"]
    print(f"書き出しました: {res['out']}（{len(res['files'])} ファイル、{res['phase'] or res['tables']}、"
          f"球団の値と個人の合計の照合 {res['checks']['checked']} 件中 不一致 {len(bad)}）")
    if bad:
        print("警告: 個人の合計と球団の値が合わない項目があります（manifest.json の checks）", file=sys.stderr)
    _log(args, "system.export_finished", "ok", lambda: io_eventlog.export_summary(res), res.get("source_sha256"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
