"""UI の表示の状態（Qt に依存しない。WI-0018）。

セッションのログ（bpb-event/1）を 1 件ずつ apply し、パネルとログの表示に要る値だけを持つ。
- timeline：巻き戻し（rollback_detected）で増える。いまの流れから外れた PENNANT イベントは「巻き戻し前」として薄く出す。
  正史かどうかは決めない（canon＝unresolved。WI-0020 で決める）。履歴として残し、数えない。
- 引継ぎ（どこまでがいまの流れか）の判定は scripts/bpb_canon.py の Lineage に任せる（WI-0020。状態ハッシュが一致すれば CONFIRMED、
  状態ハッシュの無い古いログは同じセッションのフレームの一致で PROBABLE、どちらも無ければ引き継がない）。
- 順位：起動時は .sav から、プレイ中は「順位表の観測」から。値の出どころを必ず一緒に持つ。
"""

from __future__ import annotations

import pathlib
import sys
from dataclasses import dataclass, field

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
import bpb_canon  # noqa: E402

TEAMS = ["C", "D", "S", "G", "W", "T", "L", "Bu", "B", "F", "H", "M"]
LEAGUE = {t: ("セ" if i < 6 else "パ") for i, t in enumerate(TEAMS)}
# 1 試合ごとに何件も出る細かいイベント。ログの「細かいイベント」を外すと隠れる
NOISY = {"pennant.phase_observed", "pennant.game_started", "pennant.screen_observed", "system.test_input"}
FULLWIDTH = str.maketrans("0123456789", "０１２３４５６７８９")  # 順位の表記（Ｃ１〜Ｐ６。WI-0102 の M-15）
WARN_TYPES = {"system.warning", "system.heartbeat_lost", "system.previous_session_incomplete", "system.battery_save_changed"}


def is_noisy(ev: dict) -> bool:
    if ev.get("event_type") in NOISY:
        return True
    return ev.get("event_type") == "pennant.standings_observed" and (ev.get("payload") or {}).get("role") == "update"


def line_kind(ev: dict) -> str:
    """行の色分け：error / warn / hypothesis / normal。"""
    if ev.get("event_type") == "system.error":
        return "error"
    if ev.get("event_type") in WARN_TYPES:
        return "warn"
    if ev.get("confidence") in ("HYPOTHESIS", "UNKNOWN"):
        return "hypothesis"
    return "normal"


def line_text(ev: dict, rendered: str, stale: bool) -> str:
    text = f"{ev.get('timestamp', '')[11:19]}  {ev.get('category', ''):<7}  {rendered}   [{ev.get('confidence')}・timeline {ev.get('timeline')}]"
    if stale:
        text += "  ← 読み込み前"
    return text


@dataclass(frozen=True)
class Game:
    timeline: int | None
    frame: int | None
    time: str
    score: str
    confidence: str
    failed_checks: tuple[str, ...]
    draw: bool
    # 先攻・後攻の球団（枠の ID）と得点（イベントの payload の away・home。無い古い記録は None。表示の文字への変換は game_text）
    away: str | None = None
    home: str | None = None
    away_runs: int | None = None
    home_runs: int | None = None


@dataclass
class UiState:
    pid: int = 0
    session: str | None = None
    conn: str = "未起動"
    save: str = "—"
    save_sha: str = ""  # セーブの SHA-256（画面にはファイル名だけ出し、ハッシュはツールチップ）
    timeline: int | None = None
    standings: dict[str, dict] = field(default_factory=dict)
    standings_source: str = "—"
    display: dict[str, str] = field(default_factory=dict)  # 枠の ID → ゲームの表示の文字（.sav の見出し +1。2026-12-02）
    games: list[Game] = field(default_factory=list)
    batches: int = 0
    events: int = 0
    lineage: bpb_canon.Lineage = field(default_factory=bpb_canon.Lineage)

    def set_standings(self, rows: dict[str, dict], source: str) -> None:
        self.standings = rows
        self.standings_source = source

    def apply(self, ev: dict) -> set[str]:
        """1 件を反映し、変わった部分の名前（conn・save・timeline・standings・games）を返す。"""
        changed: set[str] = set()
        self.events += 1
        et, p = ev.get("event_type"), ev.get("payload") or {}
        tl = ev.get("timeline")
        if self.lineage.feed(ev) and self.lineage.current and self.lineage.current[1] != 0:
            changed.add("timeline")
        if isinstance(tl, int) and (self.timeline is None or tl > self.timeline):
            self.timeline = tl
            changed.add("timeline")
        if ev.get("session_id") and ev["session_id"] != self.session:
            self.session = ev["session_id"]
        if et == "system.emulator_launched":
            self.pid = int(p.get("pid") or 0)
            self.conn = "起動中"
            changed.add("conn")
        elif et == "system.emulator_connected":
            self.conn = "プレイ中"
            changed.add("conn")
        elif et == "system.emulator_disconnected":
            self.conn = "終了"
            changed.add("conn")
        elif et == "system.session_ended":
            self.conn = "終了"
            changed.add("conn")
        elif et == "system.heartbeat_lost":
            self.conn = "応答無し"
            changed.add("conn")
        elif et == "system.warning" and p.get("message") == "FCEUX からの応答が戻った":
            self.conn = "プレイ中"
            changed.add("conn")
        if ev.get("save_id"):
            sha = (ev.get("input") or {}).get("save_sha256") or ""
            save = str(ev['save_id'])
            if save != self.save or sha != self.save_sha:
                self.save, self.save_sha = save, sha
                changed.add("save")
        if et == "pennant.standings_observed" and p.get("games"):
            draws = p.get("draws") or [None] * len(TEAMS)
            rows = {t: {"games": p["games"][i], "wins": p["wins"][i], "losses": p["losses"][i], "draws": draws[i]}
                    for i, t in enumerate(TEAMS)}
            self.set_standings(rows, "プレイ中のゲームから")
            changed.add("standings")
        elif et == "pennant.game_finished":
            away, home = p.get("away") or {}, p.get("home") or {}
            self.games.append(Game(tl, ev.get("frame"), ev.get("timestamp", "")[11:19], p.get("score") or "?", ev.get("confidence") or "?",
                                   tuple(p.get("failed_checks") or ()), bool(p.get("draw")),
                                   away.get("team") if isinstance(away, dict) else None, home.get("team") if isinstance(home, dict) else None,
                                   away.get("runs") if isinstance(away, dict) else None, home.get("runs") if isinstance(home, dict) else None))
            changed.add("games")
        elif et == "pennant.games_batch_observed":
            self.batches += 1
            changed.add("games")
        return changed

    def on_current_line(self, timeline: int | None, frame: int | None) -> bool:
        """timeline・frame の出来事が、いまの流れ（つながりをたどった先まで）に入っているか。"""
        if not isinstance(timeline, int) or not self.session:
            return True
        return self.lineage.on_current_line((self.session, timeline), frame)

    def is_stale(self, ev: dict) -> bool:
        """いまの流れから外れた、ゲームの進行のイベントか（巻き戻しで画面から消えた分）。SYSTEM は対象にしない。"""
        return ev.get("category") == "PENNANT" and not self.on_current_line(ev.get("timeline"), ev.get("frame"))

    def current_games(self) -> list[Game]:
        return [g for g in self.games if self.on_current_line(g.timeline, g.frame)]

    def stale_games(self) -> list[Game]:
        return [g for g in self.games if not self.on_current_line(g.timeline, g.frame)]


def team_label(team: str, display: dict[str, str] | None = None) -> str:
    """球団の見せ方：ゲームの表示の文字（例：DeNA は「B」、楽天は「E」）。表示の文字が分からなければ枠の ID（WI-0102 の M-16・M-17）。
    照合・集計はいつも枠の ID で行い、この文字列では行わない。"""
    shown = (display or {}).get(team)
    return shown or team


def team_ref(team: str, display: dict[str, str] | None = None) -> str:
    """BP00 テキストの球団（枠の ID）を、画面の文字と並べて見せる（例：「B（テキストでは W）」）。文字が同じ・分からなければ枠の ID だけ。
    インポートの結果のように、利用者が編集したテキストの球団の記号と、ゲーム画面の文字の両方が要るところで使う（WI-0111）。"""
    shown = team_label(team, display)
    return shown if shown == team else f"{shown}（テキストでは {team}）"


def game_text(g: Game, display: dict[str, str] | None = None) -> str:
    """「最近の試合」の 1 行（先攻 得点 - 得点 後攻）。球団は team_label の見せ方（順位表と同じ）。WI-0111。
    記録に先攻・後攻の球団と得点が無いとき（古い記録）は、記録の score をそのまま出す（推測で作らない）。"""
    if g.away and g.home and g.away_runs is not None and g.home_runs is not None:
        return f"{team_label(g.away, display)} {g.away_runs} - {g.home_runs} {team_label(g.home, display)}"
    return g.score


def display_event(ev: dict, display: dict[str, str] | None = None) -> dict:
    """ログの窓に出すための写し（記録そのものは変えない）。試合の開始・終了の球団を team_label の見せ方にする。WI-0111。"""
    et, p = ev.get("event_type"), ev.get("payload") or {}
    if not display or et not in ("pennant.game_finished", "pennant.game_started"):
        return ev
    q = dict(p)

    def lab(v):  # noqa: ANN001, ANN202 球団の ID の文字列だけを変える（None・"?" はそのまま）
        return team_label(v, display) if isinstance(v, str) and v in TEAMS else v
    if et == "pennant.game_started":
        q["away"], q["home"] = lab(p.get("away")), lab(p.get("home"))
    else:
        for k in ("winner", "loser"):
            q[k] = lab(p.get(k))
        if isinstance(p.get("teams"), list):
            q["teams"] = [lab(t) for t in p["teams"]]
        a, h = p.get("away") or {}, p.get("home") or {}
        if isinstance(a, dict) and isinstance(h, dict) and a.get("team") and h.get("team") and a.get("runs") is not None and h.get("runs") is not None:
            q["score"] = f"{lab(a['team'])} {a['runs']} - {h['runs']} {lab(h['team'])}"
    return dict(ev, payload=q)


def display_from_save(path: pathlib.Path) -> dict[str, str]:
    """セーブの球団の見出しから、枠の ID → ゲームの表示の文字（team_display.read。app の順位表と同じ読み方）。読めなければ例外。"""
    import hspbs
    import team_display
    wram, _info = hspbs.load_wram(path)
    layout = hspbs.load_layout("PRG0")
    return {d.id: d.letter for d in team_display.read(wram, layout) if d.letter}


def standings_rows(standings: dict[str, dict], display: dict[str, str] | None = None) -> list[list[str]]:
    """リーグごとに勝率の順で並べた表の行（順位・球団・試・勝・敗・分・率・差）。球団は team_label の見せ方。"""
    rows: list[list[str]] = []
    for league in ("セ", "パ"):
        teams = [t for t in TEAMS if LEAGUE[t] == league and t in standings]
        if not teams:
            continue

        def pct(t: str) -> float:
            s = standings[t]
            return s["wins"] / max(1, s["wins"] + s["losses"])
        teams.sort(key=lambda t: (-pct(t), -standings[t]["wins"]))
        top = standings[teams[0]]
        for rank, t in enumerate(teams, 1):
            s = standings[t]
            gb = ((top["wins"] - s["wins"]) + (s["losses"] - top["losses"])) / 2
            rows.append([("Ｃ" if league == "セ" else "Ｐ") + str(rank).translate(FULLWIDTH), team_label(t, display), str(s["games"]), str(s["wins"]), str(s["losses"]),
                         "—" if s.get("draws") is None else str(s["draws"]), f"{pct(t):.3f}", "-" if rank == 1 else f"{gb:g}"])
    return rows


def progress_text(standings: dict[str, dict], team: str) -> str:
    s = standings.get(team)
    if not s:
        return "—"
    return f"{s['games']} 試合（{s['wins']} 勝 {s['losses']} 敗）"
