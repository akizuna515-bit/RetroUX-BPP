-- 試遊の FCEUX に常駐し、ターボ進行パネル（scripts/turbo_panel.py）の指示で公式戦をターボで進める（WI-0088、2026-12-06）。
-- 指示が無いあいだは何も押さず、速度も変えない（通常の試遊と同じ）。
--
-- 画面の判定と A を押す画面は work/research/ability-rom/lua/season_driver.lua（WI-0026・0037・0053）と同じ：
--   公式戦のメニュー（カーソルが公式戦）・対戦カード・結果の画面が 30 フレーム変わらないときだけ、40 フレームごとに A を押す。
--   優勝の決定の画面（5 つの値の組 0/250/5/1/32）は 600 フレーム変わらないときだけ A（docs/50-playbook.md の 11）。
-- 試合数の数え方（high-confidence。work/research/turbo/probe_state.py で 3 つのセーブの合計が既知の試合数と一致、2026-12-06）：
--   $62E8＝1 球団の日程の試合数（30・60・130）、$62E9＝終わった日の数（1 日＝全球団が 1 試合ずつ、6 試合）、
--   $62EA＝その日に終わった試合の数（0〜5）。リーグ全体の消化＝$62E9×6＋$62EA。$62E7 の bit7＝日本シリーズ。
--   値は WRAM バンク 0 にあるので、署名 SONO（$62E0）が見えるときだけ読む。
-- 止まる所：対戦カードか公式戦のメニュー（試合と試合の間）。試合の途中では止まらない（停止の指示は今の試合の結果の後で効く）。
-- シーズン終了まで：最後の試合の後、成績表を 1 回開いて順位表に最終戦を入れ、メニューに戻る（docs/50-playbook.md の 24）。
--
-- 環境変数：BPB_TURBO_DIR（指示と状態のファイルの場所。無ければ BPB_OUT）
--   試験用：BPB_TURBO_TEST_BOOT（起動の手順の差し替え。下の BOOT）、BPB_TURBO_AUTOSTART=season|games:<N>|boot（起動の手順の後に自動で始める。boot は起動の手順だけ）、BPB_TURBO_EXIT=1（終わったら emu.exit）、
--           BPB_TURBO_TEST_STOP_AT=<回数>（結果の画面をその回数見たら停止の指示と同じ扱いにする）
-- ファイル：command.txt（パネルが書く。seq=<番号>・action=start|stop・mode=season|games・target=<1 球団の試合数>）、
--           status.json（このスクリプトが書く）、turbo_log.txt（追記）

local DIR = os.getenv("BPB_TURBO_DIR") or os.getenv("BPB_OUT")
assert(DIR, "BPB_TURBO_DIR がありません")
local AUTOSTART = os.getenv("BPB_TURBO_AUTOSTART")
local AUTOEXIT = os.getenv("BPB_TURBO_EXIT") == "1"
local TEST_STOP_AT = tonumber(os.getenv("BPB_TURBO_TEST_STOP_AT") or "")
local TEST_SHOT = tonumber(os.getenv("BPB_TURBO_TEST_SHOT") or "")  -- 試験用：試合中、このフレームごとに画面を撮る（24 枚まで）
local test_shots = 0  -- 試験用：結果の画面をこの回数見たら停止の指示を出す
local STABLE, EVERY, PENNANT_KEY, PENNANT_WAIT = 30, 40, "0/250/5/1/32", 600
local WATCHDOG = 18000  -- ターボ中に同じ画面（5 つの値の組）がこのフレーム数続いたら、止めて通常の速度に戻す
local MODE_NAMES = { [0] = "MAN", [1] = "COM", [2] = "SKP" }

-- 球速の表示（WI-0093・WI-0094）：modern＝現代球速表示（内部＋補正値、既定）、original＝オリジナル。
-- 表示の ON／OFF は display.txt（velocity=modern|original）。補正値は scripts/velocity_param.py の設定ファイル
-- work/settings/velocity.json（Import／Export の画面・パネル・CLI のどこで変えても同じファイル）を 30 フレームごとに読む。
-- 試験では環境変数 BPB_VELOCITY_OFFSET が優先。どちらも無ければ display.txt の offset=。このファイルに数字を書かない。
-- 補正値が無いあいだは足さない（オリジナルと同じ表示。状態に「補正値が未設定」と出る）。
-- BPB_VELOCITY_DISPLAY=off なら差し替えを付けない（試験用）。表示の処理の A レジスタだけを変え、試合の計算・セーブには触れない
local LUA_DIR = debug.getinfo(1, "S").source:match("^@(.*[\\/])") or ""
local VD = dofile(LUA_DIR .. "velocity_display.lua")
local SETTINGS = LUA_DIR .. "../../work/settings/velocity.json"
local VMODE_ENV = os.getenv("BPB_VELOCITY_DISPLAY") or "modern"
local vmode = (VMODE_ENV == "original") and "original" or "modern"
local OFFSET_ENV = tonumber(os.getenv("BPB_VELOCITY_OFFSET") or "")
local voffset = OFFSET_ENV
if VMODE_ENV ~= "off" then VD.install(function() return vmode end, function() return voffset end) else vmode = "off" end
local function read_file(path)
  local f = io.open(path, "r")
  if not f then return nil end
  local text = f:read("*a") or ""
  f:close()
  return text
end
local function read_display()
  local text = read_file(DIR .. "/display.txt") or ""
  local v = text:match("velocity%s*=%s*(%a+)")
  if vmode ~= "off" and (v == "modern" or v == "original") then vmode = v end
  if OFFSET_ENV then return end
  local s = tonumber(((read_file(SETTINGS) or ""):match('"offset"%s*:%s*(%d+)')) or "")
  voffset = s or tonumber(text:match("offset%s*=%s*(%d+)") or "") or voffset
end

local logf = io.open(DIR .. "/turbo_log.txt", "a")
local function log(msg)
  if logf then logf:write(os.date("%Y-%m-%d %H:%M:%S ") .. msg .. "\n") logf:flush() end
end

local function classify()
  local fb, s31, s45 = memory.readbyte(0x00FB), memory.readbyte(0x0031), memory.readbyte(0x0045)
  local s301, s372 = memory.readbyte(0x0301), memory.readbyte(0x0372)
  local key = string.format("%d/%d/%d/%d/%d", fb, s31, s45, s301, s372)
  local name = "unknown"
  if s372 == 2 then
    name = "in_game"
  elseif s372 == 3 and s301 == 16 then
    -- メニューの「終了」の状態（メニューで B。「リセットボタンを押しながら電源を切ってください」が出て、下のメニューは見えたまま）は
    -- $31＝226。カーソルは動き、A で選んだ項目が開く（公式戦なら対戦カード）ので、メニューとして扱う（WI-0116、2026-12-22。
    -- 実機の記録 work/logs/ui/20261222-070629 の $31＝226・$45＝1 と、隔離環境でメニューの B から同じ値・公式戦で A → $31＝46 を観測。high-confidence）
    if (s31 == 145 or s31 == 226) and fb == 15 then
      name = (s45 == 4) and "menu_official" or "menu_other"
    elseif s31 == 46 and (fb == 0 or fb == 15) then   -- $45 は公式戦では 0、日本シリーズでは 4・8 を観測（WI-0117、2026-12-22）
      name = "card"
    elseif s31 == 12 then
      name = "league_data"
    elseif s31 == 72 or s31 == 88 then
      name = "schedule"
    elseif s31 == 112 then
      name = "confirm_dialog"
    end
  elseif s372 == 32 and s301 == 64 and s31 == 136 and fb == 7 then
    name = "result"
  end
  return name, key, s45
end

-- WRAM バンク 0 の値（署名が見えないときは nil）
local function season()
  if memory.readbyte(0x62E0) ~= 0x53 or memory.readbyte(0x62E1) ~= 0x4F or memory.readbyte(0x62E2) ~= 0x4E
     or memory.readbyte(0x62E3) ~= 0x4F then
    return nil
  end
  local s = { e7 = memory.readbyte(0x62E7), e8 = memory.readbyte(0x62E8), e9 = memory.readbyte(0x62E9), ea = memory.readbyte(0x62EA),
              games = {}, modes = {} }
  for i = 0, 11 do
    s.games[i + 1] = memory.readbyte(0x6200 + 16 * i)
    s.modes[i + 1] = memory.readbyte(0x6303 + 0x200 * i)
  end
  s.series = (s.e7 >= 0x80)
  -- 日本シリーズの決着：$62E7 の bit6（WI-0117。5 試合で決着したとき $62E7 は 0x80 → 0xC5。1 回の観測なので high-confidence）
  s.series_done = s.series and (math.floor(s.e7 / 64) % 2 == 1)
  s.total = s.e9 * 6 + s.ea
  return s
end

-- 状態
local st = { state = "idle", message = "待機中", seq = -1, mode = "", target = 0, target_total = 0,
             start_total = 0, results = 0, phase = "" }
local frame, key_since, last_key, last_name, last_press = 0, 0, nil, nil, -1000
local run_since = 0   -- 進行を始めたフレーム。見張りは「画面が変わってから」と「始めてから」の遅いほうから数える（WI-0122）
local last_season = nil
local fin = { step = 0, since = 0, presses = 0 }
local seek = { presses = 0, message = "" }   -- message：合わせ終わったら出す進行中の文言

local function jstr(s)
  local t = tostring(s):gsub("\\", "\\\\"):gsub('"', '\\"'):gsub("%c", " ")  -- 改行などの制御文字は空白に（JSON を壊さない）
  return '"' .. t .. '"'
end
local function jlist(t)
  local p = {}
  for i, v in ipairs(t or {}) do p[i] = tostring(v) end
  return "[" .. table.concat(p, ",") .. "]"
end

local status_fail = 0
local function write_status(name)
  local s = last_season
  local parts = {
    '"state":' .. jstr(st.state), '"message":' .. jstr(st.message), '"seq":' .. st.seq, '"mode":' .. jstr(st.mode),
    '"target_per_team":' .. st.target, '"target_total":' .. st.target_total, '"start_total":' .. st.start_total,
    '"results_seen":' .. st.results, '"phase":' .. jstr(st.phase), '"screen":' .. jstr(name), '"frame":' .. frame,
    '"time":' .. jstr(os.date("%Y-%m-%d %H:%M:%S")),
    '"velocity_display":' .. jstr(vmode), '"velocity_offset":' .. (voffset and tostring(voffset) or 'null'), '"velocity_hits":{"game":' .. VD.hits.game .. ',"ability":' .. VD.hits.ability .. '}',
  }
  if s then
    local mn = {}
    for i, v in ipairs(s.modes) do mn[i] = jstr(MODE_NAMES[v] or ("?" .. v)) end
    parts[#parts + 1] = '"season":{"e7":' .. s.e7 .. ',"scheduled_per_team":' .. s.e8 .. ',"days_done":' .. s.e9 ..
      ',"games_in_day":' .. s.ea .. ',"league_total_done":' .. s.total .. ',"series":' .. tostring(s.series) ..
      ',"series_done":' .. tostring(s.series_done) ..
      ',"standings_games":' .. jlist(s.games) .. ',"team_modes":[' .. table.concat(mn, ",") .. "]}"
  end
  local tmp = DIR .. "/status.tmp"
  local f = io.open(tmp, "w")
  if not f then return end
  f:write("{" .. table.concat(parts, ",") .. "}\n")
  f:close()
  os.remove(DIR .. "/status.json")
  if not os.rename(tmp, DIR .. "/status.json") then  -- パネルが読んでいて置き換えられないときは、次の回に書く
    status_fail = status_fail + 1
  end
end

local function read_command()
  local f = io.open(DIR .. "/command.txt", "r")
  if not f then return nil end
  local c = {}
  for line in f:lines() do
    local k, v = line:match("^%s*([%w_]+)%s*=%s*(.-)%s*$")
    if k then c[k] = v end
  end
  f:close()
  c.seq = tonumber(c.seq or "")
  return c
end

local function finish(state, message)
  emu.speedmode("normal")
  st.state, st.message, st.phase = state, message, ""
  log(string.format("%s: %s（結果の画面 %d 回、frame %d）", state, message, st.results, frame))
end

local NOT_MENU = "ゲームのメニュー（リーグデータ・日程表・公式戦などが並ぶ画面）に戻ってから押してください"
local SEEK_LIMIT = 12   -- カーソルを公式戦へ動かすときに押す回数の上限（6 項目なので、押し損じがあっても足りる数）

-- 始める前の確認（利用者の設定は変えない。MAN の球団があれば断る）
-- メニューでカーソルが公式戦に無ければ、公式戦まで動かしてから始める（phase＝seek。WI-0116 の依頼）
local function try_start(cmd, name)
  local s = season()
  if not s then return finish("error", NOT_MENU) end
  if s.series_done then return finish("error", "日本シリーズは終わっています") end
  if s.series and cmd.mode ~= "season" then
    return finish("error", "日本シリーズ中は「シーズン終了まで進める」で、日本シリーズの最後まで進めます")
  end
  if s.e8 < 1 or s.e8 > 200 or s.e9 > s.e8 or s.ea > 5 then
    return finish("error", string.format("日程を読み取れませんでした。日程表を確認してください（%d・%d・%d）", s.e8, s.e9, s.ea))
  end
  if name ~= "menu_official" and name ~= "card" and name ~= "menu_other" then
    return finish("error", NOT_MENU)
  end
  local man, com = 0, 0
  for _, m in ipairs(s.modes) do
    if m == 0 then man = man + 1 elseif m == 1 then com = com + 1 end
  end
  if man > 0 then
    return finish("error", string.format("MAN の球団が %d 球団あります。MAN の試合は自分で操作するため、進められません", man))
  end
  local season_total = s.e8 * 6
  local target
  if s.series then   -- 日本シリーズ：決着するまで（$62E7 の bit6）。1 日＝1 試合なので、試合数の目標は使わない
    st.mode, st.target, st.target_total, st.start_total, st.results = "series", s.e8, s.e8, s.e9, 0
    st.state = "running"
    st.message = string.format("進行中：日本シリーズの最後まで（%d 試合終了）", s.e9)
    log(string.format("start mode=series done=%d of %d", s.e9, s.e8))
  elseif cmd.mode == "season" then
    target = s.e8
  else
    target = tonumber(cmd.target or "")
    if not target or target < 1 or target > s.e8 then
      return finish("error", string.format("試合数は 1〜%d で指定してください", s.e8))
    end
  end
  if not s.series then
    if target * 6 <= s.total then
      return finish("error", string.format("すでに各球団 %d 試合以上を終えています（指定は開幕からの試合数です）", target))
    end
    st.mode, st.target, st.target_total, st.start_total, st.results = cmd.mode, target, target * 6, s.total, 0
    st.state = "running"
    st.message = string.format("進行中：各球団 %d 試合目まで（COM の球団の試合は画面に表示されるので時間がかかります）", target)
    log(string.format("start mode=%s target=%d start_total=%d season_total=%d com=%d", cmd.mode, target, s.total, season_total, com))
  end
  run_since = frame   -- WI-0122：メニューで待っていた時間を見張りに数えない（5 分以上待ってから始めると、すぐ止まっていた）
  if name == "menu_other" then
    st.phase, seek.presses, seek.message = "seek", 0, st.message
    st.message = "カーソルを「公式戦」に合わせています"
    log("seek official from s45=" .. memory.readbyte(0x0045))
    return
  end
  st.phase = "games"
  emu.speedmode("turbo")
end

-- 日本シリーズ（st.mode＝series）：決着まで、公式戦のメニュー・対戦カード・結果の画面で A を押す。決着の後は、個人タイトルの表示と
-- エンディングが自動で流れ、エンディングの絵（ENDING_KEY）で止まるので、A を 1 回押してメニューに戻ったら終わる。
-- メニューで公式戦をもう一度選ぶとエンディングが繰り返し流れるので、決着の後はメニューで A を押さない（WI-0117、2026-12-22 隔離環境で確認）
local ENDING_KEY = "0/83/9/1/33"
local function series_step(name, key, stable)
  local s = season()
  if st.phase == "games" then
    if s and s.series_done then
      st.phase, fin.presses = "ending", 0
      st.message = "日本シリーズが決着しました。エンディングまで進めています"
      log(string.format("series decided e7=%d games=%d", s.e7, s.e9))
      return
    end
    local boundary = (name == "menu_official" or name == "card") and frame - last_press >= EVERY
    if stable < STABLE then return end
    if st.state == "stopping" and boundary then
      return finish("stopped", string.format("停止しました（今回 %d 試合）", st.results))
    elseif (name == "menu_official" or name == "card" or name == "result") and frame - last_press >= EVERY then
      joypad.set(1, { A = true })
      last_press = frame
    elseif name == "schedule" or name == "confirm_dialog" or name == "league_data" or name == "menu_other" then
      finish("error", "進行を止めました（画面が進まなくなったため）。ゲームの画面を確認してください（" .. name .. "）")
    end
  elseif st.phase == "ending" then
    -- メニューに戻ったら、A を自分で押したかどうかを問わず終える（WI-0120。2026-12-22 の実機で、A を押す前にメニューへ戻り、
    -- 「A を押した後のメニュー」を待ち続けて見張りの時間切れになった。エンディングを利用者が進めた・別の FCEUX のターボと
    -- 指示を取り合った、のどちらかと見られる）。決着の後に停止を押しても、エンディングは最後まで進めてから終える
    if (name == "menu_official" or name == "menu_other") and stable >= STABLE then
      finish("done", string.format("日本シリーズが終わりました（今回 %d 試合）", st.results))
    elseif key == ENDING_KEY and stable >= STABLE and fin.presses == 0 and frame - last_press >= EVERY then
      joypad.set(1, { A = true })
      fin.presses, last_press = 1, frame
      log("ending press A")
    end
  end
end

-- カーソルを公式戦（$45＝4）へ動かす。メニューの並びは finalize_step の説明のとおり（左右は 2 ずつ、上下は 1 ずつ）。
-- 下の段（奇数）なら上、上の段なら 4 になるまで左右。押した後は EVERY フレーム待ち、$45 を見て次を決める（押し損じは次の回で押し直す）
local function seek_step(name, s45)
  if name == "menu_official" then
    st.phase, st.message = "games", seek.message
    emu.speedmode("turbo")
    log("seek done")
    return
  end
  if frame - last_press < EVERY then return end
  if name ~= "menu_other" then return finish("error", NOT_MENU) end
  if seek.presses >= SEEK_LIMIT then
    return finish("error", "カーソルを「公式戦」に合わせられませんでした。自分で合わせてから、もう一度押してください（$45=" .. s45 .. "）")
  end
  local press = (s45 % 2 == 1) and "up" or ((s45 < 4) and "right" or "left")
  joypad.set(1, { [press] = true })
  seek.presses, last_press = seek.presses + 1, frame
  log(string.format("seek press %s s45=%d", press, s45))
end

-- 最終戦の後：成績表を 1 回開き、順位表に最終戦を入れて、メニューの公式戦に戻る
local function finalize_step(name, s45, stable)
  if stable < STABLE or frame - last_press < EVERY then return end
  if fin.presses > 40 then return finish("error", "最終戦を順位表に反映できませんでした。メニューから成績表を開いてください（開くと反映されます）") end
  local press = nil
  -- メニューの並び（$45。3 列×2 行で列ごとに上下、2026-12-06 隔離環境で確認）：
  --   0 リーグデータ・1 チームデータ／2 日程表・3 成績表／4 公式戦・5 オープン戦。左右は 2 ずつ、上下は 1 ずつ動く
  if fin.step == 0 then          -- 公式戦（4）→ 左で日程表（2）→ 下で成績表（3）
    if name == "menu_other" and s45 == 3 then fin.step = 1
    elseif fin.presses >= 6 then
      return finish("error", "最終戦を順位表に反映できませんでした。メニューから成績表を開いてください（開くと反映されます。$45=" .. s45 .. "）")
    elseif name == "menu_official" then press = "left"
    elseif name == "menu_other" and s45 == 2 then press = "down"
    elseif name == "menu_other" then
      return finish("error", "最終戦を順位表に反映できませんでした。メニューから成績表を開いてください（開くと反映されます。$45=" .. s45 .. "）")
    end
  -- 成績表の画面（$31。2026-12-06 隔離環境で確認、work/research/turbo/nav1）：
  --   メニューの成績表で A → リーグの選択（$31＝194）→ A（CE-LEAGUE）→ 勝敗表（134。ここで順位表に最終戦が入る）
  --   → B → 96 → B → メニュー（145）。メニューでさらに B を押すと「終了」の画面になるので、B は 96 と 134 でだけ押す
  elseif fin.step == 1 then      -- 成績表（$45＝3）で A
    press, fin.step, fin.since = "A", 2, frame
  elseif fin.step == 2 then      -- リーグの選択で A（CE-LEAGUE）、勝敗表が出たら B、96 で B、メニューに戻ったら次へ
    local s31 = memory.readbyte(0x0031)
    if s31 == 194 then press = "A"
    elseif s31 == 134 or s31 == 96 then press = "B"
    elseif name == "menu_other" or name == "menu_official" then
      if frame - fin.since > 120 then fin.step = 3 end
    elseif frame - fin.since > 1800 then
      return finish("error", "最終戦を順位表に反映できませんでした。メニューから成績表を開いてください（開くと反映されます。$31=" .. s31 .. "）")
    end
  elseif fin.step == 3 then      -- カーソルを公式戦に戻す
    if name == "menu_official" then
      local s = season()
      local sum = 0
      for _, g in ipairs(s and s.games or {}) do sum = sum + g end
      local ok = s and sum == st.target_total * 2
      return finish("done", ok and string.format("シーズン終了：全球団 %d 試合（成績表に最終戦まで反映しました）", st.target)
                             or string.format("シーズン終了：成績表を開いて、全球団の試合数を確かめてください（%d／%d）", sum, st.target_total * 2))
    elseif name == "menu_other" then press = (s45 == 3) and "up" or "right" end
  end
  if press then
    joypad.set(1, { [press] = true })
    fin.presses, last_press = fin.presses + 1, frame
    log(string.format("finalize step=%d press %s screen=%s s45=%d", fin.step, press, name, s45))
  end
end

local function tick()
  local name, key, s45 = classify()
  if key ~= last_key then last_key, key_since = key, frame end
  local stable = frame - key_since
  if name ~= last_name then
    if name == "result" and st.state == "running" then st.results = st.results + 1 end
    last_name = name
  end
  if stable >= STABLE and (name == "menu_official" or name == "menu_other" or name == "card") then
    last_season = season() or last_season
  end

  if frame % 30 == 0 then read_display() end
  if TEST_SHOT and name == "in_game" and frame % TEST_SHOT == 0 and test_shots < 24 then  -- 試験用：試合中の画面を撮る
    test_shots = test_shots + 1
    gui.savescreenshotas(string.format("%s/game_%07d.png", DIR, frame))
  end
  if frame % 15 == 0 then
    local cmd = read_command()
    if cmd and cmd.seq and cmd.seq ~= st.seq then
      st.seq = cmd.seq
      log(string.format("command seq=%d action=%s mode=%s target=%s", cmd.seq, tostring(cmd.action), tostring(cmd.mode), tostring(cmd.target)))
      if cmd.action == "start" and st.state ~= "running" and st.state ~= "stopping" then
        try_start(cmd, stable >= STABLE and name or "busy")
      elseif cmd.action == "stop" and st.state == "running" then
        st.state = "stopping"
        st.message = (st.phase == "ending") and "日本シリーズは決着しました。エンディングが終わってメニューに戻ったら止めます"
                     or "この試合が終わったら止めます"
      end
    end
  end

  if TEST_STOP_AT and st.state == "running" and st.results >= TEST_STOP_AT then  -- 試験用：停止の指示と同じ扱い
    st.state, st.message = "stopping", "停止の指示を受けました（試験）"
    log("test stop")
  end
  if st.state == "running" or st.state == "stopping" then
    local reached = (st.start_total + st.results) >= st.target_total
    -- 試合と試合の間：対戦カードか公式戦のメニューで、A を押してから EVERY フレーム以上たっている（押した直後の誤判定を防ぐ）
    local boundary = (name == "menu_official" or name == "card") and frame - last_press >= EVERY
    if boundary then  -- 境界では日程の値を正とする（結果の画面の数え違いに頼らない）
      local s = season()
      if s then reached = s.series or s.total >= st.target_total end
    end
    if frame - math.max(key_since, run_since) >= WATCHDOG then   -- WI-0122：始める前に同じ画面だった時間は数えない
      finish("error", string.format("進行を止めました（画面が進まなくなったため）。ゲームの画面を確認してください（%s）", name))
    elseif st.phase == "finalize" then
      finalize_step(name, s45, stable)
    elseif st.phase == "seek" then
      if st.state == "stopping" then finish("stopped", "停止しました（今回 0 試合）") else seek_step(name, s45) end
    elseif st.mode == "series" then
      series_step(name, key, stable)
    elseif stable >= STABLE then
      if st.state == "stopping" and boundary then
        finish("stopped", string.format("停止しました（今回 %d 試合）", st.results))
      elseif reached and boundary then
        if st.mode == "season" then
          st.phase, fin.step, fin.presses = "finalize", (name == "card") and -1 or 0, 0
          if name == "card" then
            joypad.set(1, { B = true }) last_press = frame
            fin.step = 0
          end
        else
          local s = season()
          local ok = s and s.total == st.target_total
          finish("done", ok and string.format("各球団 %d 試合目で止まりました（今回 %d 試合）", st.target, st.results)
                             or string.format("止まりました（今回 %d 試合）。成績表で試合数を確認してください（%s）",
                                              st.results, s and (s.e9 .. " 日＋" .. s.ea) or "読めず"))
        end
      elseif (name == "menu_official" or name == "card" or name == "result") and frame - last_press >= EVERY then
        if not (reached and name ~= "result") then
          joypad.set(1, { A = true })
          last_press = frame
        end
      elseif name == "schedule" or name == "confirm_dialog" or name == "league_data" or name == "menu_other" then
        finish("error", "進行を止めました（画面が進まなくなったため）。ゲームの画面を確認してください（" .. name .. "）")
      elseif name == "unknown" and key == PENNANT_KEY and stable >= PENNANT_WAIT and frame - last_press >= EVERY then
        joypad.set(1, { A = true })
        last_press = frame
        log("press pennant screen")
      end
    end
  end

  if frame % 30 == 0 then write_status(name) end
end

-- 試験用：起動の手順（Start → 右 2 回で公式戦）の後に自動で始める
local BOOT = { { 360, "start" }, { 482, "right" }, { 514, "right" } }
-- 試験用：BPB_TURBO_TEST_BOOT=<ボタン>:<フレーム>,…（例 start:360,down:482,B:560）で起動の手順を差し替える（WI-0116。カーソル合わせの試験）
if os.getenv("BPB_TURBO_TEST_BOOT") then
  BOOT = {}
  for btn, at in os.getenv("BPB_TURBO_TEST_BOOT"):gmatch("(%a+):(%d+)") do BOOT[#BOOT + 1] = { tonumber(at), btn } end
end
local auto_cmd = nil
if AUTOSTART then
  local m, n = AUTOSTART:match("^(%a+):?(%d*)$")
  auto_cmd = { seq = 0, action = "start", mode = m, target = n }
end

-- 前の起動で残った指示は実行しない（番号だけ覚える）
do
  local old = read_command()
  if old and old.seq then st.seq = old.seq end
end
log("agent loaded")
emu.speedmode("normal")
while true do
  if AUTOSTART and frame < 600 then
    for _, p in ipairs(BOOT) do
      if frame >= p[1] and frame < p[1] + 2 then joypad.set(1, { [p[2]] = true }) end
    end
  end
  if auto_cmd and auto_cmd.mode == "boot" then auto_cmd = nil end  -- boot：起動の手順だけ（指示は command.txt から）
  if auto_cmd then
    if frame == 900 then emu.speedmode("turbo") end
    if frame >= 900 and st.state == "idle" and frame - key_since >= STABLE then
      try_start(auto_cmd, classify())
      auto_cmd = nil
    end
  end
  local ok, err = pcall(tick)
  if not ok then
    finish("error", "進行を止めました。ゲームの画面を確認してください（" .. tostring(err) .. "）")
    write_status("?")
  end
  if AUTOEXIT and (st.state == "done" or st.state == "stopped" or st.state == "error") and not auto_cmd then
    write_status(classify())
    gui.savescreenshotas(DIR .. "/end.png")
    for _ = 1, 3 do emu.frameadvance() end
    emu.exit()
  end
  emu.frameadvance()
  frame = frame + 1
end
