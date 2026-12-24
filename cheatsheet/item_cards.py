"""Item hover cards for the generated pages (the rogue cheat sheet, the raid BIS lists): an item's stats and its
equip / use / proc text, as the game tooltip shows them, from WoWSims' db.json with item_patches applied."""
import json
import os
import re
from pathlib import Path

HERE = Path(__file__).resolve().parent
db = {i["id"]: i for i in json.load(open(os.path.expanduser("~/.cache/forever-sim/current/db.json")))["items"]}
__import__("sys").path.insert(0, str(HERE.parent / "scripts"))
import item_patches  # noqa: E402
item_patches.apply(db)  # Blizzard's item changes WoWSims does not have yet, so the cards show today's numbers

SL = {"MAIN_HAND": "Main hand", "OFF_HAND": "Off hand", "FINGER_2": "Ring", "FINGER_1": "Ring", "TRINKET_1": "Trinket",
      "TRINKET_2": "Trinket", "HEAD": "Head", "NECK": "Neck", "SHOULDER": "Shoulder", "BACK": "Back", "CHEST": "Chest",
      "WRIST": "Wrist", "HANDS": "Hands", "WAIST": "Waist", "LEGS": "Legs", "FEET": "Feet", "RANGED": "Ranged"}
TYPE = {1: "Head", 2: "Neck", 3: "Shoulder", 4: "Back", 5: "Chest", 6: "Wrist", 7: "Hands", 8: "Waist", 9: "Legs",
        10: "Feet", 11: "Finger", 12: "Trinket", 13: "Weapon", 14: "Ranged"}
ARM = {1: "Cloth", 2: "Leather", 3: "Mail", 4: "Plate"}
WT = {1: "Axe", 2: "Dagger", 3: "Fist Weapon", 4: "Mace", 5: "Held In Off-hand", 6: "Polearm", 7: "Shield", 8: "Staff",
      9: "Sword"}
RWT = {1: "Bow", 2: "Crossbow", 3: "Gun", 4: "Thrown", 5: "Wand", 6: "Idol", 7: "Libram", 8: "Totem"}
HT = {1: "Main Hand", 2: "One-Hand", 3: "Off Hand", 4: "Two-Hand"}
STAT = {0: ("Strength", 1), 1: ("Agility", 1), 2: ("Stamina", 1), 3: ("Intellect", 1), 13: ("Spirit", 1),
        4: ("Healing", 1), 5: ("Spell Damage", 1), 6: ("Arcane Damage", 1), 7: ("Fire Damage", 1),
        8: ("Frost Damage", 1), 9: ("Holy Damage", 1), 10: ("Nature Damage", 1), 11: ("Shadow Damage", 1),
        12: ("Spell Penetration", 1), 14: ("Attack Power", 1), 15: ("Ranged Attack Power", 1),
        16: ("Attack Power in Cat, Bear and Dire Bear forms", 1), 17: ("% chance to hit", 10),
        18: ("% chance to crit", 14), 19: ("Haste Rating", 1), 22: ("Defense", 1), 23: ("Block rating", 1),
        24: ("Block Value", 1), 25: ("Dodge rating", 1), 26: ("Parry rating", 1), 31: ("mana per 5 sec.", 1),
        32: ("Arcane Resistance", 1), 33: ("Fire Resistance", 1), 34: ("Frost Resistance", 1),
        35: ("Nature Resistance", 1), 36: ("Shadow Resistance", 1)}
# stat indices are proto/common.proto's Stat enum (until 2026-12-24 31-34 were shown as resistances: 31 is mp5)
ORDER = [27, 1, 0, 2, 3, 13, 14, 15, 16, 17, 18, 19, 5, 6, 7, 8, 9, 10, 11, 4, 12, 31, 22, 23, 24, 25, 26,
         32, 33, 34, 35, 36]


TIP_DIR = Path(os.path.expanduser("~/.cache/forever-sim/tooltips"))
TIP_MAX_AGE = 7 * 86400  # Blizzard retunes Forever items; refetch weekly


def wowhead_effects(iid):
    """The item's equip / use / chance-on-hit lines as the game words them, from Wowhead's Forever tooltip
    (cached per item). WoWSims' db.json only has the effect's numbers, not its text. None if it can't be had."""
    import html as _html
    import time
    import urllib.request
    f = TIP_DIR / f"{iid}.json"
    tip = None
    if f.exists() and time.time() - f.stat().st_mtime < TIP_MAX_AGE:
        tip = json.loads(f.read_text()).get("tooltip")
    if tip is None:
        try:
            req = urllib.request.Request(f"https://nether.wowhead.com/forever/tooltip/item/{iid}",
                                         headers={"User-Agent": "Mozilla/5.0"})
            d = json.loads(urllib.request.urlopen(req, timeout=15).read())
            tip = d.get("tooltip")
            if tip:
                TIP_DIR.mkdir(parents=True, exist_ok=True)
                f.write_text(json.dumps(d))
            time.sleep(0.3)
        except Exception as e:  # offline or refused: fall back to the sim's numbers
            print(f"tooltip {iid}: {e}")
            if f.exists():
                tip = json.loads(f.read_text()).get("tooltip")
    if not tip:
        return None
    out = []
    for span in re.findall(r'<span id="useText\d+"[^>]*>(.*?)</span>', tip, re.S):
        t = _html.unescape(re.sub(r"<[^>]+>", "", span)).strip()
        if t:
            out.append(t)
    return out or None


def _secs(ms):
    s = ms / 1000
    return f"{s / 60:g} min" if s >= 60 and s % 60 == 0 else f"{s:g} sec"


def sim_effects(it):
    """Fallback effect lines built from WoWSims' effect fields (buff, stats, duration, proc rate, cooldown)."""
    out = []
    for e in it.get("itemEffects") or []:
        name = re.sub(r"\s*\(\d+\)$", "", e.get("buffName") or "an effect")
        stats = (e.get("scalingOptions", {}).get("0", {}).get("stats") or {})
        what = ", ".join(f"+{v:g} {STAT.get(int(k), (f'stat {k}', 1))[0]}" for k, v in stats.items()) or name
        if e.get("effectDurationMs"):
            what += f" for {_secs(e['effectDurationMs'])}"
        if "onUse" in e:
            cd = e["onUse"].get("cooldownMs")
            out.append(f"Use: {what}" + (f" ({_secs(cd)} cooldown)" if cd else ""))
        elif "proc" in e:
            p = e["proc"]
            rate = (f"about {p['ppm']:g} per minute" if p.get("ppm") else
                    f"{p['procChance'] * 100:g}% chance" if p.get("procChance") else "")
            if p.get("icdMs"):
                rate += f", {_secs(p['icdMs'])} cooldown"
            out.append(f"Chance on hit: {what}" + (f" ({rate.lstrip(', ')})" if rate else ""))
        else:
            out.append(f"Equip: {what}")
    return out


def effect_lines(iid, it):
    return wowhead_effects(iid) or sim_effects(it)


def card(iid):
    it = db[iid]
    so = it.get("scalingOptions", {}).get("0", {})
    t = it.get("type")
    if t == 13:
        kind = [HT.get(it.get("handType"), ""), WT.get(it.get("weaponType"), "")]
    else:
        kind = [TYPE.get(t, ""), RWT.get(it.get("rangedWeaponType"), "") if t == 14
                else ARM.get(it.get("armorType"), "") if t not in (2, 11, 12) else ""]
    stats = so.get("stats") or {}
    st = []
    for k in ORDER:
        v = stats.get(str(k))
        if not v:
            continue
        if k == 15 and stats.get("14") == v:
            continue  # melee attack power is stored twice
        lab, div = STAT.get(k, (f"stat {k}", 1))
        if k == 27:
            st.append([f"{v} Armor", 0])
        elif div > 1:
            st.append([f"Equip: +{v / div:g}{lab}", 1])
        else:
            st.append([f"+{v} {lab}", 0 if k in (0, 1, 2, 3, 13, 32, 33, 34, 35, 36) else 1])
    w = None
    if so.get("weaponDamageMin"):
        sp = it.get("weaponSpeed") or 0
        w = [so["weaponDamageMin"], so["weaponDamageMax"], sp,
             round((so["weaponDamageMin"] + so["weaponDamageMax"]) / 2 / sp, 1) if sp else 0]
    fx = effect_lines(iid, it) if it.get("itemEffects") else []
    return {"n": it["name"], "q": it.get("quality", 3), "k": [x for x in kind if x], "il": so.get("ilvl"),
            "w": w, "st": st, "fx": fx}


