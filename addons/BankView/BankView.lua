-- BankView: a copy of your bank you can open anywhere.
-- Each time the bank window is open, everything in it (the main bank and the
-- bank bags) is saved for that character. /bank opens a window listing it,
-- with a search box and arrows to look at your other characters' banks.
-- Item tooltips also get a "Bank" line with how many each character banked.
--
-- Forever's bank container ids are not documented, so the scan tries the
-- classic ones (-1, then the bank bag slots after your own bags) plus any
-- Enum.BagIndex entry named like a bank. /bank scan says what it found.

local ADDON = ...
local db, me, bankOpen
local NUM_ROWS, ROW_H = 16, 20

local function say(msg)
  DEFAULT_CHAT_FRAME:AddMessage("|cff88ccffBankView:|r " .. msg)
end

local function bankBags()
  local ids, seen = {}, {}
  local function add(id)
    if type(id) == "number" and not seen[id] then seen[id] = true; ids[#ids + 1] = id end
  end
  add(BANK_CONTAINER or -1)
  local first = (NUM_BAG_SLOTS or 4) + 1
  for id = first, first + (NUM_BANKBAGSLOTS or 7) - 1 do add(id) end
  if Enum and Enum.BagIndex then
    for name, id in pairs(Enum.BagIndex) do
      if type(name) == "string" and name:find("Bank") and not name:find("Account") then add(id) end
    end
  end
  return ids
end

local function slotsIn(bag)
  local f = (C_Container and C_Container.GetContainerNumSlots) or GetContainerNumSlots
  if not f then return 0 end
  local ok, n = pcall(f, bag)
  return (ok and type(n) == "number") and n or 0
end

local function itemAt(bag, slot)
  if C_Container and C_Container.GetContainerItemInfo then
    local ok, info = pcall(C_Container.GetContainerItemInfo, bag, slot)
    if ok and type(info) == "table" and type(info.itemID) == "number" then
      return info.itemID, info.hyperlink, tonumber(info.stackCount) or 1, info.iconFileID, info.quality
    end
    return nil
  end
  if GetContainerItemInfo then
    local ok, icon, count, _, quality, _, _, link, _, _, id = pcall(GetContainerItemInfo, bag, slot)
    if ok and type(id) == "number" then return id, link, tonumber(count) or 1, icon, quality end
  end
end

-- Read the bank now. Returns nil when nothing could be read (keeps the old copy).
local function scan(report)
  local items, order, total, found = {}, {}, 0, {}
  for _, bag in ipairs(bankBags()) do
    local n = slotsIn(bag)
    if n > 0 then
      found[#found + 1] = bag .. "(" .. n .. ")"
      for slot = 1, n do
        local id, link, count, icon, quality = itemAt(bag, slot)
        if id then
          local e = items[id]
          if not e then
            e = { id = id, link = link, count = 0, icon = icon, quality = quality }
            items[id] = e; order[#order + 1] = e
          end
          e.count = e.count + count
          total = total + 1
        end
      end
    end
  end
  if report then say("bank containers read: " .. (#found > 0 and table.concat(found, ", ") or "none")) end
  if #found == 0 then return nil end
  return order, total
end

local function save()
  local order = scan()
  if not order then return end
  local _, class = UnitClass("player")
  db.chars[me] = { items = order, time = time(), class = class }
end

-- Window ---------------------------------------------------------------
local frame, rows, viewing, filtered = nil, {}, nil, {}

local function charNames()
  local names = {}
  for name in pairs(db.chars) do names[#names + 1] = name end
  table.sort(names, function(a, b)
    if a == me then return true elseif b == me then return false end
    return a < b
  end)
  return names
end

local function ago(t)
  local s = time() - t
  if s < 3600 then return math.floor(s / 60) .. " min ago"
  elseif s < 86400 then return math.floor(s / 3600) .. " h ago" end
  return math.floor(s / 86400) .. " days ago"
end

local function itemName(e)
  local name = e.link and e.link:match("%[(.-)%]")
  if not name and GetItemInfo then name = GetItemInfo(e.id) end
  return name or ("item " .. e.id)
end

local function refresh()
  if not frame or not frame:IsShown() then return end
  local data = viewing and db.chars[viewing]
  local q = (frame.search:GetText() or ""):lower()
  wipe(filtered)
  if data then
    for _, e in ipairs(data.items) do
      if q == "" or itemName(e):lower():find(q, 1, true) then filtered[#filtered + 1] = e end
    end
    table.sort(filtered, function(a, b)
      local qa, qb = a.quality or 1, b.quality or 1
      if qa ~= qb then return qa > qb end
      return itemName(a) < itemName(b)
    end)
    frame.title:SetText(viewing .. "'s bank")
    frame.sub:SetText(#data.items .. " kinds of item, saved " .. ago(data.time))
  else
    frame.title:SetText(viewing and (viewing .. "'s bank") or "Bank")
    frame.sub:SetText("Nothing saved yet: open the bank once on this character.")
  end
  FauxScrollFrame_Update(frame.scroll, #filtered, NUM_ROWS, ROW_H)
  local offset = FauxScrollFrame_GetOffset(frame.scroll)
  for i = 1, NUM_ROWS do
    local row, e = rows[i], filtered[i + offset]
    if e then
      row.e = e
      row.icon:SetTexture(e.icon or (GetItemIcon and GetItemIcon(e.id)) or 134400)
      row.name:SetText(e.link or itemName(e))
      row.count:SetText(e.count > 1 and e.count or "")
      row:Show()
    else
      row.e = nil
      row:Hide()
    end
  end
end

local function cycle(step)
  local names = charNames()
  if #names == 0 then return end
  local at = 1
  for i, n in ipairs(names) do if n == viewing then at = i end end
  viewing = names[(at - 1 + step) % #names + 1]
  frame.scroll:SetVerticalScroll(0)
  refresh()
end

local function build()
  frame = CreateFrame("Frame", "BankViewFrame", UIParent, "BackdropTemplate")
  frame:SetSize(340, 120 + NUM_ROWS * ROW_H)
  frame:SetPoint("CENTER")
  frame:SetFrameStrata("HIGH")
  frame:SetBackdrop({ bgFile = "Interface\\DialogFrame\\UI-DialogBox-Background",
    edgeFile = "Interface\\DialogFrame\\UI-DialogBox-Border", tile = true, tileSize = 32, edgeSize = 24,
    insets = { left = 6, right = 6, top = 6, bottom = 6 } })
  frame:SetMovable(true); frame:EnableMouse(true); frame:SetClampedToScreen(true)
  frame:RegisterForDrag("LeftButton")
  frame:SetScript("OnDragStart", frame.StartMoving)
  frame:SetScript("OnDragStop", frame.StopMovingOrSizing)
  frame:SetScript("OnShow", refresh)
  tinsert(UISpecialFrames, "BankViewFrame") -- Escape closes it

  local close = CreateFrame("Button", nil, frame, "UIPanelCloseButton")
  close:SetPoint("TOPRIGHT", -4, -4)

  frame.title = frame:CreateFontString(nil, "OVERLAY", "GameFontNormalLarge")
  frame.title:SetPoint("TOP", 0, -16)
  frame.sub = frame:CreateFontString(nil, "OVERLAY", "GameFontHighlightSmall")
  frame.sub:SetPoint("TOP", frame.title, "BOTTOM", 0, -4)

  local prev = CreateFrame("Button", nil, frame, "UIPanelButtonTemplate")
  prev:SetSize(28, 22); prev:SetText("<"); prev:SetPoint("TOPLEFT", 16, -14)
  prev:SetScript("OnClick", function() cycle(-1) end)
  local nxt = CreateFrame("Button", nil, frame, "UIPanelButtonTemplate")
  nxt:SetSize(28, 22); nxt:SetText(">"); nxt:SetPoint("LEFT", prev, "RIGHT", 2, 0)
  nxt:SetScript("OnClick", function() cycle(1) end)

  frame.search = CreateFrame("EditBox", nil, frame, "InputBoxTemplate")
  frame.search:SetSize(200, 20); frame.search:SetAutoFocus(false)
  frame.search:SetPoint("TOPLEFT", 24, -58)
  frame.search:SetScript("OnTextChanged", function() frame.scroll:SetVerticalScroll(0); refresh() end)
  frame.search:SetScript("OnEscapePressed", frame.search.ClearFocus)
  local hint = frame:CreateFontString(nil, "OVERLAY", "GameFontDisableSmall")
  hint:SetPoint("LEFT", frame.search, "RIGHT", 8, 0); hint:SetText("search")

  frame.scroll = CreateFrame("ScrollFrame", "BankViewScroll", frame, "FauxScrollFrameTemplate")
  frame.scroll:SetPoint("TOPLEFT", 16, -86)
  frame.scroll:SetPoint("BOTTOMRIGHT", -36, 16)
  frame.scroll:SetScript("OnVerticalScroll", function(self, off)
    FauxScrollFrame_OnVerticalScroll(self, off, ROW_H, refresh)
  end)

  for i = 1, NUM_ROWS do
    local row = CreateFrame("Button", nil, frame)
    row:SetSize(280, ROW_H)
    row:SetPoint("TOPLEFT", frame.scroll, "TOPLEFT", 0, -(i - 1) * ROW_H)
    row:SetHighlightTexture("Interface\\QuestFrame\\UI-QuestTitleHighlight", "ADD")
    row.icon = row:CreateTexture(nil, "ARTWORK")
    row.icon:SetSize(ROW_H - 2, ROW_H - 2); row.icon:SetPoint("LEFT", 2, 0)
    row.name = row:CreateFontString(nil, "OVERLAY", "GameFontHighlight")
    row.name:SetPoint("LEFT", row.icon, "RIGHT", 6, 0); row.name:SetPoint("RIGHT", -40, 0)
    row.name:SetJustifyH("LEFT"); row.name:SetWordWrap(false)
    row.count = row:CreateFontString(nil, "OVERLAY", "GameFontNormal")
    row.count:SetPoint("RIGHT", -4, 0)
    row:SetScript("OnEnter", function(self)
      if not self.e then return end
      GameTooltip:SetOwner(self, "ANCHOR_RIGHT")
      if self.e.link then GameTooltip:SetHyperlink(self.e.link) else GameTooltip:SetItemByID(self.e.id) end
      GameTooltip:Show()
    end)
    row:SetScript("OnLeave", GameTooltip_Hide)
    row:SetScript("OnClick", function(self)
      if self.e and self.e.link and IsModifiedClick("CHATLINK") then ChatEdit_InsertLink(self.e.link) end
    end)
    rows[i] = row
  end
  frame:Hide()
end

local function toggle(who)
  if not frame then build() end
  if who then
    for _, n in ipairs(charNames()) do
      if n:lower():find(who:lower(), 1, true) then viewing = n end
    end
  end
  viewing = viewing or me
  if who or not frame:IsShown() then frame:Show(); refresh() else frame:Hide() end
end

-- Tooltip line ---------------------------------------------------------
local function addBankLine(tooltip, id)
  if not (db and db.tooltip and id) then return end
  local parts = {}
  for _, name in ipairs(charNames()) do
    for _, e in ipairs(db.chars[name].items) do
      if e.id == id then parts[#parts + 1] = name:match("^[^-]+") .. " " .. e.count; break end
    end
  end
  if #parts > 0 then tooltip:AddLine("Bank: " .. table.concat(parts, ", "), 0.53, 0.8, 1) end
end

local function hookTooltips()
  if TooltipDataProcessor and Enum and Enum.TooltipDataType then
    pcall(TooltipDataProcessor.AddTooltipPostCall, Enum.TooltipDataType.Item, function(tt, data)
      if tt == GameTooltip or tt == ItemRefTooltip then pcall(addBankLine, tt, data and data.id) end
    end)
  elseif GameTooltip.HasScript and GameTooltip:HasScript("OnTooltipSetItem") then
    GameTooltip:HookScript("OnTooltipSetItem", function(tt)
      local _, link = tt:GetItem()
      local id = link and tonumber(link:match("item:(%d+)"))
      pcall(addBankLine, tt, id)
    end)
  end
end

-- Events ---------------------------------------------------------------
local ev = CreateFrame("Frame")
ev:RegisterEvent("ADDON_LOADED")
ev:SetScript("OnEvent", function(_, event, arg1)
  if event == "ADDON_LOADED" then
    if arg1 ~= ADDON then return end
    BankViewDB = BankViewDB or {}
    db = BankViewDB
    db.chars = db.chars or {}
    if db.tooltip == nil then db.tooltip = true end
    local realm = GetRealmName and GetRealmName() or ""
    me = UnitName("player") .. (realm ~= "" and ("-" .. realm) or "")
    ev:UnregisterEvent("ADDON_LOADED")
    for _, e in ipairs({ "BANKFRAME_OPENED", "BANKFRAME_CLOSED", "PLAYERBANKSLOTS_CHANGED",
                          "PLAYERBANKBAGSLOTS_CHANGED", "BAG_UPDATE_DELAYED" }) do
      pcall(ev.RegisterEvent, ev, e)
    end
    hookTooltips()
  elseif event == "BANKFRAME_OPENED" then
    bankOpen = true; save(); refresh()
  elseif event == "BANKFRAME_CLOSED" then
    if bankOpen then save() end
    bankOpen = false; refresh()
  elseif bankOpen then -- something moved while the bank is open
    save(); refresh()
  end
end)

SLASH_BANKVIEW1 = "/bank"
SLASH_BANKVIEW2 = "/bankview"
SlashCmdList.BANKVIEW = function(msg)
  msg = (msg or ""):match("^%s*(.-)%s*$")
  local lower = msg:lower()
  if lower == "scan" then
    if bankOpen then scan(true); save() else say("open the bank first, then /bank scan") end
  elseif lower == "tooltip" then
    db.tooltip = not db.tooltip
    say("Bank line on tooltips " .. (db.tooltip and "on" or "off"))
  elseif lower:match("^forget ") then
    local who = msg:sub(8)
    for _, n in ipairs(charNames()) do
      if n:lower() == who:lower() or n:lower():match("^[^-]+") == who:lower() then
        db.chars[n] = nil; say("forgot " .. n); refresh(); return
      end
    end
    say("no saved bank for " .. who)
  elseif lower == "help" then
    say("/bank opens or closes the window; /bank <name> shows that character's bank")
    say("/bank tooltip turns the Bank line on tooltips on or off; /bank forget <name>; /bank scan (at the bank) checks what is read")
  else
    toggle(msg ~= "" and msg or nil)
  end
end
