-- Faster auto loot: when loot is ready, take every slot at once instead of
-- waiting for the game's own auto loot to work through them one by one.
-- Works with the game's Auto Loot setting, like the default does: with Auto
-- Loot on, holding the auto-loot key (Shift by default) shows the window instead.
-- /fastloot toggles it; /fastloot on | off sets it. The choice is saved.

local last = 0

local function say(msg)
  DEFAULT_CHAT_FRAME:AddMessage("|cff88ccffFastLoot:|r " .. msg)
end

local function state()
  return FastLootDB.enabled and "|cff00ff00on|r" or "|cffff4040off|r"
end

local f = CreateFrame("Frame")
f:RegisterEvent("ADDON_LOADED")
f:RegisterEvent("LOOT_READY")
f:SetScript("OnEvent", function(_, event, arg1)
  if event == "ADDON_LOADED" then
    if arg1 ~= "FastLoot" then return end
    FastLootDB = FastLootDB or {}
    if FastLootDB.enabled == nil then FastLootDB.enabled = true end
    f:UnregisterEvent("ADDON_LOADED")
    return
  end

  -- LOOT_READY
  if not FastLootDB or not FastLootDB.enabled then return end
  local now = GetTime()
  if now - last < 0.3 then return end -- LOOT_READY can fire twice per corpse
  if GetCVarBool("autoLootDefault") == IsModifiedClick("AUTOLOOTTOGGLE") then return end
  last = now
  for i = GetNumLootItems(), 1, -1 do
    LootSlot(i)
  end
end)

SLASH_FASTLOOT1 = "/fastloot"
SlashCmdList.FASTLOOT = function(msg)
  msg = (msg or ""):lower():match("^%s*(.-)%s*$")
  if msg == "on" then FastLootDB.enabled = true
  elseif msg == "off" then FastLootDB.enabled = false
  elseif msg == "" then FastLootDB.enabled = not FastLootDB.enabled
  else say("/fastloot [on|off] - now " .. state()) return end
  say("faster loot " .. state())
  if FastLootDB.enabled and not GetCVarBool("autoLootDefault") then
    say("the game's Auto Loot setting is off, so this only works while you hold the auto-loot key (Shift).")
  end
end
