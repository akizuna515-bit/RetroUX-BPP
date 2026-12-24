"""bpp-data/1 の能力・編成の表（WI-0062・IO-2）。共通データモデル層の一部で、CSV の表現には依存しない。

値は保存データ層（hspbs.decode）の出力だけから作る。BP00 Export（bp00_export.py）と同じ decode を使うので、値は一致する
（試験 test_bpp_roster.py が BP00 テキストを Import 側の読み込みで読み戻して照らす）。

origin の区別：
- stored：保存されている値そのもの（回復・スタミナ指数・監督の 0/1 など）
- converted：保存値を記号・単位へ言い換えた値（能力の S〜E、球速 km/h、席・タイプの記号）。言い換えの根拠は hspbs_layout.json
- 意味の確かめられていない値（index_base、byte 15、球団の見出しの未解読のバイト）は、生のバイト（raw_hex）だけを出す
"""
from __future__ import annotations

import team_display
import velocity_param
from bpp_model import Column, _c, _row

POSITION_NAMES = {2: "捕", 3: "一", 4: "二", 5: "三", 6: "遊", 7: "左", 8: "中", 9: "右"}
DEF_KEYS = (("C", "def_c"), ("1", "def_1b"), ("2", "def_2b"), ("3", "def_3b"), ("S", "def_ss"), ("O", "def_of"))
MANAGER_KEYS = (("タ", "mgr_ta"), ("投", "mgr_to"), ("選", "mgr_sen"), ("打", "mgr_da"), ("バ", "mgr_ba"),
                ("エ", "mgr_e"), ("盗", "mgr_tou"), ("Ａ", "mgr_a"), ("抑", "mgr_yoku"))
MANAGER_CONF = {"投": "high-confidence", "選": "high-confidence", "抑": "high-confidence"}

def _grade(desc: str) -> str:
    return f"{desc}（S〜E の 6 段階。内部値からの言い換え）"


ROSTER_COLUMNS: dict[str, list[Column]] = {
    "players": [
        _c("player_key", "text", "-", "meta", "confirmed", "枠のキー＝球団コード-枠（00〜26）。選手の ID ではない"),
        _c("player_id", "text", "-", "meta", "-", "選手の ID。セーブに無いので常に空（missing: no_stable_id）"),
        _c("team_code", "text", "-", "meta", "confirmed", "球団コード"),
        _c("slot", "int", "-", "meta", "confirmed", "名前の欄の位置（0〜15 野手、16〜26 投手）"),
        _c("role", "text", "-", "meta", "confirmed", "fielder / pitcher"),
        _c("roster_group", "text", "-", "inferred", "confirmed",
           "starter（打順に入る野手）/ bench（控えの野手）/ pitcher。セ・リーグの枠 8 は 9 番が投手なので bench（BP00 Export と同じ扱い）。"
           "セ・リーグの変則の打順で 0 の枠は空（meaning_unresolved）"),
        _c("batting_order", "int", "番", "stored", "confirmed", "打順（1〜9）。先発の野手だけ"),
        _c("pitcher_rank", "int", "番目", "meta", "confirmed", "投手の並び（1＝エース 〜 11＝抑えの切り札）"),
        _c("name_fc", "text", "-", "stored", "confirmed", "名前（FC の文字。表に無い文字は {XX}）"),
    ],
    "lineup": [
        _c("team_code", "text", "-", "meta", "confirmed", "球団コード"),
        _c("batting_order", "int", "番", "meta", "confirmed", "打順（1〜9）"),
        _c("player_key", "text", "-", "meta", "confirmed", "その打順の野手の枠のキー。セ・リーグの 9 番（投手）は空（missing: decided_per_game）"),
        _c("position_raw", "int", "-", "stored", "confirmed", "保存されている守備位置の値（球団の見出し +05〜+0D）"),
        _c("position_bp00", "text", "-", "converted", "confirmed",
           "BP00 の守備位置（2＝捕〜9＝右、D＝DH、P＝投手）。値が 1〜8 の範囲外か、セ・リーグの変則の 0 のときは空（meaning_unresolved）で、"
           "position_raw だけが情報になる（BP00 Export は範囲外の値を数字のまま出すが、ここでは意味を推測しない）"),
        _c("position_name", "text", "-", "converted", "confirmed", "守備位置の名前（捕・一・二・三・遊・左・中・右・DH・投）"),
    ],
    "fielder_abilities": [
        _c("player_key", "text", "-", "meta", "confirmed", "枠のキー（00〜15）"),
        _c("team_code", "text", "-", "meta", "confirmed", "球団コード"),
        _c("slot", "int", "-", "meta", "confirmed", "名前の欄の位置"),
        _c("name_fc", "text", "-", "stored", "confirmed", "名前"),
        _c("bats", "text", "-", "converted", "confirmed", "打席（B＝両、R＝右、L＝左）"),
        _c("bat_type", "text", "-", "converted", "confirmed", "打撃のタイプ（S / P）"),
        *[_c(col, "text", "-", "converted", "confirmed", f"守備の適性 {pos}（S〜E、- は守れない）") for pos, col in DEF_KEYS],
        _c("arm", "text", "-", "converted", "confirmed", _grade("肩")),
        _c("run", "text", "-", "converted", "confirmed", _grade("走")),
        _c("eye", "text", "-", "converted", "confirmed", _grade("眼")),
        _c("record", "text", "-", "converted", "confirmed", _grade("実績")),
        _c("stamina", "text", "-", "converted", "confirmed", _grade("スタミナ")),
        _c("contact", "text", "-", "converted", "confirmed", _grade("巧")),
        _c("power", "text", "-", "converted", "confirmed", _grade("長打")),
        _c("clutch", "int", "-", "converted", "confirmed", "信（−2〜+5。内部値−2）"),
        _c("vs_left", "int", "-", "converted", "confirmed", "左（−2〜+5。内部値−2）"),
        _c("index_current", "int", "-", "converted", "high-confidence", "いまの打撃指数（byte 12×10＋byte 13÷10。画面の 3 人で一致。試合で変わる）"),
        _c("raw_hex", "text", "16 進", "stored", "-", "記録 16 バイトの生の値（byte 14 の基準の指数と byte 15 は意味が未確定なので、ここだけに残す）"),
        _c("source", "text", "-", "meta", "-", "WRAM の位置"),
    ],
    "pitcher_abilities": [
        _c("player_key", "text", "-", "meta", "confirmed", "枠のキー（16〜26）"),
        _c("team_code", "text", "-", "meta", "confirmed", "球団コード"),
        _c("slot", "int", "-", "meta", "confirmed", "名前の欄の位置"),
        _c("name_fc", "text", "-", "stored", "confirmed", "名前"),
        _c("throw", "text", "-", "converted", "confirmed", "投法（R＝右上、Ru＝右下、L＝左上、Lu＝左下）"),
        _c("pitch_type", "text", "-", "converted", "confirmed", "投球のタイプ（A・A+・B・B+・C・D）"),
        _c("speed_kmh", "int", "km/h", "converted", "confirmed", "球速＝120＋内部値×2"),
        _c("speed_kmh_modern_display", "int", "km/h", "converted", "confirmed",
           "現代球速表示の値＝speed_kmh＋補正値。補正値は書き出した時の設定（scripts/velocity_param.py、work/settings/velocity.json。"
           "既定 0）。表示・現代球速形式の BP00 と同じ値で、ゲームの内部の値は speed_kmh。ゲーム画面の表示の ON／OFF には依らない（WI-0093・WI-0094）"),
        _c("kire", "text", "-", "converted", "confirmed", _grade("切れ")),
        _c("control", "text", "-", "converted", "confirmed", _grade("制球")),
        _c("stability", "text", "-", "converted", "confirmed", _grade("安定")),
        _c("quality", "text", "-", "converted", "confirmed", _grade("質")),
        _c("technique", "text", "-", "converted", "confirmed", _grade("術")),
        _c("stamina", "text", "-", "converted", "confirmed", _grade("スタミナ")),
        _c("recovery", "int", "-", "stored", "confirmed", "回（試合後の回復の量。値そのもの）"),
        _c("stamina_index", "int", "-", "stored", "high-confidence", "いまのスタミナ指数（試合で変わる）"),
        _c("raw_hex", "text", "16 進", "stored", "-", "記録 8 バイトの生の値"),
        _c("source", "text", "-", "meta", "-", "WRAM の位置"),
    ],
    "managers": [
        _c("team_code", "text", "-", "meta", "confirmed", "球団コード"),
        _c("manager_name", "text", "-", "stored", "confirmed", "監督の名前"),
        *[c for item, key in MANAGER_KEYS for c in (
            _c(f"{key}_raw", "int", "-", "stored", MANAGER_CONF.get(item, "confirmed"), f"監督の「{item}」の保存値（0 / 1）"),
            _c(f"{key}_bp00", "int", "-", "converted", MANAGER_CONF.get(item, "confirmed"), f"監督の「{item}」の BP00 の値（+1 / −1。DIX-004 の言い換え）"))],
    ],
    "team_settings": [
        _c("team_code", "text", "-", "meta", "confirmed", "球団コード"),
        _c("lineup_raw_hex", "text", "16 進", "stored", "confirmed", "打順の守備位置 9 バイト（+05〜+0D）"),
        _c("header_raw_hex", "text", "16 進", "stored", "-", "見出し +00〜+04（意味は未解読。+03 は先発ローテーションの位置の候補で HYPOTHESIS）"),
        _c("display_letter", "text", "-", "converted", "high-confidence",
           "ゲームの表示の文字（見出し +01。A＝0〜Z＝25、Bu＝26）。team_code（枠の ID）とは別の項目で、照合には使わない。"
           "27 以上は未確認なので空（missing: meaning_unresolved）。読み書きは scripts/team_display.py（2026-12-02）"),
        _c("reserved_raw_hex", "text", "16 進", "stored", "-", "見出し +17〜+1B（意味は未解読。初期値はすべて 0）"),
    ],
}


def _key(code: str, slot: int) -> str:
    return f"{code}-{slot:02d}"


def _src(source: dict) -> str:
    return f"{source['wram_bank']}:{source['cpu']}"


def lineup_rows(team: dict) -> tuple[list[dict], dict[int, int], set[int], list[str]]:
    """打順の表、枠 → 打順の対応、先発かどうかが未確認の枠。BP00 Export の ordered_fielders と同じ読み方。

    セ・リーグで 9 番以外に 0 がある変則の打順では、0 の枠を先発とも控えとも決めない（ordered_fielders はその枠に
    先発の記号を付けない。ここでは推測を避けて、先発／控えと打順を meaning_unresolved にする）。"""
    code, lineup, league = team["code"], team["lineup_raw"], team["league"]
    warnings: list[str] = []
    rows, order_of_slot, unresolved_slots = [], {}, set()
    regular_central = league == "central" and lineup[8] == 0 and 0 not in lineup[:8]
    if league == "central" and not regular_central:
        warnings.append(f"{code}：セ・リーグで投手の打順が 9 番以外。0 の意味が未確認なので、その打順は生の値だけを出す")
    for k, v in enumerate(lineup):
        miss: dict[str, str] = {}
        values = {"team_code": code, "batting_order": k + 1, "position_raw": v}
        if league == "central" and v == 0:
            if regular_central:
                values.update({"position_bp00": "P", "position_name": "投"})
                miss["player_key"] = "decided_per_game"
            else:
                values["player_key"] = _key(code, k)
                miss.update({"position_bp00": "meaning_unresolved", "position_name": "meaning_unresolved"})
                unresolved_slots.add(k)
        elif v == 0:  # パ・リーグの 0 は DH
            values.update({"player_key": _key(code, k), "position_bp00": "D", "position_name": "DH"})
            order_of_slot[k] = k + 1
        else:
            values.update({"player_key": _key(code, k), "position_bp00": str(v + 1), "position_name": POSITION_NAMES.get(v + 1)})
            if v + 1 not in POSITION_NAMES:
                miss.update({"position_bp00": "meaning_unresolved", "position_name": "meaning_unresolved"})
            order_of_slot[k] = k + 1
        rows.append(_row(ROSTER_COLUMNS["lineup"], values, miss))
    return rows, order_of_slot, unresolved_slots, warnings


def build_roster(model: dict, velocity_offset: int | None = None) -> dict:
    """hspbs.decode の出力から、能力・編成の表を作る。velocity_offset は球速の補正値（省くと velocity_param の設定）。"""
    offset = velocity_param.load_offset() if velocity_offset is None else velocity_param.validate_offset(velocity_offset)
    out: dict[str, list[dict]] = {k: [] for k in ROSTER_COLUMNS}
    warnings: list[str] = []
    for t in model["teams"]:
        code = t["code"]
        rows, order_of_slot, unresolved_slots, w = lineup_rows(t)
        out["lineup"] += rows
        warnings += w
        for f in t["fielders"]:
            slot = f["slot"]
            group = "starter" if slot in order_of_slot else "bench"
            miss = {"player_id": "no_stable_id", "pitcher_rank": "not_applicable"}
            if slot in unresolved_slots:
                group = None
                miss.update({"roster_group": "meaning_unresolved", "batting_order": "meaning_unresolved"})
            elif group == "bench":
                miss["batting_order"] = "not_applicable"
            out["players"].append(_row(ROSTER_COLUMNS["players"], {
                "player_key": _key(code, slot), "team_code": code, "slot": slot, "role": "fielder", "roster_group": group,
                "batting_order": order_of_slot.get(slot), "name_fc": f["name"]}, miss))
            values = {"player_key": _key(code, slot), "team_code": code, "slot": slot, "name_fc": f["name"],
                      "bats": f["bats"], "bat_type": f["type"],
                      **{col: f["defense"][pos] for pos, col in DEF_KEYS},
                      **{k: f[k] for k in ("arm", "run", "eye", "record", "stamina", "contact", "power", "clutch", "vs_left",
                                           "index_current")},
                      "raw_hex": f["raw"], "source": _src(f["source"])}
            out["fielder_abilities"].append(_row(ROSTER_COLUMNS["fielder_abilities"], values, {}))
        for p in t["pitchers"]:
            slot = p["slot"]
            out["players"].append(_row(ROSTER_COLUMNS["players"], {
                "player_key": _key(code, slot), "team_code": code, "slot": slot, "role": "pitcher", "roster_group": "pitcher",
                "pitcher_rank": slot - 15, "name_fc": p["name"]},
                {"player_id": "no_stable_id", "batting_order": "not_applicable"}))
            values = {"player_key": _key(code, slot), "team_code": code, "slot": slot, "name_fc": p["name"],
                      "throw": p["throw"], "pitch_type": p["type"], "speed_kmh": p["speed"],
                      "speed_kmh_modern_display": p["speed"] + offset,
                      **{k: p[k] for k in ("kire", "control", "stability", "quality", "technique", "stamina", "recovery",
                                           "stamina_index")},
                      "raw_hex": p["raw"], "source": _src(p["source"])}
            out["pitcher_abilities"].append(_row(ROSTER_COLUMNS["pitcher_abilities"], values, {}))
        mvals = {"team_code": code, "manager_name": t["manager"]["name"]}
        for item, key in MANAGER_KEYS:
            flag = t["manager"]["flags"][item]
            mvals[f"{key}_raw"], mvals[f"{key}_bp00"] = flag["raw"], flag["bp00"]
        out["managers"].append(_row(ROSTER_COLUMNS["managers"], mvals, {}))
        shown = team_display.letter_of(bytes.fromhex(t["header_unknown"])[team_display.OFFSET])
        out["team_settings"].append(_row(ROSTER_COLUMNS["team_settings"], {
            "team_code": code, "lineup_raw_hex": bytes(t["lineup_raw"]).hex(" "), "header_raw_hex": t["header_unknown"],
            "display_letter": shown, "reserved_raw_hex": t["header_reserved_raw"]},
            {} if shown is not None else {"display_letter": "meaning_unresolved"}))
    out["warnings"] = warnings
    out["velocity_offset"] = offset  # 表ではない。speed_kmh_modern_display に使った補正値（bpp_export が manifest に書く）
    return out
