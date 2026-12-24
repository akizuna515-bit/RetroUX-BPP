"""正史・巻き戻しの管理の最小実装（WI-0020）。観測ログ（bpb-event/1）から、timeline のつながりと「いまの流れ」を組み立てる。

    python -X utf8 -I scripts/bpb_canon.py <セッションのログ.jsonl> ...    （古い順に並べ替えて読み、つながりと現在の状態を JSON で出す）

3 つを分ける（docs/design/canon.md）:
1. 観測ログ：セッションが追記した JSONL。ここでは読むだけで、消さない・書き換えない。
2. 現在の有効状態：いまの流れの最後の timeline で、最後に観測した順位表（WRAM から読んだ値）。ログの試合を足し上げて作らない。
3. 年度アーカイブ：年度の確定のときに作る（未実装。canon.md §6 に項目だけ決めた）。

timeline（ノード＝セッション×timeline）のつながり（親とその切れ目のフレーム）の根拠と確度:
- state_hash      読み込んだステートの状態ハッシュ（FRAM・RAM・WRAM）が、それまでに保存した・読み込んだステートの状態ハッシュと一致 → CONFIRMED
- file_sha256   ステートのファイルの SHA-256 が一致（状態ハッシュの無い古い保存の記録と比べるとき） → CONFIRMED
- battery_sav   セッションの開始時の .sav の SHA-256 が、前のセッションが最後に書いた .sav と一致 → CONFIRMED（WRAM の続き）
- frame_only    状態ハッシュの無い古いログで、同じセッションの直前の timeline の保存・開始のフレームと一致 → PROBABLE
- none          どれも無い → UNRESOLVED（つながりを決めない。いまの流れはここで切れる）
- origin        記録の始まり（最初のセッションの開始）。それより前は分からないが、切れ目とはしない
読み込んだステートの状態ハッシュがあるのに一致しないときは、フレームが同じでもつながりとしない（同じフレームで中身の違う状態があるため。
work/research/canon/same_frame の実験、2026-10-27）。正史はここでは決めない（canon＝unresolved のまま）。
"""

from __future__ import annotations

import argparse
import json
import pathlib
import sys
from dataclasses import asdict, dataclass, field, replace

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import bpb_log  # noqa: E402

Node = tuple[str, int]   # (session_id, timeline)


def state_hash(d: dict) -> str | None:
    """状態ハッシュ。2026-10-27 のログは state_fp という名前で書いたので、それも読む（ログは書き換えない）。"""
    return d.get("state_hash") or d.get("state_fp")
LOAD_FAILED = "ステートの読込みの操作はあったが、状態は変わらなかった"


@dataclass(frozen=True)
class Point:
    """ある timeline のあるフレームに、ある状態があったという記録（保存・読込みの開始・.sav の書込み）。"""
    node: Node
    frame: int | None
    kind: str          # save / start / battery
    state_hash: str | None = None
    file_sha256: str | None = None
    wram_sha256: str | None = None
    time: str = ""


@dataclass(frozen=True)
class Edge:
    child: Node
    parent: Node | None
    cut_frame: int | None     # 親のこのフレームまでを引き継ぐ。None は親の最後まで（.sav による続き）
    evidence: str
    confidence: str
    detail: str
    standings_consistent: bool | None = None


@dataclass(frozen=True)
class GameObs:
    node: Node
    frame: int | None
    time: str
    score: str
    confidence: str
    draw: bool


@dataclass
class Lineage:
    """観測ログを 1 件ずつ受け取り、つながりを組み立てる（UI は 1 件ずつ、レポートはまとめて使う）。"""
    points: list[Point] = field(default_factory=list)
    edges: dict[Node, Edge] = field(default_factory=dict)
    games: list[GameObs] = field(default_factory=list)
    standings: dict[Node, list[dict]] = field(default_factory=dict)
    load_failures: list[dict] = field(default_factory=list)
    sessions: list[str] = field(default_factory=list)
    current: Node | None = None
    # 年度の始まり（利用者が示したノード。WI-0024）。示されていれば、つながりはここで止め、ここを記録の始まりとして扱う
    origin: Node | None = None
    _pending_load: dict | None = None
    _last_hook_save: tuple[str, int] | None = None

    # --- 取り込み ---
    def feed(self, ev: dict) -> Node | None:
        """1 件を取り込み、新しい timeline が始まったらそのノードを返す。"""
        sid, et, p = ev.get("session_id"), ev.get("event_type"), ev.get("payload") or {}
        tl, frame, t = ev.get("timeline"), ev.get("frame"), ev.get("timestamp", "")
        if not sid or not isinstance(tl, int):
            return None
        node = (sid, tl)
        started = None
        if sid not in self.sessions:
            self.sessions.append(sid)
            started = (sid, 0)
            self.current = started
            self.start_power_on(started, (ev.get("input") or {}).get("save_sha256"), t)
        if et == "system.savestate_saved":
            if p.get("how") == "fceux" and isinstance(frame, int):
                self._last_hook_save = (sid, frame)
            elif p.get("sha256") or state_hash(p):
                f = p.get("state_frame")
                if not isinstance(f, int) and self._last_hook_save and self._last_hook_save[0] == sid:
                    f = self._last_hook_save[1]   # 状態ハッシュの無い古いログ：直前のフックのフレーム
                self.points.append(Point(node, f, "save", state_hash(p), p.get("sha256"), p.get("wram_sha256"), t))
        elif et == "system.savestate_loaded":
            self._pending_load = p.get("loaded_state") or {}
        elif et == "system.rollback_detected":
            new = (sid, p["timeline"] if isinstance(p.get("timeline"), int) else tl)
            self.start_load(self.current, new, p.get("to_frame"), self._pending_load, t)
            self._pending_load = None
            self.current = started = new
        elif et == "system.warning" and LOAD_FAILED in str(p.get("message")):
            self.load_failures.append({"node": node, "time": t})
        elif et == "system.battery_save_written" and p.get("sha256"):
            self.points.append(Point(node, None, "battery", wram_sha256=p["sha256"], time=t))
        elif et == "pennant.game_finished":
            self.games.append(GameObs(node, frame, t[11:19], p.get("score") or "?", ev.get("confidence") or "?", bool(p.get("draw"))))
        elif et == "pennant.standings_observed" and p.get("games"):
            self.standings.setdefault(node, []).append({"frame": frame, "time": t, "total_games": p.get("total_games"),
                                                        "role": p.get("role"), "games": p["games"], "wins": p["wins"],
                                                        "losses": p["losses"], "draws": p.get("draws")})
            edge = self.edges.get(node)
            if edge and edge.standings_consistent is None and p.get("role") == "baseline":
                self.edges[node] = self.check_standings(edge, p.get("total_games"))
        return started

    def start_power_on(self, node: Node, sav_sha: str | None, t: str) -> None:
        """セッションの開始（電源を入れた状態）。.sav が前のセッションの最後の書込みと同じなら、その続き。"""
        self.points.append(Point(node, 0, "start", wram_sha256=sav_sha, time=t))
        prev = [q for q in self.points if q.kind == "battery" and q.node[0] != node[0]]
        if sav_sha and prev and prev[-1].wram_sha256 == sav_sha:
            self.edges[node] = Edge(node, prev[-1].node, None, "battery_sav", "CONFIRMED",
                                    f"開始時の .sav（{sav_sha[:12]}）が、前のセッションの最後の .sav の書込みと一致")
        elif sav_sha and prev:
            self.edges[node] = Edge(node, None, None, "none", "UNRESOLVED",
                                    f"開始時の .sav（{sav_sha[:12]}）が、前のセッションの最後の書込み（{(prev[-1].wram_sha256 or '?')[:12]}）と違う")
        elif not sav_sha and len(self.sessions) > 1:
            self.edges[node] = Edge(node, None, None, "none", "UNRESOLVED",
                                    ".sav が無い状態で起動した（ゲームが ROM から初期化した新しいデータ）。前のセッションとはつながらない")
        elif len(self.sessions) > 1:
            self.edges[node] = Edge(node, None, None, "none", "UNRESOLVED",
                                    "前のセッションに .sav の書込みの記録が無い（途中で終わった可能性）ので、続きかどうか分からない")
        else:
            # 記録の始まり。これより前の経過は分からないが、つながりの切れ目ではない
            self.edges[node] = Edge(node, None, None, "origin", "UNRESOLVED", "記録の始まり（読み込んだ最初のセッション）")

    def start_load(self, prev: Node | None, node: Node, to_frame: int | None, loaded: dict | None, t: str) -> None:
        """ステートの読込みで node が始まった。読み込んだ状態を、それまでの記録と照らして親を決める。"""
        loaded = loaded or {}
        self.edges[node] = self.match_parent(prev, node, to_frame, loaded)
        self.points.append(Point(node, to_frame, "start", state_hash(loaded), loaded.get("file_sha256"), loaded.get("wram_sha256"), t))

    def match_parent(self, prev: Node | None, node: Node, to_frame: int | None, loaded: dict) -> Edge:
        if state_hash(loaded):
            # 一致しても、その点のフレームが分からなければ切れ目を決められない（None は「親の最後まで」の意味なので使わない）
            fp_hits = [q for q in self.points if q.state_hash == state_hash(loaded) and q.node != node]
            sha_hits = [q for q in self.points if q.file_sha256 and q.file_sha256 == loaded.get("file_sha256") and q.node != node]
            if (fp_hits or sha_hits) and not any(isinstance(q.frame, int) for q in fp_hits + sha_hits):
                return Edge(node, None, None, "none", "UNRESOLVED", "読み込んだ状態は記録の保存と一致したが、その保存のフレームが分からない（切れ目を決められない）")
            hits = [q for q in fp_hits if isinstance(q.frame, int)]
            if hits:
                q = hits[-1]
                return Edge(node, q.node, q.frame, "state_hash", "CONFIRMED",
                            f"読み込んだステートの状態ハッシュが、{'保存' if q.kind == 'save' else '読込み'}（{q.time[11:19]}、フレーム {q.frame}）と一致")
            hits = [q for q in sha_hits if isinstance(q.frame, int)]
            if hits:
                q = hits[-1]
                return Edge(node, q.node, q.frame, "file_sha256", "CONFIRMED",
                            f"読み込んだファイルの SHA-256 が、保存（{q.time[11:19]}、フレーム {q.frame}）のときと一致")
            return Edge(node, None, None, "none", "UNRESOLVED",
                        f"読み込んだ状態（フレーム {loaded.get('frame')}）の状態ハッシュが、記録のどの状態とも一致しない（別のところで作ったステートの可能性）")
        if loaded.get("error"):
            reason = f"読み込んだステートの状態ハッシュが取れない（{loaded['error']}）"
        else:
            reason = "読み込んだステートの状態ハッシュの記録が無い（古いログ）"
        if prev and prev[0] == node[0] and isinstance(to_frame, int):
            same = [q for q in self.points if q.node == prev and q.frame == to_frame and q.kind in ("save", "start")]
            if same:
                return Edge(node, prev, to_frame, "frame_only", "PROBABLE",
                            f"{reason}。同じセッションの直前の timeline の{'保存' if same[-1].kind == 'save' else '開始'}とフレーム {to_frame} が一致")
        return Edge(node, None, None, "none", "UNRESOLVED", f"{reason}。つながりを示す記録が無い")

    def check_standings(self, edge: Edge, total: int | None) -> Edge:
        """読込み後の最初の順位表の試合数の合計が、親の切れ目までの最後の観測と同じか（補強の材料。確度は上げない）。"""
        if edge.parent is None or edge.cut_frame is None or not isinstance(total, int):
            return edge
        before = [s for s in self.standings.get(edge.parent, []) if isinstance(s["frame"], int) and s["frame"] <= edge.cut_frame]
        if not before:
            return edge
        return replace(edge, standings_consistent=before[-1]["total_games"] == total)

    # --- 問い合わせ ---
    def chain(self, node: Node | None = None) -> list[Edge]:
        """node（既定はいま）から親をたどったつながり。根（親の無いもの）で止まる。"""
        out, seen, n = [], set(), node or self.current
        while n and n in self.edges and n not in seen:
            seen.add(n)
            e = self.edges[n]
            out.append(e)
            if n == self.origin:
                break        # 年度の始まりより前はたどらない
            n = e.parent
        return out

    def line(self) -> list[tuple[Node, int | None]]:
        """いまの流れに入るノードと、そのノードのどのフレームまでが流れか（None は最後まで）。
        切れ目のフレームは、そのノード（親）のフレームの数え方での値なので、ホップごとに置き換える（混ぜない）。"""
        out: list[tuple[Node, int | None]] = [(self.current, None)] if self.current else []
        for e in self.chain():
            if e.parent is None or e.child == self.origin:
                break
            out.append((e.parent, e.cut_frame))
        return out

    @staticmethod
    def within(frame: int | None, limit: int | None) -> bool:
        return limit is None or (isinstance(frame, int) and frame <= limit)

    def on_current_line(self, node: Node | None, frame: int | None) -> bool:
        """node・frame の出来事が、いまの流れ（つながりをたどった先まで）に入っているか。"""
        if node is None or self.current is None:
            return True
        return any(n == node and self.within(frame, limit) for n, limit in self.line())

    def project(self) -> dict:
        """現在の有効状態。順位はいまの timeline（無ければつながりの先）で最後に観測した値で、試合を足し上げない。"""
        standings, source = None, None
        for n, limit in self.line():
            seen = [s for s in self.standings.get(n, []) if self.within(s["frame"], limit)]   # 切れ目より後（捨てた側）は使わない
            if seen:
                standings, source = seen[-1], n
                break
        chain = self.chain()
        # 根が記録の始まり（または利用者が示した年度の始まり）なら、つながりの確度で proven / probable。
        # 根が切れ目（状態ハッシュの合わない読込み・.sav の不一致）、または年度の始まりに届かなければ unresolved
        if self.origin is not None:
            reached = bool(chain) and chain[-1].child == self.origin
            links = [e for e in chain if e.child != self.origin]
        else:
            reached = bool(chain) and chain[-1].evidence == "origin"
            links = [e for e in chain if e.parent]
        if not reached:
            status = "unresolved"
        elif all(e.confidence == "CONFIRMED" for e in links):
            status = "proven"
        else:
            status = "probable"
        on = [g for g in self.games if self.on_current_line(g.node, g.frame)]
        return {"current": self.current, "standings": standings, "standings_node": source,
                "chain": [asdict(e) for e in chain], "line_status": status, "canon": "unresolved",
                "games_on_line": [asdict(g) for g in on], "games_off_line": [asdict(g) for g in self.games if g not in on],
                "load_failures": self.load_failures, "origin": self.origin, "origin_reached": reached}


def build(logs: list[pathlib.Path]) -> Lineage:
    """ログを開始の古い順に読み込む（セッションをまたいだつながりは、前のセッションを先に読まないと決められない）。"""
    sessions = [bpb_log.read(p) for p in logs]
    sessions = sorted((s for s in sessions if s), key=lambda s: s[0].get("timestamp", ""))
    lin = Lineage()
    for evs in sessions:
        for ev in evs:
            lin.feed(ev)
    return lin


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("logs", nargs="+", type=pathlib.Path)
    args = ap.parse_args()
    lin = build([p for p in args.logs if "lua_events" not in p.name])
    print(json.dumps(lin.project(), ensure_ascii=False, indent=1, default=list))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
