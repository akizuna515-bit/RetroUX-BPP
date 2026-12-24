-- メイン画面（bpb_ui.app）から起動する FCEUX の入口（WI-0104、2026-12-17）。
-- FCEUX のコマンドラインには Lua を 1 本しか付けられないので、監視（bpb_monitor.lua）とターボ（turbo_agent.lua）を
-- コルーチンで交互に動かす。どちらのスクリプトも中身は変えない：
--   - 各スクリプトは自分専用の環境（グローバルの表。読むときは _G を見る）で動かす。グローバルの名前が重なっても混ざらない
--   - その環境の emu.frameadvance だけを coroutine.yield に差し替える。1 回の再開＝そのスクリプトの 1 フレーム分の処理
--   - このループが、両方を 1 回ずつ再開してから本物の emu.frameadvance を呼ぶ（フレームの進み方は単独のときと同じ）
-- ターボは環境変数 BPB_TURBO_DIR があるときだけ動かす（無ければ監視だけ。単独で -lua bpb_monitor.lua を付けたのと同じ）。
-- 注意：Lua 5.1 では pcall の中から yield できない。両スクリプトとも frameadvance は pcall の外（メインループの直下）で呼んでいる。

local HERE = debug.getinfo(1, "S").source:match("^@(.*[\\/])") or ""
local real_frameadvance = emu.frameadvance

local function spawn(name)
  local chunk = assert(loadfile(HERE .. name))
  local env = setmetatable({}, { __index = _G })
  env.emu = setmetatable({ frameadvance = coroutine.yield }, { __index = emu })
  setfenv(chunk, env)
  return { name = name, co = coroutine.create(chunk) }
end

local tasks = { spawn("bpb_monitor.lua") }
if os.getenv("BPB_TURBO_DIR") and os.getenv("BPB_TURBO_DIR") ~= "" then
  tasks[#tasks + 1] = spawn("turbo_agent.lua")
end

while true do
  for _, t in ipairs(tasks) do
    if coroutine.status(t.co) == "suspended" then
      local ok, err = coroutine.resume(t.co)
      if not ok then
        -- Lua の窓に出す。もう片方は動かし続ける。止まったことは黙って消えない：監視が止まれば心拍が途絶えて
        -- bpb_session が「応答無し」を記録し、ターボが止まれば status.json が古くなってパネルに「応答がありません」と出る
        print(t.name .. " が止まりました: " .. tostring(err))
      end
    end
  end
  real_frameadvance()
end
