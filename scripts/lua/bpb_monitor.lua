-- RetroUX-BPB の FCEUX 内の監視（WI-0016 / WI-0017）。ゲームの RAM・WRAM には書き込まない（読むだけ）。
--
-- 出力: 環境変数 BPB_LUA_EVENTS のファイルに 1 行 1 メッセージ（JSON）で追記する。Python（scripts/bpb_session.py）が読む。
--   hello     起動時。ROM のファイル名と MD5（取れれば）
--   hb        60 フレームごとの生存通知（フレーム番号）。Python は書き込まず、接続の監視にだけ使う
--   rollback  フレーム番号が不連続になった（減った＝巻き戻し、2 より大きく増えた＝より後のステートの読込み）
--   state_saved / state_loaded  FCEUX のステートの保存・読込み（savestate.registersave / registerload）
--   phase     画面の状態の候補（CPU RAM $00FB）が 30 フレーム落ち着いて変わった。$00EE（結果の画面の候補）を添える
--   standings 順位表（WRAM バンク 0 $6200）が変わり、2 回続けて同じ値に落ち着いた。WRAM バンク 0 が見えているときだけ読む。
--             球団ごとの試合・勝・敗・分・打数・安打・投球アウト・本塁打・自責点、試合の対戦と得点（CPU RAM $0200＝先攻の球団番号、
--             $0201＝先攻の得点、$0280＝後攻の球団番号、$0281＝後攻の得点。6 試合で結果の画面と一致）、
--             日程の進みの候補（$62EA）、前回の standings から結果の画面（$00FB＝7）に入った回数と、入った瞬間の対戦・得点（r_*）を添える
--   screen    画面の種類（5 つの値の組で判定。WI-0026）が 30 フレーム落ち着いて変わった。値の組を添える
--   auto_press 試験の自動の進行で A を押した（どの画面で押したか）。test_halt 自動の進行を止めた（理由）
--   bye       スクリプト終了時（emu.registerexit）
-- 書けなくてもゲームは止めない（pcall で包み、失敗の回数だけ数える）。
-- 画面の状態の値（$00FB：0＝試合中、7＝結果の画面、3＝結果の画面を抜けた直後（順位表の更新）、15・11＝メニュー・対戦カード）は、
-- 実験 C と複数試合の試験（4 試合とも同じ順に変わった）による候補（PROBABLE）。$00EE は判定に使わない。

local PATH = os.getenv("BPB_LUA_EVENTS")
local AUTOTEST = os.getenv("BPB_AUTOTEST") == "1"
local MONITOR = "bpb_monitor/0.3"
local HB_INTERVAL = 60
local PHASE_STABLE = 30
local ADDR_PHASE, ADDR_RESULT, PHASE_RESULT = 0x00FB, 0x00EE, 7

local out = nil
local write_failures = 0
local last_frame = nil
local chr0, shift, count = 0, 0, 0
local last_games = nil
local pending_key = nil
local phase_now, phase_since, phase_sent = nil, 0, nil
local result_prev, result_entries = nil, 0
local last_result = nil
local SHOTS = os.getenv("BPB_TEST_SHOTS")
local shot_n, shot_at = 0, nil

local function esc(s)
  return (tostring(s):gsub("\\", "\\\\"):gsub('"', '\\"'))
end

local function send(fields)
  if not PATH then return end
  local parts = {}
  for k, v in pairs(fields) do
    if type(v) == "number" then
      parts[#parts + 1] = string.format('"%s":%d', k, v)
    elseif type(v) == "boolean" then
      parts[#parts + 1] = string.format('"%s":%s', k, tostring(v))
    elseif type(v) == "table" then
      local items = {}
      for i = 1, #v do items[i] = tostring(v[i]) end
      parts[#parts + 1] = string.format('"%s":[%s]', k, table.concat(items, ","))
    else
      parts[#parts + 1] = string.format('"%s":"%s"', k, esc(v))
    end
  end
  local ok = pcall(function()
    if not out then
      out = assert(io.open(PATH, "a"))
      out:setvbuf("no")
    end
    out:write("{" .. table.concat(parts, ",") .. "}\n")
  end)
  if not ok then
    write_failures = write_failures + 1
    out = nil
  end
end

-- WRAM のバンク（MMC1 CHR0 の bit2-3）を追う。書込みを見るだけで、値は変えない。
memory.registerwrite(0xA000, 0x2000, function(addr, size, value)
  if value == nil then return end
  if value >= 0x80 then shift, count = 0, 0 return end
  shift = shift + (value % 2) * (2 ^ count)
  count = count + 1
  if count == 5 then chr0 = shift; shift, count = 0, 0 end
end)

local function wram_bank()
  return math.floor(chr0 / 4) % 4
end

local function u16(addr)
  return memory.readbyte(addr) + memory.readbyte(addr + 1) * 256
end

local function check_standings(frame)
  if wram_bank() ~= 0 then return end
  -- 署名 "SONO"（$62E0）が無ければ初期化前なので読まない
  if memory.readbyte(0x62E0) ~= 0x53 or memory.readbyte(0x62E1) ~= 0x4F then return end
  local games, total = {}, 0
  local sig = {}
  for t = 0, 11 do
    local g = memory.readbyte(0x6200 + t * 16)
    games[t + 1] = g
    total = total + g
    sig[#sig + 1] = string.format("%d/%d/%d/%d", g, memory.readbyte(0x6200 + t * 16 + 7), memory.readbyte(0x6200 + t * 16 + 8),
                                  u16(0x6200 + t * 16 + 1))
  end
  -- ゲームは順位表を何フレームもかけて書き直す（書き直しの途中で読むと試合数が一時的に減って見えた。実験 C）。
  -- 前回の読み取りと同じ値（＝落ち着いた値）になったときだけ送る
  local key = table.concat(sig, ",")
  if key ~= pending_key then
    pending_key = key
    return
  end
  if last_games == nil or total ~= last_games then
    local wins, losses, draws, ab, hits, outs, hr, er = {}, {}, {}, {}, {}, {}, {}, {}
    for t = 0, 11 do
      local b = 0x6200 + t * 16
      wins[t + 1] = memory.readbyte(b + 7)
      losses[t + 1] = memory.readbyte(b + 8)
      draws[t + 1] = memory.readbyte(b + 9)
      ab[t + 1] = u16(b + 1)
      hits[t + 1] = u16(b + 3)
      outs[t + 1] = u16(b + 5)
      hr[t + 1] = memory.readbyte(b + 10)
      er[t + 1] = memory.readbyte(b + 14)
    end
    send({ t = "standings", frame = frame, total_games = total, games = games, wins = wins, losses = losses, draws = draws,
           at_bats = ab, hits = hits, outs = outs, home_runs = hr, earned_runs = er,
           away_team = memory.readbyte(0x0200), away_runs = memory.readbyte(0x0201),
           home_team = memory.readbyte(0x0280), home_runs = memory.readbyte(0x0281), progress = memory.readbyte(0x62EA),
           phase = memory.readbyte(ADDR_PHASE), result_flag = memory.readbyte(ADDR_RESULT),
           result_entries = result_entries, first = last_games == nil,
           r_frame = last_result and last_result.frame or -1, r_away_team = last_result and last_result.away_team or -1,
           r_away_runs = last_result and last_result.away_runs or -1, r_home_team = last_result and last_result.home_team or -1,
           r_home_runs = last_result and last_result.home_runs or -1 })
    last_games = total
    result_entries = 0
    last_result = nil
  end
end

-- 画面の状態の候補を毎フレーム 2 バイトだけ読む（30 フレーム落ち着いて変わったときだけ送る）
local function check_phase(frame)
  local p = memory.readbyte(ADDR_PHASE)
  local r = memory.readbyte(ADDR_RESULT)
  -- 結果の画面に入った回数・その瞬間の得点は check_screen で数える（$00FB＝7 は COM の試合中にも出るため。WI-0026）。
  -- $00FB は値の記録だけに使う
  if p ~= phase_now then
    phase_now, phase_since = p, frame
  elseif frame - phase_since == PHASE_STABLE and p ~= phase_sent then
    send({ t = "phase", frame = frame, phase = p, previous = phase_sent or -1, result_flag = r,
           away_team = memory.readbyte(0x0200), away_runs = memory.readbyte(0x0201),
           home_team = memory.readbyte(0x0280), home_runs = memory.readbyte(0x0281) })
    phase_sent = p
  end
end

-- 画面の種類の判定（WI-0026、2026-10-28）。$00FB だけでは COM の試合中にメニュー・結果と同じ値になるので、
-- $0031（画面の処理の番号の候補）・$0045（メニューのカーソル：4＝公式戦）・$0301・$0372（2＝試合中、3＝メニュー系、32＝結果）と組み合わせる。
-- 全フレームの記録（SKP 156 試合・COM 10 試合）で、メニュー・対戦カード・結果の組は試合の区間に一度も出なかった。
-- リーグデータ・日程表・確認の窓の値は 1〜2 回の観測による候補（HYPOTHESIS）。どれにも当たらなければ unknown
local function classify()
  local fb, s31, s45 = memory.readbyte(ADDR_PHASE), memory.readbyte(0x0031), memory.readbyte(0x0045)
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
  return name, key, fb, s31, s45, s301, s372
end

-- name_since：判定の結果が続いているフレーム（screen の送信に使う）。key_since：値の組が変わっていないフレーム（自動の A に使う。こちらが厳しい）
local screen_name, screen_key, key_since, name_since, screen_sent = nil, nil, 0, 0, nil
local function check_screen(frame)
  local name, key, fb, s31, s45, s301, s372 = classify()
  if key ~= screen_key then screen_key, key_since = key, frame end
  if name ~= screen_name then
    -- 結果の画面に入った回数と、入った瞬間の対戦・得点（早送りで次の試合が始まると RAM の値は次の試合のものに変わるため）
    if name == "result" then
      result_entries = result_entries + 1
      last_result = { frame = frame, away_team = memory.readbyte(0x0200), away_runs = memory.readbyte(0x0201),
                      home_team = memory.readbyte(0x0280), home_runs = memory.readbyte(0x0281) }
      if SHOTS and SHOTS ~= "" then shot_at = frame + 40 end
    end
    screen_name, name_since = name, frame
  end
  if frame - name_since == PHASE_STABLE and name ~= screen_sent then
    send({ t = "screen", frame = frame, screen = name, previous = screen_sent or "", fb = fb, s31 = s31, s45 = s45, s301 = s301, s372 = s372,
           away_team = memory.readbyte(0x0200), away_runs = memory.readbyte(0x0201),
           home_team = memory.readbyte(0x0280), home_runs = memory.readbyte(0x0281) })
    screen_sent = name
  end
  return name, frame - key_since
end

local function rom_md5()
  local ok, h = pcall(function() return rom.gethash("md5") end)
  if ok and h then return h end
  return ""
end

savestate.registersave(function(slot)
  send({ t = "state_saved", frame = emu.framecount(), slot = tostring(slot), how = "fceux" })
end)

savestate.registerload(function(slot)
  send({ t = "state_loaded", frame = emu.framecount(), slot = tostring(slot), how = "fceux" })
  last_games, pending_key, phase_sent, result_entries = nil, nil, nil, 0
end)

emu.registerexit(function()
  send({ t = "bye", frame = emu.framecount(), write_failures = write_failures })
  if out then pcall(function() out:close() end) end
  out = nil
end)

local okname, romname = pcall(function() return rom.getfilename() end)
send({ t = "hello", frame = emu.framecount(), monitor = MONITOR, rom = okname and romname or "", md5 = rom_md5(),
       autotest = AUTOTEST })

-- 試験用（隔離環境だけ。実プレイでは使わない）
--   BPB_TEST_STATE   最初に読み込むステート
--   BPB_TEST_PRESS   "A:60,A:200" の形。読込み後のフレーム数でボタンを押す
--   BPB_TEST_ADVANCE "1" なら、メニュー・対戦カード・結果の画面（$00FB＝15・11・7・3）のとき 150 フレームごとに A を押して試合を進める
--   BPB_TEST_SHOTS   結果の画面に入って 40 フレーム後の画面を、このフォルダに result_<n>_f<frame>.png で保存する
--   BPB_TEST_SPEED   emu.speedmode に渡す（maximum 等）
--   BPB_TEST_EXIT    読込み後このフレーム数で終わる
--   BPB_TEST_FROM_BOOT  "1" なら、ステートを読まずに電源を入れたところを基準（0）にして、上の試験の操作をする（WI-0025）
--   BPB_TEST_ADVANCE_AFTER  基準からこのフレーム数までは、試合を進める A を押さない（メニューの移動の操作と重ねない）
local TEST_STATE = os.getenv("BPB_TEST_STATE")
local FROM_BOOT = os.getenv("BPB_TEST_FROM_BOOT") == "1"
local ADVANCE_AFTER = tonumber(os.getenv("BPB_TEST_ADVANCE_AFTER") or "") or 0
local ADVANCE = os.getenv("BPB_TEST_ADVANCE") == "1"
local ADVANCE_EVERY = tonumber(os.getenv("BPB_TEST_ADVANCE_EVERY") or "") or 150
local presses, test_exit, test_start = {}, tonumber(os.getenv("BPB_TEST_EXIT") or ""), nil
for btn, at in (os.getenv("BPB_TEST_PRESS") or ""):gmatch("(%a+):(%d+)") do presses[#presses + 1] = { btn = btn, at = tonumber(at) } end
if TEST_STATE and TEST_STATE ~= "" then
  savestate.load(savestate.create(TEST_STATE))
  send({ t = "state_loaded", frame = emu.framecount(), slot = "test-state", how = "test" })
  test_start = emu.framecount()
  last_frame = test_start
  if os.getenv("BPB_TEST_SPEED") and os.getenv("BPB_TEST_SPEED") ~= "" then emu.speedmode(os.getenv("BPB_TEST_SPEED")) end
end
if FROM_BOOT and not test_start then
  test_start = emu.framecount()
  last_frame = test_start
  if os.getenv("BPB_TEST_SPEED") and os.getenv("BPB_TEST_SPEED") ~= "" then emu.speedmode(os.getenv("BPB_TEST_SPEED")) end
end
local last_advance = -1000
local halted = false
local press_n = 0

local auto_state = nil
while true do
  if test_start then
    local rel = emu.framecount() - test_start
    for _, p in ipairs(presses) do
      if rel >= p.at and rel < p.at + 2 then joypad.set(1, { [p.btn] = true }) end
    end
    -- A を押すのは、画面の判定（5 つの値の組）がメニュー（カーソルが公式戦）・対戦カード・結果の画面で、
    -- 値の組が 30 フレーム変わっていないときだけ。日程表・確認の窓・公式戦以外のカーソルが続いたら、自動の進行を止める（WI-0026）
    local sname, stable = screen_name, emu.framecount() - key_since
    local allowed = (sname == "menu_official" or sname == "card" or sname == "result") and stable >= PHASE_STABLE
    if ADVANCE and not halted and rel >= ADVANCE_AFTER and stable >= PHASE_STABLE
       and (sname == "schedule" or sname == "confirm_dialog" or sname == "menu_other" or sname == "league_data") then
      halted = true
      send({ t = "test_halt", frame = emu.framecount(), screen = sname, reason = "操作してはいけない画面" })
    end
    if ADVANCE and not halted and rel >= ADVANCE_AFTER and allowed and rel - last_advance >= ADVANCE_EVERY and shot_at == nil then
      joypad.set(1, { A = true })
      send({ t = "auto_press", frame = emu.framecount(), screen = sname })
      -- 試験の記録：押した瞬間の画面（あとで画面の種類を独立に確かめるため。BPB_TEST_SHOTS のときだけ）
      if SHOTS and SHOTS ~= "" then
        press_n = press_n + 1
        gui.savescreenshotas(string.format("%s/press_%04d_f%d_%s.png", SHOTS, press_n, emu.framecount(), sname))
      end
      last_advance = rel
    end
    if test_exit and rel >= test_exit then
      send({ t = "bye", frame = emu.framecount(), write_failures = write_failures, reason = "test-exit" })
      if out then pcall(function() out:close() end) end
      out = nil
      PATH = nil
      emu.speedmode("normal")
      emu.exit()
    end
  end
  emu.frameadvance()
  local f = emu.framecount()
  -- フレーム番号の不連続（減る＝巻き戻し、大きく増える＝より後のステートを読込み）は、どちらも timeline の区切りにする
  if last_frame ~= nil and (f < last_frame or f > last_frame + 2) then
    send({ t = "rollback", from_frame = last_frame, to_frame = f, direction = (f < last_frame) and "back" or "forward" })
    last_games, pending_key, phase_sent, last_result = nil, nil, nil, nil
    -- 巻き戻したら、試合を進める A の間隔を読込み先から数え直す（前のフレームを基準にすると、追いつくまで押さなくなる）
    if test_start then last_advance = f - test_start end
  end
  last_frame = f
  check_phase(f)
  check_screen(f)
  if SHOTS and SHOTS ~= "" then
    if shot_at and f >= shot_at then
      shot_n = shot_n + 1
      gui.savescreenshotas(string.format("%s/result_%02d_f%d.png", SHOTS, shot_n, f))
      local st = savestate.create(string.format("%s/result_%02d_f%d.fcs", SHOTS, shot_n, f))
      savestate.save(st)
      savestate.persist(st)
      send({ t = "test_shot", frame = f, n = shot_n, away_team = memory.readbyte(0x0200), away_runs = memory.readbyte(0x0201),
             home_team = memory.readbyte(0x0280), home_runs = memory.readbyte(0x0281) })
      shot_at = nil
    end
  end
  if f % HB_INTERVAL == 0 then
    send({ t = "hb", frame = f, write_failures = write_failures })
    check_standings(f)
  end
  if AUTOTEST then
    if f == 120 and auto_state == nil then
      auto_state = savestate.create()
      savestate.save(auto_state)
      send({ t = "state_saved", frame = f, slot = "lua-object", how = "autotest" })
    elseif f == 240 and auto_state then
      savestate.load(auto_state)
      send({ t = "state_loaded", frame = emu.framecount(), slot = "lua-object", how = "autotest" })
      auto_state = false
    elseif f >= 420 and auto_state == false then
      send({ t = "bye", frame = f, write_failures = write_failures, reason = "autotest" })
      if out then pcall(function() out:close() end) end
      out = nil
      PATH = nil
      emu.exit()
    end
  end
end
