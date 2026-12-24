"""共通データモデル bpp-data/1 の組み立て（WI-0061・0063）。保存データ層（hspbs.py）の出力から作り、CSV の表現には依存しない。

層の分け方（docs/design/bpp-data-model.md）:
- 保存データ層：scripts/hspbs.py（decode・decode_player_stats・decode_season_state）。セーブのバイトを読むだけ
- 共通データモデル層：このモジュール。値の出どころ（保存値・計算値・推定値）、確度、欠損の理由、識別子を付ける
- 外部入出力層：scripts/bpp_export.py（CSV・JSON）

決まり:
- 不明な値は推測で埋めない。値を None にし、行の missing に理由のコードを書く
- 選手の識別子（player_id）とゲームの中の枠（player_key＝球団-枠）を分ける。セーブには枠を越えて選手を同定する情報が無いので、player_id は None
- 計算値は、式と根拠を COLUMNS に書いたものだけを出す
"""
from __future__ import annotations

import datetime
import pathlib
import sys
from dataclasses import dataclass

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import hspbs  # noqa: E402

FORMAT = "bpp-data/1"

# 欠損の理由のコード（CSV の missing_reasons 列と JSON の missing に入る）
MISSING = {
    "not_stored": "セーブに保存されていない（ゲームが持っていないか、位置が分かっていない）",
    "no_stable_id": "セーブには枠を越えて選手を同定する情報が無い",
    "zero_denominator": "分母が 0 なので計算できない（例：打数 0 の打率）",
    "overwritten_by_series": "日本シリーズ中で、この行はシリーズの成績で上書きされている（シーズンの値は失われている）",
    "not_in_series": "日本シリーズ中ではないので、この値は意味を持たない",
    "series_scope_unresolved": "日本シリーズ中の優勝球団で、シリーズの試合が加算されているかが未確認（raw_hex に生の値だけ残す）",
    # 以下は WI-0062（能力・編成の表）で追加
    "not_applicable": "この行には当てはまらない（例：控えの野手の打順、野手の投手の並び）",
    "decided_per_game": "試合ごとに決まる（セ・リーグの 9 番は、その試合の先発投手）",
    "meaning_unresolved": "保存されている値の意味が確かめられていない（生の値だけを出す）",
}


@dataclass(frozen=True)
class Column:
    name: str
    type: str          # int / decimal / text / bool
    unit: str
    origin: str        # stored（保存値）/ derived（計算値）/ inferred（推定値）/ meta（出典・識別）
    confidence: str    # confirmed / high-confidence / inferred / -
    description: str
    decimals: int | None = None  # decimal の列の小数の桁（CSV で桁をそろえて書く）


def _c(*a: str, decimals: int | None = None) -> Column:
    return Column(*a, decimals=decimals)


COLUMNS: dict[str, list[Column]] = {
    "season": [
        _c("season_id", "text", "-", "meta", "-", "年度の識別子。ゲームは年度を持たないので常に空（missing: not_stored）。年度アーカイブ（bpb_season.py）で利用者が決める"),
        _c("phase", "text", "-", "inferred", "inferred", "regular_season（公式戦）か japan_series（$62E7 の bit7）"),
        _c("scheduled_games", "int", "試合", "stored", "high-confidence", "$62E8 日程の試合数（公式戦は 130、シリーズ中は 7）"),
        _c("completed_games", "int", "試合", "stored", "high-confidence", "$62E9 消化した試合数"),
        _c("pennant_winner_central", "text", "球団コード", "stored", "inferred", "$62F6。シリーズ中だけ（それ以外は missing: not_in_series）"),
        _c("pennant_winner_pacific", "text", "球団コード", "stored", "inferred", "$62F7。同上"),
        _c("series_flags_raw", "int", "-", "stored", "-", "$62E7 の生の値"),
    ],
    "teams": [
        _c("team_code", "text", "-", "meta", "confirmed", "球団コード（C・D・S・G・W・T・L・Bu・B・F・H・M）。並びはセーブの球団の順"),
        _c("team_index", "int", "-", "meta", "confirmed", "セーブの中の球団の位置（0〜11）"),
        _c("league", "text", "-", "meta", "confirmed", "central / pacific"),
        _c("manager_name", "text", "-", "stored", "confirmed", "監督の名前（FC の文字。表に無い文字は {XX}）"),
    ],
    "batting": [
        _c("player_key", "text", "-", "meta", "confirmed", "枠のキー＝球団コード-枠（00〜15）。その時点の枠で、選手の ID ではない"),
        _c("player_id", "text", "-", "meta", "-", "選手の ID。セーブに無いので常に空（missing: no_stable_id）"),
        _c("team_code", "text", "-", "meta", "confirmed", "球団コード"),
        _c("slot", "int", "-", "meta", "confirmed", "名前の欄の位置（0〜15 野手。0〜8 は打順の順）"),
        _c("name_fc", "text", "-", "stored", "confirmed", "その枠の選手の名前（成績は枠に付くので、入れ替えた選手とは限らない）"),
        _c("games", "int", "試合", "stored", "confirmed", "試合"),
        _c("at_bats", "int", "打数", "stored", "confirmed", "打数"),
        _c("hits", "int", "本", "stored", "confirmed", "安打"),
        _c("doubles", "int", "本", "stored", "confirmed", "二塁打（画面の 3 人で照合。合計の照合は無い）"),
        _c("triples", "int", "本", "stored", "confirmed", "三塁打（同上）"),
        _c("home_runs", "int", "本", "stored", "confirmed", "本塁打"),
        _c("rbi", "int", "点", "stored", "confirmed", "打点（画面の 3 人で照合。合計の照合は無い）"),
        _c("sacrifices", "int", "回", "stored", "confirmed", "犠打（同上）"),
        _c("walks_and_hbp", "int", "回", "stored", "confirmed", "四死球（四球と死球の合計。内訳はセーブに無い）"),
        _c("strikeouts", "int", "回", "stored", "confirmed", "三振"),
        _c("stolen_bases", "int", "回", "stored", "confirmed", "盗塁"),
        _c("calc_batting_avg", "decimal", "割合（0〜1、小数 3 桁）", "derived", "confirmed",
           "打率＝安打÷打数（小数 4 桁目を四捨五入）。打数 0 は空（missing: zero_denominator）。式は画面の打率と一致（球団 C の .269）", decimals=3),
        _c("raw_hex", "text", "16 進", "stored", "-", "記録 16 バイトの生の値"),
        _c("source", "text", "-", "meta", "-", "WRAM の位置（バンク:CPU アドレス、記録の番号）"),
    ],
    "pitching": [
        _c("player_key", "text", "-", "meta", "confirmed", "枠のキー＝球団コード-枠（16〜26）。その時点の枠"),
        _c("player_id", "text", "-", "meta", "-", "選手の ID。常に空（missing: no_stable_id）"),
        _c("team_code", "text", "-", "meta", "confirmed", "球団コード"),
        _c("slot", "int", "-", "meta", "confirmed", "名前の欄の位置（16〜26。エースから抑えの順）"),
        _c("name_fc", "text", "-", "stored", "confirmed", "その枠の選手の名前"),
        _c("games", "int", "試合", "stored", "confirmed", "登板"),
        _c("complete_games", "int", "試合", "stored", "confirmed", "完投"),
        _c("wins", "int", "勝", "stored", "confirmed", "勝"),
        _c("losses", "int", "敗", "stored", "confirmed", "敗"),
        _c("saves", "int", "S", "stored", "confirmed", "セーブ"),
        _c("outs", "int", "アウト", "stored", "confirmed", "投球アウト数（投球回×3）"),
        _c("hits_allowed", "int", "本", "stored", "confirmed", "被安打"),
        _c("home_runs_allowed", "int", "本", "stored", "confirmed", "被本塁打"),
        _c("walks_and_hbp", "int", "回", "stored", "confirmed", "与四死球（内訳はセーブに無い）"),
        _c("strikeouts", "int", "回", "stored", "confirmed", "奪三振"),
        _c("earned_runs", "int", "点", "stored", "confirmed", "自責点"),
        _c("calc_innings", "decimal", "回（小数 3 桁）", "derived", "confirmed", "投球回＝アウト数÷3（画面の表記 60.1 は 60 と 1/3 回）", decimals=3),
        _c("calc_era", "decimal", "点（小数 2 桁）", "derived", "confirmed",
           "防御率＝自責点×27÷アウト数（小数 3 桁目を四捨五入）。アウト 0 は空（missing: zero_denominator）。式は画面の防御率と一致（球団 C の 2.30）", decimals=2),
        _c("raw_hex", "text", "16 進", "stored", "-", "記録 16 バイトの生の値"),
        _c("source", "text", "-", "meta", "-", "WRAM の位置"),
    ],
    "team_stats": [
        _c("team_code", "text", "-", "meta", "confirmed", "球団コード"),
        _c("row_scope", "text", "-", "inferred", "inferred", "season（公式戦の累計）か japan_series（シリーズ中に上書きされた優勝球団の行）"),
        _c("games", "int", "試合", "stored", "confirmed", "試合"),
        _c("wins", "int", "勝", "stored", "confirmed", "勝"),
        _c("losses", "int", "敗", "stored", "confirmed", "敗"),
        _c("draws", "int", "分", "stored", "confirmed", "引分け"),
        _c("at_bats", "int", "打数", "stored", "high-confidence", "球団の打数（投手の打席を含む。個人の記録 1〜27 の合計と一致）"),
        _c("hits", "int", "本", "stored", "high-confidence", "球団の安打"),
        _c("home_runs", "int", "本", "stored", "confirmed", "球団の本塁打"),
        _c("stolen_bases", "int", "回", "stored", "confirmed", "球団の盗塁"),
        _c("outs_pitched", "int", "アウト", "stored", "high-confidence", "球団の投球アウト数"),
        _c("earned_runs", "int", "点", "stored", "high-confidence", "球団の自責点（u16）"),
        _c("runs_scored", "int", "点", "stored", "confirmed", "得点（WRAM バンク 1。画面との照合は球団 C）。シリーズ中もシーズンの値"),
        _c("runs_allowed", "int", "点", "stored", "confirmed", "失点（同上）"),
        _c("calc_batting_avg", "decimal", "割合（小数 3 桁）", "derived", "confirmed", "チーム打率＝安打÷打数。画面の .269 と一致（球団 C）", decimals=3),
        _c("calc_era", "decimal", "点（小数 2 桁）", "derived", "confirmed", "チーム防御率＝自責点×27÷アウト数。画面の 2.30 と一致（球団 C）", decimals=2),
    ],
}


def _ratio(num: int, den: int, scale: float, digits: int) -> float | None:
    if den == 0:
        return None
    return round(num * scale / den, digits)


def _row(columns: list[Column], values: dict, missing: dict[str, str]) -> dict:
    """列の定義の順に値を並べ、欠損の理由を付ける。定義に無い値は捨てる。"""
    row = {c.name: values.get(c.name) for c in columns}
    for name, reason in missing.items():
        if reason not in MISSING:
            raise ValueError(f"欠損の理由のコードが定義に無い: {reason}")
        row[name] = None
    row["missing"] = dict(missing)
    return row


class ModelError(Exception):
    pass


BATTING_STORED = ("games", "at_bats", "hits", "doubles", "triples", "home_runs", "rbi", "sacrifices", "walks_and_hbp",
                  "strikeouts", "stolen_bases", "calc_batting_avg")
PITCHING_STORED = ("games", "complete_games", "wins", "losses", "saves", "outs", "hits_allowed", "home_runs_allowed",
                   "walks_and_hbp", "strikeouts", "earned_runs", "calc_innings", "calc_era")


def build(wram: bytes, info: dict, layout: dict | None = None, exported_at: str | None = None) -> dict:
    """WRAM から bpp-data/1 のモデルを作る。wram と info は hspbs.load_wram の戻り値。

    日本シリーズ中は、優勝 2 球団について次を空にする（推測で出さない）：
    - 順位表の行：シリーズの成績で上書きされている（overwritten_by_series）
    - 得点・失点と個人の記録：シーズンの値に見えるが、シリーズの試合が加算されるかが未確認（series_scope_unresolved）
    """
    layout = layout or hspbs.load_layout("PRG0")
    model = hspbs.decode(wram, layout)
    stats = hspbs.decode_player_stats(wram, layout)
    state = hspbs.decode_season_state(wram, layout)
    names = {t["code"]: {p["slot"]: p["name"] for p in t["fielders"] + t["pitchers"]} for t in model["teams"]}

    in_series = state["in_japan_series"]
    winners = state["pennant_winners"] or [None, None]
    if in_series and None in winners:
        raise ModelError(f"日本シリーズ中なのに、優勝球団の番号が範囲外です（{state['pennant_winners_raw']}）。"
                         "どの行が上書きされたか分からないので書き出しません")
    series_teams = set(winners) if in_series else set()

    phase = "japan_series" if in_series else "regular_season"
    s_missing = {"season_id": "not_stored"}
    if not in_series:
        s_missing.update({"pennant_winner_central": "not_in_series", "pennant_winner_pacific": "not_in_series"})
    season = _row(COLUMNS["season"], {
        "phase": phase, "scheduled_games": state["scheduled_games"], "completed_games": state["completed_games"],
        "pennant_winner_central": winners[0], "pennant_winner_pacific": winners[1],
        "series_flags_raw": state["series_flags_raw"]}, s_missing)

    teams = [_row(COLUMNS["teams"], {"team_code": t["code"], "team_index": t["index"], "league": t["league"],
                                     "manager_name": t["manager"]["name"]}, {}) for t in model["teams"]]

    batting, pitching = [], []
    for ts in stats:
        code = ts["team"]
        unresolved = code in series_teams
        for r in ts["batting"]:
            miss = {"player_id": "no_stable_id"}
            avg = _ratio(r["hits"], r["at_bats"], 1, 3)
            if avg is None:
                miss["calc_batting_avg"] = "zero_denominator"
            if unresolved:
                miss.update({k: "series_scope_unresolved" for k in BATTING_STORED})
            batting.append(_row(COLUMNS["batting"], {
                "player_key": f"{code}-{r['slot']:02d}", "team_code": code, "slot": r["slot"], "name_fc": names[code][r["slot"]],
                "games": r["games"], "at_bats": r["at_bats"], "hits": r["hits"], "doubles": r["doubles"], "triples": r["triples"],
                "home_runs": r["home_runs"], "rbi": r["rbi"], "sacrifices": r["sacrifices"], "walks_and_hbp": r["walks_and_hbp"],
                "strikeouts": r["strikeouts"], "stolen_bases": r["stolen_bases"], "calc_batting_avg": avg,
                "raw_hex": r["raw"], "source": f"{r['source']['wram_bank']}:{r['source']['cpu']} 記録 {r['source']['record']}"}, miss))
        for r in ts["pitching"]:
            miss = {"player_id": "no_stable_id"}
            era = _ratio(r["earned_runs"], r["outs"], 27, 2)
            if era is None:
                miss["calc_era"] = "zero_denominator"
            if unresolved:
                miss.update({k: "series_scope_unresolved" for k in PITCHING_STORED})
            pitching.append(_row(COLUMNS["pitching"], {
                "player_key": f"{code}-{r['slot']:02d}", "team_code": code, "slot": r["slot"], "name_fc": names[code][r["slot"]],
                "games": r["games"], "complete_games": r["complete_games"], "wins": r["wins"], "losses": r["losses"],
                "saves": r["saves"], "outs": r["outs"], "hits_allowed": r["hits"], "home_runs_allowed": r["home_runs"],
                "walks_and_hbp": r["walks_and_hbp"], "strikeouts": r["strikeouts"], "earned_runs": r["earned_runs"],
                "calc_innings": round(r["outs"] / 3, 3), "calc_era": era,
                "raw_hex": r["raw"], "source": f"{r['source']['wram_bank']}:{r['source']['cpu']} 記録 {r['source']['record']}"}, miss))

    team_stats = []
    standing_keys = ("games", "wins", "losses", "draws", "at_bats", "hits", "home_runs", "stolen_bases", "outs_pitched", "earned_runs")
    for s in model["standings"]:
        values = {k: s[k] for k in standing_keys}
        values.update({"team_code": s["team"], "runs_scored": s["runs_scored"], "runs_allowed": s["runs_allowed"]})
        miss: dict[str, str] = {}
        if s["team"] in series_teams:
            # シリーズの値をシーズンの値として出さない（上書きされた値はどこにも出さない）
            values["row_scope"] = "japan_series"
            for k in standing_keys + ("calc_batting_avg", "calc_era"):
                miss[k] = "overwritten_by_series"
            miss.update({"runs_scored": "series_scope_unresolved", "runs_allowed": "series_scope_unresolved"})
        else:
            values["row_scope"] = "season"
            avg = _ratio(s["hits"], s["at_bats"], 1, 3)
            era = _ratio(s["earned_runs"], s["outs_pitched"], 27, 2)
            values.update({"calc_batting_avg": avg, "calc_era": era})
            if avg is None:
                miss["calc_batting_avg"] = "zero_denominator"
            if era is None:
                miss["calc_era"] = "zero_denominator"
        team_stats.append(_row(COLUMNS["team_stats"], values, miss))

    return {
        "format": FORMAT,
        "source": {"file_name": pathlib.Path(info["path"]).name, "sha256": info["sha256"], "size": info["size"],
                   "kind": info.get("format"), "wram_sha256": info.get("wram_sha256"), "layout": "PRG0",
                   "decoder": hspbs.MODEL_VERSION,
                   "exported_at": exported_at or datetime.datetime.now().astimezone().isoformat(timespec="seconds")},
        "missing_reasons": MISSING,
        "season": season, "teams": teams, "batting": batting, "pitching": pitching, "team_stats": team_stats,
        "checks": consistency_checks(stats, model["standings"], series_teams),
        "warnings": model["warnings"] + ([
            f"日本シリーズ中のセーブ：優勝 2 球団（{winners[0]}・{winners[1]}）の順位表の行はシリーズの成績で上書きされているので空にした。"
            "同じ 2 球団の得点・失点と個人の記録は、シリーズの試合が加算されるかが unresolved なので空にした（raw_hex だけ残す）"]
            if in_series else []),
    }


def consistency_checks(stats: list[dict], standings: list[dict], skip_teams: set[str]) -> dict:
    """個人の記録の合計と球団の値を照らす（出力の値は変えない。結果だけを返す）。

    打数・安打・本塁打・盗塁は記録 1〜27 の合計（投手の打撃 17〜27 を含む。WI-0037 と同じ方式）が要るが、
    17〜27 は値を返していないので、ここでは投手側（アウト数・自責点・勝・敗）だけを照らす。
    """
    checked, mismatched = 0, []
    by_team = {s["team"]: s for s in standings}
    for ts in stats:
        if ts["team"] in skip_teams:
            continue
        st = by_team[ts["team"]]
        for key, col in (("outs", "outs_pitched"), ("earned_runs", "earned_runs"), ("wins", "wins"), ("losses", "losses")):
            total = sum(r[key] for r in ts["pitching"])
            checked += 1
            if total != st[col]:
                mismatched.append({"team": ts["team"], "item": col, "sum_of_players": total, "team_value": st[col]})
    return {"checked": checked, "mismatched": mismatched}
