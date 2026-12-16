"""Builds the tabbed rogue cheat sheet (sub-cheatsheet.html) from the sim results in this folder."""
import json
import os
import re
from pathlib import Path

HERE = Path(__file__).resolve().parent
db = {i["id"]: i for i in json.load(open(os.path.expanduser("~/.cache/forever-sim/current/db.json")))["items"]}
__import__("sys").path.insert(0, str(HERE.parent / "scripts"))
import item_patches  # noqa: E402
item_patches.apply(db)  # Blizzard's item changes WoWSims does not have yet, so the cards show today's numbers
trees = json.load(open(HERE / "trees.json"))

SL = {"MAIN_HAND": "Main hand", "OFF_HAND": "Off hand", "FINGER_2": "Ring", "FINGER_1": "Ring", "TRINKET_1": "Trinket",
      "TRINKET_2": "Trinket", "HEAD": "Head", "NECK": "Neck", "SHOULDER": "Shoulder", "BACK": "Back", "CHEST": "Chest",
      "WRIST": "Wrist", "HANDS": "Hands", "WAIST": "Waist", "LEGS": "Legs", "FEET": "Feet", "RANGED": "Ranged"}
TYPE = {1: "Head", 2: "Neck", 3: "Shoulder", 4: "Back", 5: "Chest", 6: "Wrist", 7: "Hands", 8: "Waist", 9: "Legs",
        10: "Feet", 11: "Finger", 12: "Trinket", 13: "Weapon", 14: "Ranged"}
ARM = {1: "Cloth", 2: "Leather", 3: "Mail", 4: "Plate"}
WT = {1: "Axe", 2: "Dagger", 3: "Fist Weapon", 4: "Mace", 9: "Sword"}
HT = {1: "Main Hand", 2: "One-Hand", 3: "Off Hand", 4: "Two-Hand"}
STAT = {0: ("Strength", 1), 1: ("Agility", 1), 2: ("Stamina", 1), 3: ("Intellect", 1), 13: ("Spirit", 1),
        14: ("Attack Power", 1), 15: ("Ranged Attack Power", 1), 17: ("% chance to hit", 10),
        18: ("% chance to crit", 14), 22: ("Defense", 1), 30: ("Arcane Resistance", 1), 31: ("Fire Resistance", 1),
        32: ("Frost Resistance", 1), 33: ("Nature Resistance", 1), 34: ("Shadow Resistance", 1),
        5: ("Spell Damage", 1), 4: ("Healing", 1)}
ORDER = [27, 1, 0, 2, 14, 15, 17, 18, 3, 13, 5, 4, 22, 30, 31, 32, 33, 34]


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
        kind = [TYPE.get(t, ""), ARM.get(it.get("armorType"), "") if t not in (2, 11, 12, 14) else ""]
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
            st.append([f"+{v} {lab}", 1 if k in (14, 15, 5, 4) else 0])
    w = None
    if so.get("weaponDamageMin"):
        sp = it.get("weaponSpeed") or 0
        w = [so["weaponDamageMin"], so["weaponDamageMax"], sp,
             round((so["weaponDamageMin"] + so["weaponDamageMax"]) / 2 / sp, 1) if sp else 0]
    fx = effect_lines(iid, it) if it.get("itemEffects") else []
    return {"n": it["name"], "q": it.get("quality", 3), "k": [x for x in kind if x], "il": so.get("ilvl"),
            "w": w, "st": st, "fx": fx}


cards = {}
armory = json.load(open(os.path.expanduser("~/.cache/forever-sim/character.json")))
worn = {e["slot"]: e["id"] for e in armory["items"]}


def rows(path):
    r = json.load(open(HERE / path))
    out = []
    for i in r["items"]:
        if i["dps"] < 3:
            continue
        rep = {"MAIN_HAND": r.get("mh"), "OFF_HAND": r.get("oh")}.get(i["slot"]) or worn.get(i["slot"])
        out.append([i["id"], SL[i["slot"]], rep, i["boss"], i["raid"], i["dps"]])
        cards[i["id"]] = card(i["id"])
        if rep:
            cards[rep] = card(rep)
    return out, r["base"]


sub_rows, sub_base = rows("upgrades.json")
HIST = Path(os.path.expanduser("~/.cache/forever-sim/loot/history.json"))
history = json.load(open(HIST)) if HIST.exists() else []
SEEN = Path(os.path.expanduser("~/.cache/forever-sim/loot/seen.json"))
since = __import__("datetime").date.fromtimestamp(SEEN.stat().st_ctime).isoformat() if SEEN.exists() else "today"


def newloot_for(build):
    """The daily loot watch's finds for one build, newest day first (items worth +3 DPS or more, and sets)."""
    days = []
    for h in reversed([h for h in history if h["build"] == build][-14:]):
        items = [[r["id"], SL[r["slot"]], r["source"], r["dps"]] for r in h["items"] if r["dps"] >= 3][:10]
        for r in items:
            cards[r[0]] = card(r[0])
        best = {}
        for st in h.get("sets") or []:
            if st["set"] not in best or st["dps"] > best[st["set"]]["dps"]:
                best[st["set"]] = st
        sets = [[x["set"], x["pieces"], x["dps"]] for x in best.values() if x["dps"] >= 3]
        days.append({"date": h["date"], "release": h["release"], "n": h["new_items"], "u": h["new_usable"],
                     "items": items, "sets": sets})
    return {"since": since, "days": days}
WEAPONS = {12940: "Sacred Charge", 13368: "Bonescraper", 14024: "Frightalon"}


def game_for(name):
    path = HERE / f"game-{name}.json"
    if not path.exists():
        return None
    game = json.load(open(path))
    for r in game["rows"]:
        cards[r[0]] = card(r[0])
        if r[2]:
            cards[r[2]] = card(r[2])
    for st in game["sets"]:
        for i in st[2]:
            cards[i] = card(i)
    pair = f"{WEAPONS.get(game.get('mh'), 'your main hand')} and {WEAPONS.get(game.get('oh'), 'your off hand')}"
    return {"rows": game["rows"], "sets": game["sets"],
            "note": ("Every rogue item of item level 55 and up that is in the game now (phase 1; Alliance PvP gear "
                     "only). Every weapon is simmed for real; other slots are screened with stat weights simmed for this "
                     "spec on your gear, and the best 10 per slot are simmed for real, plus every item with a proc or "
                     "use effect. Baseline " + f"{game['base']:.0f}"
                     + f" DPS with {pair}. Sets are simmed as whole groups: the pieces listed are added together, set "
                     "bonuses counted, and whatever they replace (your Shadowcraft or Devilsaur bonus) is counted too. "
                     "The daily loot watch adds new items as the sim data gets them. Shadowcraft is left out: you "
                     "own 6 pieces with the Tunic, and on your current gear the Boots add about +1 and the Cap -2.")}
venom_rows, venom_base = rows("up-venom.json")
muti_rows, muti_base = rows("up-muti.json")

POISONS = ("Instant Poison on the main hand, Deadly Poison on the off hand. Mongoose, Juju Might, "
           "Major Frenzy Potion, Thistle Tea.")
STATS = ("Hit up to the 8% soft cap. Past it, hit is worth much less, and crit and attack power are worth about "
         "the same. Gear Gauge's tooltips use weights simmed on your own gear.")
_snap = re.search(r"snapshot (\d{4}-\d{2}-\d{2})", armory.get("fetched", ""))
SNAP = __import__("datetime").date.fromisoformat(_snap.group(1)).strftime("%-d %B") if _snap else "recent"
UPNOTE = ("Every rogue-usable drop in the three raids, simmed one at a time on your Armory gear (snapshot " + SNAP + ") "
          "on a three-minute boss with raid buffs, with the stats from Blizzard's 14 December buff to Onyxia, Barrow "
          "Deeps and Hyjal loot (every raid weapon went from item level 65 to 70, about +9% weapon damage). Hover an item for its stats; click it for Wowhead. Only items worth "
          "+3 DPS or more are listed; the sim's noise is about ±2. Loot tables are early and provisional; three Barrow "
          "Deeps bosses have no known drops yet.")

SPECS = [
    {
        "id": "sub", "tab": "Subtlety", "title": "Subtlety Death Mark",
        "h1": "Subtlety Death Mark: spend combo points on Death Mark, keep three bleeds and Slice and Dice rolling",
        "lede": ("12 / 8 / 31. The build for boss fights of a minute or more: on your gear it sims <b>961 DPS</b> on a "
                 "three-minute boss, about 10% ahead of Combat Venom and Mutilate (870 and 871). On trash that dies in "
                 "under about 45 seconds they catch up, and on bosses immune to bleeds (elementals) it falls about 20% "
                 "behind both."),
        "code": "00530301-320003-025210231321101151", "trees": trees["sub"],
        "kit": [["Weapons", "Dal'Rend's Sacred Charge main hand (Crusader, or Fiery Weapon), Bonescraper off hand. The "
                 "main hand matters about 5 times as much as the off hand, so spend rolls on main hands."],
                ["Poisons and consumables", POISONS], ["Stat priority", STATS]],
        "free": ("<b>Weapons:</b> you already wear the pair this spec wants, Sacred Charge and Bonescraper; a raid main "
                 "hand is the biggest upgrade."),
        "rows": sub_rows, "game": game_for("sub"), "newloot": newloot_for("Subtlety Death Mark"),
        "upnote": (UPNOTE + f" Baseline {sub_base:.0f} DPS with Sacred Charge and Bonescraper, as worn. Nothing here "
                   "beats your Devilsaur gloves and leggings (set bonus), your Shadowcraft shoulders and bracers, or "
                   "Hand of Justice and Blackhand's Breadth; Moonsplitter Cord now edges out the Shadowcraft belt. "
                   "Grimstitch pieces are scored singly."),
        "opener": [
            ["−2 s", "<b>Stealth, then Premeditation.</b> 2 combo points before the pull."],
            ["0 s", "<b>Garrote</b> from stealth."],
            ["1 s", "<b>Death Mark</b> straight away: you are already on 4 combo points (on 3, Shank first). "
                    "<b>Eureka</b> with it."],
            ["2–4 s", "<b>Slice and Dice</b> on the first points you have, and <b>Shank</b>."],
            ["4–8 s", "<b>Hemorrhage</b>, then <b>Rupture</b> at 4 or more."],
            ["8–14 s", "<b>Hemorrhage</b>, <b>Shank</b> when it is back, <b>Death Mark</b> again when it is ready."],
            ["~14 s", "<b>Ghostly Strike</b> as Garrote nears its last 4 seconds, then <b>Garrote</b>. From here, "
                      "follow the priority."],
        ],
        "opennote": "The sim's own first 18 seconds, two runs with different luck, same order.",
        "prio": json.loads(open(HERE / "P.sub.js").read()),
        "dmg": json.loads(open(HERE / "D.sub.js").read()),
        "dmgnote": "Share of total damage over 10,000 three-minute boss fights. Red rows are the ones the rotation controls.",
        "rules": ["Death Mark at 4 combo points or more. Never Eviscerate.",
                  "Garrote, Rupture and Slice and Dice never fall off.",
                  "Ghostly Strike, then Garrote. Vanish, then Garrote, when Ghostly Strike is down.",
                  "Stop Hemorrhage when Garrote or Slice and Dice is about to drop, so the energy is there."],
    },
    {
        "id": "venom", "tab": "Combat Venom", "title": "Combat Venom",
        "h1": "Combat Venom: Sinister Strike to five, Eviscerate, keep Slice and Dice up",
        "lede": ("21 / 30 / 0. The simple build: one builder, one finisher, Slice and Dice, and Blade Flurry and Cold "
                 "Blood on cooldown. On your gear it sims <b>870 DPS</b> on a three-minute boss, about 9% behind "
                 "Subtlety, but it hardly uses bleeds, so it keeps its damage on bleed-immune bosses, and it is level "
                 "with Subtlety or ahead on fights under about 45 seconds. The pick for dungeons and elementals."),
        "code": "00530320241001-320013220201232115", "trees": trees["venom"],
        "kit": [["Weapons", "Dal'Rend's Sacred Charge main hand, Bonescraper off hand (870 DPS). A slow sword in the "
                 "main hand: Sinister Strike and Eviscerate build on it. Frightalon in the off hand is 4 DPS behind."],
                ["Poisons and consumables", POISONS], ["Stat priority", STATS]],
        "free": ("<b>Weapons first:</b> this spec wants Dal'Rend's Sacred Charge in the main hand. The table below "
                 "assumes Sacred Charge and Bonescraper."),
        "rows": venom_rows, "game": game_for("venom"), "newloot": newloot_for("Combat Venom"),
        "upnote": (UPNOTE + f" Baseline {venom_base:.0f} DPS with Sacred Charge and Bonescraper."),
        "opener": [
            ["−2 s", "<b>Stealth.</b>"],
            ["0 s", "<b>Garrote</b> from stealth, and <b>Blade Flurry</b>."],
            ["1 s", "<b>Slice and Dice</b> on the first combo point, with <b>Eureka</b>."],
            ["2–3 s", "<b>Sinister Strike</b>, then <b>Shank</b>."],
            ["4–7 s", "<b>Sinister Strike</b> to 5 points."],
            ["7–8 s", "<b>Cold Blood</b>, then <b>Eviscerate</b>."],
            ["8 s on", "<b>Sinister Strike</b>, <b>Shank</b> when it is back, <b>Eviscerate</b> at 5, and "
                       "<b>Slice and Dice</b> again the moment it drops (about 15–18 s)."],
        ],
        "opennote": "The sim's own first 18 seconds, two runs with different luck, same order.",
        "prio": [
            ["Garrote", "From stealth, to open. Vanish, then Garrote, once in a long fight when Garrote has dropped.", 0],
            ["Blade Flurry", "On cooldown.", 1],
            ["Cooldowns", "Major Frenzy Potion, on-use trinkets and Thistle Tea while Slice and Dice is up.", 0],
            ["Shank", "At 80 energy or less, whenever it is off cooldown.", 0],
            ["Slice and Dice", "When it has fallen off, at any number of combo points.", 1],
            ["Cold Blood", "At 5 combo points, right before Eviscerate.", 0],
            ["Eviscerate", "At 5 combo points.", 1],
            ["Sinister Strike", "Filler. Hold it if pressing it would leave too little energy for Slice and Dice "
                                "when it is about to drop.", 1],
        ],
        "dmg": [["Sinister Strike", 22.2, 1], ["Poisons", 19.0, 0], ["Off-hand swings", 16.6, 0],
                ["Main-hand swings", 15.6, 0], ["Eviscerate", 12.3, 1], ["Windfury", 8.7, 0],
                ["Fiery Weapon", 1.9, 0], ["Shank", 1.6, 1], ["Garrote", 0.8, 1], ["Hand of Justice", 0.6, 0]],
        "dmgnote": "Share of total damage over 8,000 three-minute boss fights on your gear. Red rows are the ones the rotation controls.",
        "rules": ["Eviscerate at 5 combo points, with Cold Blood when it is ready.",
                  "Slice and Dice never falls off; refresh it at any number of points.",
                  "Blade Flurry and Shank on cooldown.",
                  "Sinister Strike is the only builder. No Rupture: Flawless Execution makes Eviscerate the finisher."],
    },
    {
        "id": "muti", "tab": "Mutilate", "title": "Mutilate",
        "h1": "Mutilate: two daggers, Mutilate for points, Eviscerate at three",
        "lede": ("31 / 19 / 1. Daggers in both hands. Mutilate gives 2 combo points, so finishers come fast: Eviscerate "
                 "at 3 or more, Cold Blood on cooldown, Slice and Dice up. On your gear it sims <b>871 DPS</b> on a "
                 "three-minute boss, level with Combat Venom and about 9% behind Subtlety. Like Venom, it barely uses "
                 "bleeds and keeps up on short fights."),
        "code": "00530311231251031-32030302020103-001", "trees": trees["muti"],
        "kit": [["Weapons", "Daggers in both hands: Bonescraper main hand, Frightalon off hand (871 DPS, what you wear "
                 "now). A sword in the main hand switches Mutilate off: 288 DPS."],
                ["Poisons and consumables", POISONS], ["Stat priority", STATS]],
        "free": ("<b>Weapons:</b> this spec wants daggers in both hands, Bonescraper and Frightalon. Only daggers "
                 "are listed below."),
        "rows": muti_rows, "game": game_for("muti"), "newloot": newloot_for("Asn Muti"),
        "upnote": (UPNOTE + f" Baseline {muti_base:.0f} DPS with Bonescraper and Frightalon."),
        "opener": [
            ["−2 s", "<b>Stealth.</b>"],
            ["0 s", "<b>Garrote</b> from stealth."],
            ["1 s", "<b>Slice and Dice</b> on the first combo point, with <b>Eureka</b>."],
            ["2–3 s", "<b>Shank</b>, then <b>Mutilate</b>."],
            ["4 s", "<b>Cold Blood</b> and <b>Eviscerate</b> at 3 or more."],
            ["5 s on", "<b>Mutilate</b>, <b>Eviscerate</b> at 3 or more, <b>Shank</b> when it is back, <b>Cold Blood</b> "
                       "on cooldown, and <b>Slice and Dice</b> again the moment it drops (about 16 s)."],
        ],
        "opennote": "The sim's own first 18 seconds, two runs with different luck, same order.",
        "prio": [
            ["Garrote", "From stealth, to open. Vanish, then Garrote, once in a long fight when Garrote has dropped.", 0],
            ["Cooldowns", "Major Frenzy Potion, on-use trinkets and Thistle Tea while Slice and Dice is up.", 0],
            ["Shank", "At 80 energy or less, whenever it is off cooldown.", 0],
            ["Slice and Dice", "When it has fallen off, at any number of combo points.", 1],
            ["Cold Blood", "At 4 combo points or more, right before Eviscerate.", 0],
            ["Eviscerate", "At 3 combo points or more.", 1],
            ["Mutilate", "Filler. Hold it if pressing it would leave too little energy for Slice and Dice when it is "
                         "about to drop.", 1],
        ],
        "dmg": [["Eviscerate", 25.0, 1], ["Mutilate", 22.1, 1], ["Poisons", 20.4, 0], ["Main-hand swings", 14.8, 0],
                ["Off-hand swings", 7.9, 0], ["Windfury", 5.6, 0], ["Fiery Weapon", 1.5, 0], ["Garrote", 1.2, 1],
                ["Shank", 0.7, 1]],
        "dmgnote": "Share of total damage over 8,000 three-minute boss fights on your gear. Red rows are the ones the rotation controls.",
        "rules": ["Eviscerate at 3 combo points or more; Mutilate makes 2 at a time.",
                  "Cold Blood on cooldown, before an Eviscerate at 4 or more.",
                  "Slice and Dice never falls off.",
                  "Daggers only, both hands."],
    },
]

style = open(HERE / "style.css").read()
style += """
.tabs{display:flex;flex-wrap:wrap;gap:8px;margin-top:20px}
.tabs button{border-color:var(--line);background:var(--panel)}
.tabs button[aria-selected=true]{border-color:var(--red);background:var(--redbg)}
.top{padding-bottom:0}
.kicker{font:400 18px/1.2 Marcellus,Georgia,serif;color:var(--steel);margin:0 0 10px}
.sub3{font:400 20px/1.2 Marcellus,Georgia,serif;margin:22px 0 10px}
.sub3 small{font:400 14px Inter,system-ui,sans-serif;color:var(--dim)}
table.up td.it small{display:block;color:var(--dim);font-size:13px;font-weight:400}
"""

data = json.dumps({"specs": SPECS, "cards": cards}, ensure_ascii=False, separators=(",", ":"))

html = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Rogue Cheat Sheets</title>
<meta name="claude:search" content="Raid cheat sheets for a WoW Forever rogue, one tab per build: Subtlety Death Mark, Combat Venom and Mutilate. Each tab has the talent trees, weapons and poisons, a ranked list of raid drops that upgrade the current gear with item hover cards and Wowhead links, the opener, the rotation priority and where the damage comes from. Dark reference card styled like an in-game talent window.">
<link rel="preconnect" href="https://fonts.googleapis.com"><link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link href="https://fonts.googleapis.com/css2?family=Marcellus&family=Inter:wght@400;500;600&display=swap" rel="stylesheet">
<style>""" + style + """</style>
</head>
<body>
<header class="band top">
  <p class="kicker">Rogue cheat sheets</p>
  <div class="tabs" role="tablist" aria-label="Build" id="tabs"></div>
</header>
<main id="panel" role="tabpanel"></main>
<footer class="band">
  <p class="note">From WoWSims Forever v1.0.37 on your Armory gear (snapshot 10 December), with Instant Poison on the main hand and Deadly Poison on the off hand. A single-target three-minute fight against a level 63 boss, with full raid buffs, unless a section says otherwise; the Subtlety damage chart is from an earlier run on your PvP set. Ability details come from how the sim models them, so check exact cooldowns in the in-game tooltips.</p>
</footer>
<script>
{
const DATA=""" + data + """;
const C=DATA.cards, S=DATA.specs;
const esc=s=>String(s).replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const WH=id=>`https://www.wowhead.com/forever/item=${id}`;
const QC={2:'q2',3:'q3',4:'q4',5:'q5'};
const link=(id,cls='')=>{const c=C[id];return c?`<a class="itm ${QC[c.q]||''} ${cls}" href="${WH(id)}" target="_blank" rel="noopener" data-id="${id}">${esc(c.n)}</a>`:''};
function treesHtml(T){return T.map(tr=>{const pts=tr.t.reduce((a,x)=>a+x[3],0);
  const cells=tr.t.map(([r,c,n,v,m])=>`<div class="t${v?' on':''}${v&&v===m?' cap':''}" style="grid-row:${r+1};grid-column:${c+1}" title="${esc(n)}"><span>${esc(n)}</span><span class="r">${v?v+'/'+m:''}</span></div>`).join('');
  return `<div class="tree"><h3>${esc(tr.n)}<span>${pts}</span></h3><div class="grid">${cells}</div></div>`;}).join('');}
function rowsHtml(sp,raid){return sp.rows.filter(r=>!raid||r[4]===raid).map(([id,sl,rep,boss,rd,d])=>`<tr><td class="it">${link(id)}</td><td>${esc(sl)}</td><td class="hide">${rep?link(rep,'old'):''}</td><td>${esc(boss)}<small>${esc(rd)}</small></td><td class="n">+${d.toFixed(1)}</td></tr>`).join('')||'<tr><td colspan="5">No upgrades from this raid.</td></tr>';}
function newlootHtml(nl){
  const body=nl.days.length?nl.days.map(d=>`<div class="day"><h3 class="sub3">${esc(d.date)} <small>${d.n} new items in ${esc(d.release)}, ${d.u} a rogue can use</small></h3>
   ${d.items.length||d.sets.length?`<ul class="rules">${d.sets.map(([n,k,v])=>`<li><b>+${v.toFixed(1)}</b> ${esc(n)}, ${k} pieces worn</li>`).join('')}${d.items.map(([id,sl,so,v])=>`<li><b>+${v.toFixed(1)}</b> ${link(id)} (${esc(sl)}): ${esc(so)}</li>`).join('')}</ul>`:'<p class="note">Nothing worth +3 DPS or more.</p>'}</div>`).join('')
   :`<p class="note">Nothing new since the watch started on ${esc(nl.since)}.</p>`;
  return `<section class="band" aria-labelledby="nh"><h2 id="nh">New loot</h2>${body}
  <p class="note">The loot watch checks twice a day for items new in the sim's data and sims each one on your gear for this spec.</p></section>`;}
function gameHtml(g){
  return `<section class="band" aria-labelledby="gh"><h2 id="gh">Biggest upgrades anywhere in the game</h2>
  <h3 class="sub3">Sets worn together</h3>
  <div class="tblwrap"><table class="up"><thead><tr><th>Set</th><th>Pieces to add</th><th>Where</th><th class="n">DPS</th></tr></thead><tbody>${g.sets.map(([n,k,ids,so,d])=>`<tr><td class="it"><b>${esc(n)}</b><small>${k} pieces worn</small></td><td>${ids.map(i=>link(i)).join(', ')}</td><td>${esc(so)}</td><td class="n">+${d.toFixed(1)}</td></tr>`).join('')}</tbody></table></div>
  <h3 class="sub3">Single items</h3>
  <div class="tblwrap"><table class="up"><thead><tr><th>Item</th><th>Slot</th><th class="hide">Replaces</th><th>Where</th><th class="n">DPS</th></tr></thead><tbody>${g.rows.map(([id,sl,rep,so,d])=>`<tr><td class="it">${link(id)}</td><td>${esc(sl)}</td><td class="hide">${rep?link(rep,'old'):''}</td><td>${esc(so)}</td><td class="n">+${d.toFixed(1)}</td></tr>`).join('')}</tbody></table></div>
  <p class="note">${esc(g.note)}</p></section>`;}
function panelHtml(sp){
  const max=Math.max(...sp.dmg.map(d=>d[1]));
  return `<section class="band"><h1>${esc(sp.h1)}</h1><p class="lede">${sp.lede}</p>
  <div class="code"><code id="tc">${esc(sp.code)}</code><button id="cp" type="button">Copy talent code</button></div></section>
  <section class="band" aria-label="Talent trees"><div class="trees">${treesHtml(sp.trees)}</div>
  <p class="note">Rows and columns match the in-game window. Lit cells are the talents to take; the number is the rank. Paste the code into the WoWSims Talents tab to check it.</p></section>
  <section class="band"><div class="kit">${sp.kit.map(([h,p])=>`<div><h4>${esc(h)}</h4><p>${esc(p)}</p></div>`).join('')}</div></section>
  ${sp.newloot?newlootHtml(sp.newloot):''}
  <section class="band" aria-labelledby="uph"><h2 id="uph">Raid upgrades for your gear</h2><p class="free">${sp.free}</p>
  <div class="chips" role="group" aria-label="Filter by raid">${[['','All raids'],['Hyjal Summit','Hyjal Summit'],['Barrow Deeps','Barrow Deeps'],["Onyxia's Lair","Onyxia's Lair"]].map(([v,l],i)=>`<button type="button" data-raid="${esc(v)}" aria-pressed="${i?'false':'true'}">${esc(l)}</button>`).join('')}</div>
  <div class="tblwrap"><table class="up"><thead><tr><th>Item</th><th>Slot</th><th class="hide">Replaces</th><th>Drops from</th><th class="n">DPS</th></tr></thead><tbody id="uptb">${rowsHtml(sp,'')}</tbody></table></div>
  <p class="note">${esc(sp.upnote)}</p></section>
  ${sp.game?gameHtml(sp.game):''}
  <section class="band two"><div><h2>Opener</h2><ol class="open">${sp.opener.map(([t,h])=>`<li><time>${esc(t)}</time><span>${h}</span></li>`).join('')}</ol>
  <p class="opennote">${esc(sp.opennote)}</p><h2>Rotation, top row first</h2>
  <ol class="prio">${sp.prio.map(([a,w,k])=>`<li class="${k?'key':''}"><b>${esc(a)}</b><span>${esc(w)}</span></li>`).join('')}</ol></div>
  <div class="side"><h2>Where the damage comes from</h2><div class="bars">${[...sp.dmg].sort((a,b)=>b[1]-a[1]).map(([n,v,k])=>`<div class="row${k?' key':''}"><span>${esc(n)}</span><div class="bar"><i style="width:${(v/max*100).toFixed(1)}%"></i></div><em>${v}%</em></div>`).join('')}</div>
  <p>${esc(sp.dmgnote)}</p><h4>Rules of thumb</h4><ul class="rules">${sp.rules.map(r=>`<li>${esc(r)}</li>`).join('')}</ul></div></section>`;}
const tabs=document.getElementById('tabs'), panel=document.getElementById('panel');
tabs.innerHTML=S.map(sp=>`<button type="button" role="tab" id="tab-${sp.id}" aria-controls="panel" aria-selected="false" tabindex="-1">${esc(sp.tab)}</button>`).join('');
let current=null;
function show(id,focus){const sp=S.find(s=>s.id===id)||S[0];current=sp;
  tabs.querySelectorAll('[role=tab]').forEach(b=>{const on=b.id==='tab-'+sp.id;b.setAttribute('aria-selected',on);b.tabIndex=on?0:-1;if(on&&focus)b.focus();});
  panel.setAttribute('aria-labelledby','tab-'+sp.id);panel.innerHTML=panelHtml(sp);document.title=sp.title+' · Rogue Cheat Sheets';
  try{history.replaceState(null,'','#'+sp.id)}catch(e){}
  try{localStorage.setItem('rogue-tab',sp.id)}catch(e){}
  tipEl.hidden=true;}
tabs.addEventListener('click',e=>{const b=e.target.closest('[role=tab]');if(b)show(b.id.slice(4));});
tabs.addEventListener('keydown',e=>{const i=S.indexOf(current);let n=null;
  if(e.key==='ArrowRight')n=(i+1)%S.length;else if(e.key==='ArrowLeft')n=(i-1+S.length)%S.length;else if(e.key==='Home')n=0;else if(e.key==='End')n=S.length-1;
  if(n!==null){e.preventDefault();show(S[n].id,true);}});
panel.addEventListener('click',async e=>{
  const chip=e.target.closest('.chips button');
  if(chip){panel.querySelectorAll('.chips button').forEach(x=>x.setAttribute('aria-pressed',x===chip?'true':'false'));document.getElementById('uptb').innerHTML=rowsHtml(current,chip.dataset.raid);return;}
  const cp=e.target.closest('#cp');
  if(cp){try{await navigator.clipboard.writeText(current.code);cp.textContent='Copied'}catch(err){cp.textContent='Select the code to copy'}setTimeout(()=>cp.textContent='Copy talent code',2000);}
});
const tipEl=document.createElement('div');tipEl.className='tip';tipEl.setAttribute('role','tooltip');tipEl.hidden=true;document.body.appendChild(tipEl);
function tipHtml(id){const c=C[id];if(!c)return '';const L=[];
 L.push(`<div class="tn ${QC[c.q]||''}">${esc(c.n)}</div>`);
 if(c.il)L.push(`<div class="ti">Item Level ${c.il}</div>`);
 if(c.k.length)L.push(`<div class="tk"><span>${esc(c.k[0])}</span><span>${esc(c.k[1]||'')}</span></div>`);
 if(c.w)L.push(`<div class="tk"><span>${c.w[0]} - ${c.w[1]} Damage</span><span>Speed ${c.w[2].toFixed(2)}</span></div><div>(${c.w[3].toFixed(1)} damage per second)</div>`);
 c.st.forEach(([t,g])=>L.push(`<div class="${g?'tg':''}">${esc(g&&!t.startsWith('Equip')?'Equip: '+t:t)}</div>`));
 c.fx.forEach(t=>L.push(`<div class="tg">${esc(t)}</div>`));
 L.push(`<div class="tf">Click to open on Wowhead</div>`);return L.join('');}
function placeTip(x,y){const r=tipEl.getBoundingClientRect(),m=12;let l=x+16,t=y+16;
 if(l+r.width>innerWidth-m)l=Math.max(m,x-r.width-16);if(t+r.height>innerHeight-m)t=Math.max(m,innerHeight-r.height-m);
 tipEl.style.left=l+'px';tipEl.style.top=t+'px';}
function showTip(a,x,y){tipEl.innerHTML=tipHtml(a.dataset.id);tipEl.hidden=false;placeTip(x,y);}
document.addEventListener('mouseover',e=>{const a=e.target.closest&&e.target.closest('a.itm');if(a)showTip(a,e.clientX,e.clientY);});
document.addEventListener('mousemove',e=>{if(!tipEl.hidden&&e.target.closest&&e.target.closest('a.itm'))placeTip(e.clientX,e.clientY);});
document.addEventListener('mouseout',e=>{const a=e.target.closest&&e.target.closest('a.itm');if(a&&!a.contains(e.relatedTarget))tipEl.hidden=true;});
document.addEventListener('focusin',e=>{const a=e.target.closest&&e.target.closest('a.itm');if(a){const r=a.getBoundingClientRect();showTip(a,r.left,r.bottom);}});
document.addEventListener('focusout',e=>{if(e.target.closest&&e.target.closest('a.itm'))tipEl.hidden=true;});
document.addEventListener('keydown',e=>{if(e.key==='Escape')tipEl.hidden=true;});
let start=(location.hash||'').slice(1);
if(!S.some(s=>s.id===start)){try{start=localStorage.getItem('rogue-tab')||''}catch(e){start=''}}
show(start||'sub');
}
</script>
</body>
</html>
"""
(HERE / "sub-cheatsheet.html").write_text(html)
print("rows", len(sub_rows), len(venom_rows), len(muti_rows), "cards", len(cards))
