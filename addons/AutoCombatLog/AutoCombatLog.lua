-- Turns combat logging on at every login and /reload, and says so once in chat.
local f = CreateFrame("Frame")
f:RegisterEvent("PLAYER_ENTERING_WORLD")
f:SetScript("OnEvent", function()
  if SetCVar then pcall(SetCVar, "advancedCombatLogging", 1) end
  if not LoggingCombat() then
    LoggingCombat(true)
    DEFAULT_CHAT_FRAME:AddMessage("|cff88ccffAutoCombatLog:|r combat log on (Logs\\WoWCombatLog*.txt)")
  end
end)
