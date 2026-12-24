"""Import の安全チェック（WI-0065・IO-5）。案 A（シーズン開始の判定）と案 B（選手の入れ替えの検出）。

既存の bp00_import.run() が、書き込む前に呼ぶ。ここは読むだけで、セーブに書かない。

背景（output/io/20261130-import-swap-experiment.md、写しでの実測）：
- 個人成績はバンク 1 に「球団 × 枠」で保存され、選手の ID は無い。Import は名前と能力を枠の順に上書きするので、
  別の選手を枠に入れると、前の選手の成績が新しい選手の名前で表示される（画面で確認）
- ゲームは打順の並べ替えで野手を成績ごと動かすので、誤って付いた成績は、その後もその選手に付いて動く。投手は枠を動かない
- 「成績が 0 か」だけでは安全を言えない（控えの枠は進行中のシーズンでも 0 のことがある。打撃指数の小数部・byte 15 なども枠に残る）

判定：
- 案 A：シーズン開始（全球団の順位表が 0、バンク 1 の成績がすべて 0、$62E9＝0、$62EA＝0、日程が 130、日本シリーズ中でない）。
  1 つでも外れれば in_season、値が食い違えば unknown（安全側として in_season と同じに扱う）
- 案 B：枠ごとに、名前と能力（試合で変わる打撃指数・スタミナ指数は除く）の変化を分類する。
  same（変化なし）・ability_update（名前が同じで能力だけ違う＝同じ選手の更新）・moved（同じセーブの別の枠にいた選手）・
  rename_only（名前だけ違う＝名前の修正か別の選手か分からない）・replaced（名前も能力も違う＝別の選手）
- 拒否：シーズン開始でないセーブで、同一性を保証できない変更（moved・rename_only・replaced）が 1 つでもあれば、何も書かない
"""
from __future__ import annotations

import pathlib
import sys
from dataclasses import dataclass, field

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import hspbs  # noqa: E402

IDENTITY_UNSAFE = ("moved", "rename_only", "replaced")


@dataclass
class SeasonState:
    state: str                      # season_start / in_season / unknown
    reasons: list[str] = field(default_factory=list)
    values: dict = field(default_factory=dict)


@dataclass
class SlotChange:
    team: str
    slot: int
    role: str                        # fielder / pitcher
    kind: str                        # same / ability_update / moved / rename_only / replaced
    old_name: str
    new_name: str
    stats_nonzero: bool
    stats_summary: str
    moved_from: int | None = None


def season_state(wram: bytes, layout: dict) -> SeasonState:
    """案 A。シーズン開始の状態かを、複数の値で判定する。"""
    st = layout["standings"]
    so = hspbs.wram_offset(layout, st["bank"], int(st["base_cpu"], 16), st["count"] * st["stride"])
    rows = [wram[so + t * st["stride"]: so + (t + 1) * st["stride"]] for t in range(st["count"])]
    ss = layout["season_stats"]
    bo = hspbs.wram_offset(layout, ss["bank"], int(ss["base_cpu"], 16), ss["count"] * ss["stride"])
    bank1 = wram[bo: bo + ss["count"] * ss["stride"]]
    sf = layout["season_state"]
    at = lambda key: wram[hspbs.wram_offset(layout, sf["bank"], int(sf["fields"][key]["cpu"], 16))]  # noqa: E731
    values = {"standings_nonzero_teams": sum(1 for r in rows if any(r)), "bank1_stats_nonzero_bytes": sum(1 for b in bank1 if b),
              "completed_games_62E9": at("completed_games"), "progress_62EA": at("progress_counter"),
              "scheduled_games_62E8": at("scheduled_games"), "series_flag_62E7": at("series_flags") & 0x80}
    checks = {
        "全球団の順位表が 0": values["standings_nonzero_teams"] == 0,
        "バンク 1 の成績がすべて 0": values["bank1_stats_nonzero_bytes"] == 0,
        "$62E9（消化した試合数）が 0": values["completed_games_62E9"] == 0,
        "$62EA が 0": values["progress_62EA"] == 0,
        "日程が 130 試合": values["scheduled_games_62E8"] == 130,
        "日本シリーズ中でない": values["series_flag_62E7"] == 0,
    }
    failed = [k for k, ok in checks.items() if not ok]
    if not failed:
        return SeasonState("season_start", [], values)
    # 試合が進んだ様子（順位表か成績が 0 でない）があれば in_season。無いのに条件が外れていれば unknown
    progressed = values["standings_nonzero_teams"] or values["bank1_stats_nonzero_bytes"]
    return SeasonState("in_season" if progressed else "unknown", [f"満たさない：{k}" for k in failed], values)


def _stats_summary(rec: dict, role: str) -> str:
    if role == "fielder":
        return f"{rec['games']} 試合 {rec['at_bats']} 打数 {rec['hits']} 安打 {rec['home_runs']} 本塁打"
    return f"{rec['games']} 登板 {rec['outs']} アウト {rec['wins']} 勝 {rec['saves']} セーブ"


def _name_raw(wram: bytes, layout: dict, team_index: int, slot: int) -> bytes:
    """名前の欄の生のバイト（5 バイト）。比べるのは文字列ではなく生のバイト（文字表の写し方の重なりに左右されないため）。"""
    tl = layout["teams"]
    o = hspbs.team_offset(layout, team_index) + tl["names"]["offset"] + slot * tl["names"]["slot_length"]
    return bytes(wram[o:o + tl["names"]["slot_length"]])


def classify(base_model: dict, base_stats: list[dict], parsed: dict[str, dict], wram: bytes, layout: dict) -> list[SlotChange]:
    """案 B。土台の枠と、取り込む内容の枠を比べて分類する（変化の無い枠も返す）。名前は生のバイトで比べる。"""
    out: list[SlotChange] = []
    stats = {t["team"]: t for t in base_stats}
    for team in base_model["teams"]:
        code = team["code"]
        new = parsed[code]
        for role, olds, news, key in (("fielder", team["fielders"], new["slots"], lambda r: r[:12]),
                                      ("pitcher", team["pitchers"], new["pitchers"], lambda r: r[:7])):
            old_sig = [(_name_raw(wram, layout, team["index"], o["slot"]), key(bytes.fromhex(o["raw"]))) for o in olds]
            for i, (o, n) in enumerate(zip(olds, news)):
                slot = o["slot"]
                new_sig = (bytes(n["name_raw"]), key(_record_bytes(n, role)))
                rec = stats[code]["batting" if role == "fielder" else "pitching"][i]
                nonzero = any(bytes.fromhex(rec["raw"]))
                if new_sig == old_sig[i]:
                    kind, moved = "same", None
                elif new_sig[0] == old_sig[i][0]:
                    kind, moved = "ability_update", None
                elif new_sig in old_sig:
                    kind, moved = "moved", olds[old_sig.index(new_sig)]["slot"]
                elif new_sig[1] == old_sig[i][1]:
                    kind, moved = "rename_only", None
                else:
                    kind, moved = "replaced", None
                out.append(SlotChange(code, slot, role, kind, o["name"], n["name"], nonzero, _stats_summary(rec, role), moved))
    return out


def _record_bytes(n: dict, role: str) -> bytes:
    """取り込む内容から、セーブに書く能力のバイトを作る（bp00_import.apply と同じ詰め方）。"""
    if role == "fielder":
        return bytes([n["b0"], *n["defense"], n["arm"], n["run"] << 3 | n["eye"], n["record"] << 3 | n["stamina"],
                      n["contact"] << 3 | n["power"], (n["clutch"] + 2) << 3 | (n["vs_left"] + 2)])
    return bytes([n["throw"], n["type"], (n["speed"] - 120) // 2, n["kire"] << 3 | n["control"], n["stability"] << 3 | n["quality"],
                  n["technique"] << 3 | n["stamina"], n["recovery"]])


def _slot_label(c: SlotChange) -> str:
    """野手 n 人目／投手 n 人目（名前の枠の順。投手の枠は 16 から）。"""
    return f"野手 {c.slot + 1} 人目" if c.role == "fielder" else f"投手 {c.slot - 15} 人目"


def problems(season: SeasonState, changes: list[SlotChange]) -> list[str]:
    """書き込みを拒否する理由。空なら安全（拒否しない）。判定の理由（season.reasons）は記録の詳細に残す。"""
    unsafe = [c for c in changes if c.kind in IDENTITY_UNSAFE]
    if not unsafe or season.state == "season_start":
        return []
    lines = ["シーズン途中のセーブでは、選手の入れ替えは反映できません（成績が別の選手に付いてしまうため）。"
             "開幕前のセーブに反映するか、能力だけを変えてください"]
    if season.state == "in_season":
        lines.append("開幕前ではありません（試合の記録があります）")
    else:
        lines.append(f"開幕前ではありません（{'、'.join(r.removeprefix('満たさない：') for r in season.reasons)}）")
    for c in unsafe:
        stats = c.stats_summary if c.stats_nonzero else "成績 0"
        lines.append(f"明細：{c.team} {_slot_label(c)}：{c.old_name} → {c.new_name}（{stats}）")
    return lines
