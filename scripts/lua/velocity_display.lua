-- 球速の表示だけを＋補正値 km/h にする（現代球速表示。WI-0093、補正値の外部化は WI-0094、2026-12-07）。ROM・メモリ・セーブは書き換えない。
-- 補正値はこのファイルに書かない。呼び出し側が scripts/velocity_param.py の設定（display.txt の offset=、環境変数 BPB_VELOCITY_OFFSET）から渡す。
-- 他の Lua から読み込んで使う：
--   local VD = dofile(<このファイルの絶対パス>)
--   VD.install(function() return "modern" end, function() return 8 end)   -- "modern"＝＋補正値、それ以外＝元の表示。補正値が nil なら足さない
--
-- 介入する場所（静的解析 output/ability-review/20261206-velocity-display.md、2026-12-06）は、表示用の 10 進変換 $8347 を
-- 呼ぶ直前の 2 か所だけ。どちらも A レジスタ（表示する km/h）だけを変え、試合の計算に使う $B0 や能力値のメモリは変えない。
--   試合中：00:$8B9D（JSR $8347）。直前の 00:$8B9B は LDA $B0（投げた球の速さ）。バンク 0 は固定。
--   選手能力画面：01:$D2B0（BNE $D2B6 → JSR $8347）。直前の 01:$D2AD-$D2AF は CLC・ADC #$78（120＋2×byte）。
--     $C000 側は切り替わるので、$D2AD-$D2AF が 18 69 78 のときだけ足す。BNE は ADC の結果（0 でない）で決まり、A の変更は分岐に影響しない
-- 10 進変換 $8347 の呼び出し 51 か所のうち、直前で球速（$B0・120＋2×byte）を読むのはこの 2 か所だけ（静的検索、2026-12-06）。
-- ほかの処理で球速を描く画面が無いかは inferred（画面で見つかったら足す）。
local M = { hits = { game = 0, ability = 0 } }

function M.install(get_mode, get_offset)
  local function offset()
    local o = get_offset()
    if o == nil or o < 0 or o > 20 then return nil end
    return o
  end
  memory.registerexec(0x8B9D, function()
    local o = offset()
    if get_mode() ~= "modern" or o == nil then return end
    if memory.readbyte(0x8B9B) ~= 0xA5 or memory.readbyte(0x8B9C) ~= 0xB0 then return end
    local a = memory.getregister("a")
    if a < 80 or a > 200 then return end  -- 球の速さとして有りうる値だけ（変化球は直球の 85〜95%、力投 +4、揺れ ±3）
    memory.setregister("a", a + o)
    M.hits.game = M.hits.game + 1
  end)
  memory.registerexec(0xD2B0, function()
    local o = offset()
    if get_mode() ~= "modern" or o == nil then return end
    -- バンク 1 だけ：$D2AD-$D2B1 が 18 69 78 D0 04（CLC・ADC #$78・BNE +4）のとき
    if memory.readbyte(0xD2AD) ~= 0x18 or memory.readbyte(0xD2AE) ~= 0x69 or memory.readbyte(0xD2AF) ~= 0x78
       or memory.readbyte(0xD2B0) ~= 0xD0 or memory.readbyte(0xD2B1) ~= 0x04 then return end
    local a = memory.getregister("a")
    if a < 120 or a > 158 then return end  -- 能力の球速（120〜158）だけ
    memory.setregister("a", a + o)
    M.hits.ability = M.hits.ability + 1
  end)
end

return M
