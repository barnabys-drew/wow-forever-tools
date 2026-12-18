#!/usr/bin/env python3
"""Raid report card: one raid night's combat log -> a tier-list page (S to D) with every raider's Armory model.

    raid_report.py                         newest log that has boss encounters
    raid_report.py --log PATH              a specific WoWCombatLog*.txt
    raid_report.py --from-wcl CODE|URL     a night someone else recorded: rebuilds the log from their Warcraft Logs
                                           upload (scripts/wcl_log.py) and takes its percentiles from the same report
    raid_report.py --notes nights/example.json   hand-written context and text overrides for that night
    raid_report.py --title "..."           page title

Writes OUT/site/ (index.html, img/, bg/) ready to publish as an artifact, plus OUT/notes.draft.json: the
generated text for every player in the notes format, to copy into raidreport/nights/<date>.json and edit.
OUT defaults to ~/.cache/forever-sim/raids/<date>/.

How grading works (tuned so the 2026-12-12 night reproduces its hand-made grades):
  damage dealers  score = output - 0.6 * early deaths per pull - 0.05 * deaths on kills
                  output = damage per second while alive / median of the raid's damage dealers that pull
  healers         score = output - 0.4 * early deaths per pull,  output = effective healing per second / healer median
  tanks           score = 1.0 - 0.8 * early deaths per pull - 0.05 * deaths on kills   (the log has no threat)
  tiers           S >= 1.35, A >= 0.88, B >= 0.72, C >= 0.55, else D
  cleansing      + 0.015 per harmful effect removed from the raid per pull (not tanks; totem pulses count);
                  healers - 0.10 for each debuff type their class removes that hit every pull and they never removed
An early death is one on a kill, or more than 20 s before a wipe ended. Damage to friendly units never counts.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import shutil
import statistics as st
import subprocess
import sys
import urllib.parse
import urllib.request
from collections import Counter, defaultdict, deque
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "scripts"))
import combatlog as cl  # noqa: E402
import wcl  # noqa: E402
import wcl_log  # noqa: E402
import forever_sim as fs  # noqa: E402
import spec_sim  # noqa: E402
sys.path.insert(0, str(HERE))
import checklists as ck  # noqa: E402
import trinkets  # noqa: E402
import peers  # noqa: E402
import gear_tips  # noqa: E402
import boss_factor  # noqa: E402

ck.WATCH_AURAS |= trinkets.buff_names()
ck.WATCH_CASTS |= trinkets.buff_names()

FEIGN_S = 6.0           # a "death" followed by the raider's own cast or attack this soon was Feign Death
FEIGN_EVS = {"SPELL_CAST_SUCCESS", "SWING_DAMAGE"}   # a new action: a spell already in flight lands after a real death
HUNTER_SPELLS = {"Auto Shot", "Aimed Shot", "Multi-Shot", "Steady Shot", "Arcane Shot", "Serpent Sting", "Call Pet",
                 "Volley", "Aspect of the Hawk", "Hunter's Mark", "Rapid Fire", "Feign Death"}
REAL_PULL = 40.0        # pulls shorter than this (resets) are left out of averages
EARLY = 20.0            # a death more than this many seconds before a wipe ended is "early"
KILL_WINDOW = 5.0       # damage taken in this window before a death names the killer
IDLE_ALLOW = 2.0        # seconds between casts that are not counted as idle
CURE_CREDIT = 0.015    # score per harmful effect removed from the raid, per pull (a global cooldown plus the healing saved)
MISSED_CURE = 0.10     # healer who could remove a debuff type that hit the raid every pull, and never did
# Boss debuffs by dispel type, checked on wowhead.com/forever/spell=<id>. The log names what was dispelled, not its type,
# so a debuff that someone dispels but is missing here is printed as a warning to add.
DEBUFF_TYPE = {1292328: "Poison",      # Ruinous Blight (Broodweaver Arrax), 15 s
               # the 2026-12-16 raid (Bandalar .. Priestess of the Eclipse): types from what removed them in the
               # log, Remove Curse (2782, 475) for curses, Dispel Magic (988) for magic
               1272973: "Curse",       # Ruination
               1289435: "Curse",       # Tortured Mind
               1271351: "Magic",       # Lunar Mark
               1271352: "Magic",       # Umbral Mark
               1270650: "Magic",       # Lunar Fire
               1270651: "Magic",       # Umbral Fire
               # Hyjal Summit, 2026-12-13 (types from wowhead.com/forever/spell=<id>)
               1258971: "Disease",     # Mycosis
               1290729: "Magic",       # Fel Kindling
               1250381: "Magic",       # Entangling Roots
               1313330: "Magic",       # Arcane Bloom
               1313152: "Curse",       # Curse of the Mountain (5 s)
               1313153: "Curse",       # Curse of the Mountain (10 s, roots)
               1294208: "Poison",      # Slow Poison
               1231580: "Disease"}     # Foul Disease
CURES = {"Poison": {"Druid", "Shaman", "Paladin"}, "Disease": {"Priest", "Shaman", "Paladin"},
         "Magic": {"Priest", "Paladin"}, "Curse": {"Druid", "Mage"}}
CURE_SPELLS = {"Poison": "Abolish Poison or Cure Poison", "Disease": "Abolish Disease or Cure Disease",
               "Magic": "Dispel Magic", "Curse": "Remove Curse"}
# Totems remove their debuff type on a pulse that the log does not show as a dispel. A tracked debuff that ends early,
# undispelled, while a raider's totem is down is credited to that raider.
TOTEMS = {"Poison Cleansing Totem": "Poison", "Disease Cleansing Totem": "Disease"}
TOTEM_LIFE = 120.0
TIERS = [("S", 1.35), ("A", 0.88), ("B", 0.72), ("C", 0.55), ("D", -99)]
# With the night uploaded to Warcraft Logs, grades are world-based: the average kill percentile against everyone of
# the same spec on that boss, with Warcraft Logs' colour bands as tiers, then small adjustments.
SIM_TIERS = [("S", 90), ("A", 80), ("B", 70), ("C", 60), ("D", -999)]
SIM_MIN_ALIVE = 30.0                   # pulls where someone lived less than this are too short to compare
SIM_ITER = 1000
SIM_CACHE = fs.CACHE_DIR / "raids" / "sim-ceilings.json"
WORLD_TIERS = [("S", 95), ("A", 75), ("B", 50), ("C", 25), ("D", -999)]
W_EARLY, W_EARLY_CAP = 2.0, 15.0       # points per early death, at most
W_CURE, W_CURE_CAP = 1.0, 10.0         # points per harmful effect removed per pull, at most (not tanks)
# Utility: other ways of helping the raid, counted inside boss pulls only (same as cleansing) and added to the cleansing
# bonus under the same cap. Points per event per pull. Measured on 12-12: no boss cast anything interruptible, so
# interrupts and purges were zero; the pulls had Rebirth, Blessing of Sacrifice/Protection and Innervate on others.
UTIL_W = {"Interrupts": 2.0,              # a hostile cast stopped: a heal, a bolt or a boss mechanic that did not land
          "Purges": 0.5,                  # a buff dispelled or stolen from an enemy
          "Battle resurrections": 5.0,    # a raider raised in the middle of a pull (Rebirth, a priest or paladin)
          "Innervate / Power Infusion": 3.0,    # on someone else
          "Protection blessings": 1.5,    # Blessing of Protection, Freedom, Sacrifice, Divine Intervention on someone else
          "Raid cooldowns": 2.0}          # Mana Tide Totem, Bloodlust, Heroism
UTIL_CASTS = {"Innervate": "Innervate / Power Infusion", "Power Infusion": "Innervate / Power Infusion",
              "Blessing of Protection": "Protection blessings", "Blessing of Freedom": "Protection blessings",
              "Blessing of Sacrifice": "Protection blessings", "Divine Intervention": "Protection blessings",
              "Hand of Protection": "Protection blessings", "Hand of Freedom": "Protection blessings",
              "Hand of Sacrifice": "Protection blessings",
              "Mana Tide Totem": "Raid cooldowns", "Bloodlust": "Raid cooldowns", "Heroism": "Raid cooldowns"}
W_OFFHEAL, OFFHEAL_UNIT = 1.0, 10000.0   # a non-healer: points per 10k effective healing on others, per pull
W_MISSED = 5.0                         # healer who never removed a debuff type their class can
ARMORY_CACHE = fs.CACHE_DIR / "armory"

# COMBATANT_INFO at each pull lists each raider's "interesting auras": consumables, food and some item buffs (not class
# buffs). Spell id -> (column, name). Names checked on Wowhead's Forever database 2026-12-12.
CONSUMABLES = {
    17626: ("Flask", "Flask of the Titans"), 17627: ("Flask", "Distilled Wisdom"), 17628: ("Flask", "Supreme Power"),
    17629: ("Flask", "Chromatic Resistance"),
    17538: ("Elixir", "Elixir of the Mongoose"), 17539: ("Elixir", "Greater Arcane Elixir"),
    17540: ("Elixir", "Greater Stoneshield"), 11348: ("Elixir", "Elixir of Greater Armor"),
    11334: ("Elixir", "Elixir of Greater Agility"), 3593: ("Elixir", "Elixir of Fortitude"), 11405: ("Elixir", "Elixir of Giants"),
    11474: ("Elixir", "Elixir of Shadow Power"), 26276: ("Elixir", "Elixir of Greater Firepower"), 21920: ("Elixir", "Elixir of Frost Power"),
    1249520: ("Food", "Well Fed (damage)"), 1248420: ("Food", "Well Fed (Agility)"), 1249927: ("Food", "Well Fed (healing)"),
    1249519: ("Food", "Well Fed (attack power)"), 1248406: ("Food", "Well Fed (Stamina)"), 1248422: ("Food", "Well Fed (Strength)"),
    17038: ("Extras", "Winterfall Firewater"), 22789: ("Extras", "Gordok Green Grog"), 25804: ("Extras", "Rumsey Rum Black Label"),
    5665: ("Extras", "Fury of the Bogling"), 18264: ("Extras", "Headmaster's Charge"),
}
# What each grid column counts, shown under the grid. Extras: optional drinks and item buffs on top of flask, elixir
# and food (effects as on Wowhead's Forever database).
COLUMN_KEY = [
    ["Flask", "Flask of the Titans, Distilled Wisdom, Supreme Power or Chromatic Resistance."],
    ["Elixir", "A battle or guardian elixir, such as Mongoose (2% crit for everyone, spells included), Greater "
               "Agility for melee, Greater Arcane for casters, Greater Armor or Stoneshield for tanks."],
    ["Food", "Any Well Fed buff."],
    ["Extras", "Optional drinks and item buffs that stack on top: Winterfall Firewater (+35 attack power, the one for "
               "melee), Gordok Green Grog (+10 Stamina), Rumsey Rum Black Label (+15 Stamina), Fury of the Bogling "
               "(Bogling Root, small melee buff) and Headmaster's Charge (+20 Intellect area buff, casters)."],
    ["Fortitude to Might", "Class buffs from priests, druids, mages and paladins, at the moment the pull started."],
    ["World", "World buffs such as Rallying Cry of the Dragonslayer, Warchief's Blessing or the Dire Maul buffs."],
]
# Elixir of the Mongoose is not here: on Forever its 2% crit is melee, ranged AND spell crit (WoWSims db, buff 17538),
# so it helps casters too.
PHYSICAL = {"Elixir of Greater Agility", "Elixir of Giants", "Winterfall Firewater"}
CASTER = {"Greater Arcane Elixir", "Elixir of Shadow Power", "Elixir of Greater Firepower", "Elixir of Frost Power",
          "Supreme Power", "Distilled Wisdom"}
# Class and world buffs are traced from their aura events; presence at a pull's start is worked out per raider.
RAID_BUFFS = {
    "Power Word: Fortitude": "Fortitude", "Prayer of Fortitude": "Fortitude",
    "Mark of the Wild": "Mark", "Gift of the Wild": "Mark",
    "Arcane Intellect": "Intellect", "Arcane Brilliance": "Intellect",
    "Divine Spirit": "Spirit", "Prayer of Spirit": "Spirit",
    "Blessing of Kings": "Kings", "Greater Blessing of Kings": "Kings",
    "Blessing of Might": "Might", "Greater Blessing of Might": "Might",
    "Blessing of Wisdom": "Wisdom", "Greater Blessing of Wisdom": "Wisdom",
    "Rallying Cry of the Dragonslayer": "World", "Warchief's Blessing": "World", "Spirit of Zandalar": "World",
    "Songflower Serenade": "World", "Fengus' Ferocity": "World", "Mol'dar's Moxie": "World", "Slip'kik's Savvy": "World",
}
JOW_MIN = 10   # Judgement of Wisdom mana returns on a pull before the sim's boss carries it
MANA_CLASSES = {"Mage", "Warlock", "Priest", "Druid", "Shaman", "Paladin", "Hunter"}
BUFF_COLS = ["Flask", "Elixir", "Food", "Extras", "Fortitude", "Mark", "Kings", "Intellect", "Spirit", "Wisdom",
             "Might", "World"]

# Abilities a raider can avoid by moving or positioning, by spell id (from the combat log). Hand-curated: add a line each
# night once a mechanic is understood. Only list damage that some raiders take none of; tank hits, raid-wide pulses
# and dispellable DoTs do not belong here. Source: the 12-12 log (Wowhead has no pages for these custom spells).
AVOIDABLE = {
    # Well of Sorrow: 38 of 50 raider-pulls hit, 12 took none, 0 to 12 hits each; 25 deaths. Moving out works.
    1293604: ("Well of Sorrow", "Violent Swell"),
    # Amethrax: ground effect, hit counts run 0 to 47 on one pull (8 raiders took at most 12), so standing in it is a choice.
    1306262: ("Amethrax", "Unstable Amethyst"),
    # Chillhowl: ground spikes, 1 to 8 hits each on the kill (2 to 17 of the same kind spread unevenly), so some dodge more.
    1305105: ("Chillhowl", "Stalagmite Upheaval"),
    # Chillhowl: thrown boulder, large single hits on 4 of 10 raiders and none on the rest, 1 to 2 hits each.
    1302846: ("Chillhowl", "Snowlder Toss"),
    # Elder Tangleclaw: water totem puddles, 0 to 17 hits per raider (3 raiders took none), 7 of 10 hit.
    1301177: ("Elder Tangleclaw", "Crushing Waters"),
    # Del'lynar Songwood (12-15, two wipes): the Arcane Images' cascade, 1 to 4 hits on 4 of 10 raiders a pull, none on
    # the rest.
    1295641: ("Del'lynar Songwood", "Arcane Cascade"),
    # The 2026-12-16 raid, first night (all 9 killed). Non-tank hits, 18 non-tanks:
    # Ancient of Decay: frontal breath, 5 of 18 hit (top 8.2k), the rest none.
    1258572: ("Ancient of Decay", "Rotting Breath"),
    # Ancient of Decay: the Fungus adds burst, 7 of 18 hit.
    1315458: ("Ancient of Decay", "Spore Explosion"),
    # Time-Lost Battalion: Vaelorian's fire on the ground, 11 of 18, top 19.5k against a median 9.5k.
    1313148: ("Time-Lost Battalion", "Fel Fire"),
    # Time-Lost Battalion: thrown boulders, 11 of 18, top 10.6k against a median 2.6k.
    1291088: ("Time-Lost Battalion", "Boulder Toss"),
    # Sylvestris and Stormwraith: Sylvestris's ground volley, 5 of 18. (1323243 is a trash ranger's, not the boss's.)
    1272606: ("Sylvestris and Stormwraith", "Rain of Arrows"),
    # Kathris the Haunted: vents, mostly on melee; 13 of 18, top 20.1k against a median 1.5k.
    1289433: ("Kathris the Haunted", "Shadow Vent"),
    # Left out on 12-16: Thorns Aura (Bandalar; the price of hitting him in melee), Heaven's Wrath and Storm Leap and
    # Ricochet (13 to 17 of 18 hit, spread), Rotting Spit (Gharalis; targeted), every Priestess ability (Umbral/Lunar
    # Venting, Starfall, Cascade hit 16 to 18 of 18; the Marks are dispellable), Gruesome Wail, Boiling Scream, Haunt.
}
# Left out on purpose, with the reason (revisit when a boss is understood better):
#   Blizzard (Chillhowl, 1311628), Geode Pulse (Amethrax, 1305867), Flame Nova (Tangleclaw fire totem, 1298920),
#   Merciless Flood (Well of Sorrow, 1293569): every raider is hit about evenly, so they read as raid-wide pulses.
#   Rime Slam, Furious Smash, Crystal Breaker, Hydraulic Press, Dreadful Pierce: land on the tanks only.
#   Ruinous Blight (Khalith add): everyone takes it, and it is dispellable. Power Overwhelming is counted as friendly fire.
#   Del'lynar Songwood, after only two short wipes on 12-15: Arcane Orb (1295764) hit all ten and killed eight at once,
#   a raid mechanic; Runic Tempest (1295659), Overflowing Mana (1297905) and Inexorable Advance (1297898) land on one to
#   three raiders, which may be targeted rather than standing in it. Revisit once the fight is understood.
AV_CUT = 15.0       # most a raider loses from survival for avoidable damage per second alive, against the raid's average
AV_FULL = 3.0       # at this multiple of the raid's average avoidable damage rate, the full cut applies (linear from 1x)
AV_MIN = 5000       # a pull where the (non-tank) raid took less avoidable damage than this in total is not judged

SIG = {
    "Warrior": ["Heroic Strike", "Bloodthirst", "Mortal Strike", "Shield Slam", "Sunder Armor", "Revenge", "Whirlwind",
                "Execute", "Battle Shout", "Cleave", "Shield Block", "Taunt", "Overpower", "Slam", "Thunder Clap"],
    "Rogue": ["Sinister Strike", "Hemorrhage", "Eviscerate", "Slice and Dice", "Mutilate", "Backstab", "Death Mark",
              "Garrote", "Rupture", "Shank"],
    "Mage": ["Frostbolt", "Fireball", "Arcane Missiles", "Scorch", "Arcane Explosion", "Blizzard", "Fire Blast",
             "Pyroblast", "Cone of Cold", "Arcane Blast"],
    "Warlock": ["Shadow Bolt", "Corruption", "Curse of Agony", "Immolate", "Siphon Life", "Life Tap", "Drain Life",
                "Searing Pain", "Bane of Agony", "Shadowburn", "Conflagrate", "Soul Fire", "Incinerate"],
    "Priest": ["Flash Heal", "Greater Heal", "Renew", "Power Word: Shield", "Mind Blast", "Shadow Word: Pain",
               "Mind Flay", "Prayer of Healing", "Heal", "Devouring Plague", "Prayer of Mending", "Smite"],
    "Druid": ["Rejuvenation", "Regrowth", "Healing Touch", "Moonfire", "Wrath", "Starfire", "Maul", "Swipe", "Shred",
              "Claw", "Rake", "Ferocious Bite", "Insect Swarm", "Growl", "Wild Growth", "Swiftmend"],
    "Shaman": ["Lightning Bolt", "Chain Lightning", "Healing Wave", "Lesser Healing Wave", "Chain Heal", "Stormstrike",
               "Earth Shock", "Frost Shock", "Flame Shock", "Windfury Totem", "Riptide"],
    "Hunter": ["Auto Shot", "Aimed Shot", "Multi-Shot", "Arcane Shot", "Serpent Sting", "Hunter's Mark",
               "Raptor Strike", "Steady Shot", "Mongoose Bite", "Kill Command", "Bestial Wrath"],
    "Paladin": ["Holy Light", "Flash of Light", "Seal of Command", "Seal of Righteousness", "Judgement",
                "Crusader Strike", "Holy Shock", "Consecration", "Holy Strike", "Holy Shield", "Hammer of Wrath"],
}
CLS = {s: c for c, ss in SIG.items() for s in ss}
TANK_SPELLS = {"Sunder Armor", "Shield Slam", "Revenge", "Taunt", "Growl", "Shield Block", "Righteous Fury",
               "Holy Shield", "Seal of Fury", "Maul", "Swipe", "Mocking Blow", "Challenging Shout", "Shield Wall", "Last Stand"}
DEFENSIVES = {"Shield Wall", "Last Stand", "Shield Block", "Holy Shield", "Divine Shield", "Lay on Hands",
              "Evasion", "Vanish", "Ice Block", "Barkskin", "Frenzied Regeneration"}
INTERRUPTS = {"Kick", "Pummel", "Shield Bash", "Counterspell", "Earth Shock", "Wind Shear", "Silence"}
DISPELS = {"Cleanse", "Purify", "Dispel Magic", "Remove Curse", "Abolish Poison", "Cure Poison", "Purge",
           "Abolish Disease", "Cure Disease", "Remove Lesser Curse", "Poison Cleansing Totem"}
CONSUMABLE_WORDS = ("Potion", "Healthstone", "Restore Energy", "Restore Mana", "Dark Rune", "Demonic Rune",
                    "Thistle Tea", "Flask", "Elixir")


def flags(x: str) -> int:
    try:
        return int(x, 16)
    except ValueError:
        return 0


def in_raid(fl: int) -> bool:
    return bool(fl & 0x7)            # mine, party or raid affiliation


def hit_detail(ev: str, f: list[str]):
    """(amount, crit) of a damage event with Advanced Combat Logging: the crit flag sits 7 fields after the amount."""
    start = 9 if ev.startswith("SWING") else 12
    for k in range(start + 10, min(start + 26, len(f) - 1)):
        if cl._float(f[k - 2]) and cl._num(f[k - 1]) and cl._num(f[k]):
            return int(f[k]), k + 7 < len(f) and f[k + 7] == "1"
    amt = cl.damage_amount(ev, f)
    return (amt or 0), False


def heal_crit(f: list[str]) -> bool:
    for k in range(22, min(38, len(f) - 2)):
        if cl._float(f[k - 2]) and cl._num(f[k - 1]) and cl._num(f[k]) and cl._num(f[k + 2]):
            return k + 4 < len(f) and f[k + 4] == "1"
    return False


def heal_amount(f: list[str]):
    """Effective heal and overheal from a SPELL_HEAL line with Advanced Combat Logging."""
    for k in range(22, min(38, len(f) - 2)):
        if cl._float(f[k - 2]) and cl._num(f[k - 1]) and cl._num(f[k]) and cl._num(f[k + 2]):
            amt, over = int(f[k]), int(f[k + 2])
            return amt - over, over
    return None


# ---------------------------------------------------------------- reading the log

def read_log(path: Path):
    year = dt.date.fromtimestamp(path.stat().st_mtime).year
    encs, cur, owner = [], None, {}
    recent = defaultdict(deque)
    # UNIT_DIED fires for Feign Death too: a death the raider acts after within FEIGN_S, with no resurrect, is undone.
    # sor: when Spirit of Redemption began on a priest (they cast after death but are dead)
    pend, sor, hunters = {}, {}, set()
    timeline = defaultdict(list)          # (raider guid, buff column) -> [(t, "on"|"off"|"refresh")]
    track = ck.Track()                    # aura events and cast times the spec checklists read
    with open(path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            if cur is not None and "COMBATANT_INFO," in line:
                g = line.split("COMBATANT_INFO,", 1)[1].split(",", 1)[0]
                tail = line.rstrip().rsplit("[", 1)[1]
                cur["info"][g] = {int(x) for x in re.findall(r"(?:Player-[^,]+|Creature-[^,]+|0{16}),(\d+)", tail)}
                cur["gear"][g] = trinkets.gear(line)
                continue
            p = cl.parse_line(line, year)
            if not p:
                continue
            t, f = p
            ev = f[0]
            if ev == "ENCOUNTER_START" and len(f) > 4:
                cur = {"start": t, "boss": f[2], "eid": int(f[1]) if f[1].isdigit() else None, "group": int(f[4] or 0),
                       "P": defaultdict(lambda: {"dmg": 0, "heal": 0, "heal_other": 0, "over": 0, "taken": 0, "death": None, "down": [],
                                                 "casts": Counter(), "ct": [], "ff": 0,
                                                 # per ability: [amount, hits, crits, misses]; overheal per heal
                                                 "dab": defaultdict(lambda: [0, 0, 0, 0]),
                                                 "hab": defaultdict(lambda: [0, 0, 0, 0]),
                                                 "taken_by": Counter(), "taken_n": Counter(), "recap": [],
                                                 "tl": Counter(), "tlh": Counter(),   # 5 s buckets
                                                 # (seconds in, mana, max mana) on each cast, and mana spent
                                                 "mana": [], "spent": 0, "swings": []}),
                       "deaths": [], "names": {}, "info": {}, "gear": {},
                       # cures: removals per (raider, type); hits/full: tracked debuff applications, and those that
                       # ran their whole length; on: live tracked debuffs; totem: type -> (time, raider)
                       "tgt": Counter(), "tgt_name": {},
                       "cure": Counter(), "cure_how": defaultdict(Counter), "hits": Counter(), "full": Counter(),
                       "on": {}, "cured": set(), "totem": {}, "unknown": Counter(), "sid": {},
                       # mana returned by a paladin's Judgement of Wisdom on the boss: the sim's boss gets it too
                       "jow": 0,
                       # utility events per (raider, kind), and which spells they were
                       "util": Counter(), "util_how": defaultdict(Counter)}
                recent.clear()
                continue
            if ev == "ENCOUNTER_END" and cur is not None:
                cur.update(end=t, kill=len(f) > 5 and f[5] == "1")
                if not 0 < cur["group"] < 10:   # a 5-man dungeon run the same night is not graded
                    encs.append(cur)
                cur = None
                continue
            if len(f) < 9:
                continue
            src, dst = f[1], f[5]
            sfl, dfl = flags(f[3]), flags(f[7])
            if ev == "SPELL_SUMMON" and src.startswith("Player-"):
                owner[dst] = src
            if ev.startswith("SPELL_AURA_") and len(f) > 10 and f[10] in RAID_BUFFS and dst.startswith("Player-") \
                    and in_raid(dfl) and ev in ("SPELL_AURA_APPLIED", "SPELL_AURA_REMOVED", "SPELL_AURA_REFRESH"):
                timeline[(dst, RAID_BUFFS[f[10]])].append(
                    (t, {"SPELL_AURA_APPLIED": "on", "SPELL_AURA_REMOVED": "off"}.get(ev, "refresh")))
            if ev in ck.AURA_EVS and len(f) > 12 and f[10] in ck.WATCH_AURAS:
                track.aura(ev, t, f, src, dst, sfl, dfl, in_raid)
            elif ev == "SPELL_CAST_SUCCESS" and len(f) > 10 and f[10] in ck.WATCH_CASTS and src.startswith("Player-") \
                    and in_raid(sfl):
                track.cast(t, src, f[10])
            if cur is None:
                continue
            if ev == "SPELL_CAST_SUCCESS" and src.startswith("Player-") and in_raid(sfl) and len(f) > 10:
                try:
                    RANK_USE[src][int(f[9])] += 1     # spell id per cast in boss pulls: rank checks
                except ValueError:
                    pass
            P, names = cur["P"], cur["names"]
            if ev == "SPELL_CAST_SUCCESS" and len(f) > 10 and f[10] in HUNTER_SPELLS:
                hunters.add(src)
            if ev == "SPELL_AURA_APPLIED" and len(f) > 10 and f[10] == "Spirit of Redemption":
                sor[dst] = t
            if src in pend and ev in FEIGN_EVS and src in hunters:
                t0, ent = pend.pop(src)
                if t - t0 <= FEIGN_S and t - sor.get(src, -1e9) > 20:
                    d0 = P[src]
                    if ent in cur["deaths"]:
                        cur["deaths"].remove(ent)
                    if d0["down"] and d0["down"][-1][1] is None:
                        d0["down"].pop()
                    if not d0["down"]:
                        d0["death"], d0["recap"] = None, []
                    else:
                        d0["death"] = d0["down"][0][0]
            if ev == "SPELL_ENERGIZE" and len(f) > 10 and f[10] == "Judgement of Wisdom":
                cur["jow"] += 1
            if ev == "UNIT_DIED" and dst.startswith("Player-") and in_raid(dfl):
                names[dst] = f[6]
                c = Counter()
                for _, ab, a in recent[dst]:
                    c[ab] += a
                ent = (t - cur["start"], dst, c.most_common(1)[0][0] if c else "unknown")
                cur["deaths"].append(ent)
                pend[dst] = (t, ent)
                # time spent dead, [died, raised or None]: a battle res brings the raider back into the pull
                P[dst]["down"].append([t - cur["start"], None])
                if P[dst]["death"] is None:
                    P[dst]["death"] = t - cur["start"]
                    P[dst]["recap"] = [[round(x - t, 1), ab, a] for x, ab, a in recent[dst]][-12:]
                continue
            dmg_ev = ev in cl.DAMAGE
            # damage taken by raid members, for the killer of each death
            if dmg_ev and dst.startswith("Player-") and in_raid(dfl):
                amt = cl.damage_amount(ev, f) or 0
                ab = ("Melee" if ev.startswith("SWING") else f[10]) + (
                    "" if src.startswith("Player-") else f" ({f[2]})" if f[2] not in ("nil", "") else "")
                if src.startswith("Player-") and in_raid(sfl):
                    ab = f[10] if not ev.startswith("SWING") else "Melee"
                q = recent[dst]
                q.append((t, ab, amt))
                while q and t - q[0][0] > KILL_WINDOW:
                    q.popleft()
                if not (in_raid(sfl) or src in owner):
                    if ev == "SWING_DAMAGE":
                        P[dst]["swings"].append((t, f[-1] == "1"))      # boss melee: (time, crushing)
                    P[dst]["taken"] += amt
                    P[dst]["taken_by"][ab] += amt
                    P[dst]["taken_n"][ab] += 1
                    if len(f) > 9 and f[9].isdigit():
                        cur["sid"].setdefault(ab, int(f[9]))
                    names[dst] = f[6]
            # dispels and debuffs, for the cleansing credit
            if ev == "SPELL_DISPEL" and len(f) > 15 and f[15] == "DEBUFF" and in_raid(sfl) and in_raid(dfl) \
                    and src.startswith("Player-") and dst.startswith("Player-"):
                sid = int(f[12]) if f[12].isdigit() else 0
                typ = DEBUFF_TYPE.get(sid, "?")
                if typ == "?":
                    cur["unknown"][f"{f[13]} ({sid})"] += 1
                cur["cure"][(src, typ)] += 1
                cur["cure_how"][src][f[10] + (" on self" if src == dst else " on others")] += 1
                cur["cured"].add((dst, sid))
                names[src] = f[2]
            elif ev == "SPELL_CAST_SUCCESS" and len(f) > 10 and f[10] in TOTEMS and in_raid(sfl):
                cur["totem"][TOTEMS[f[10]]] = (t, src)
            elif ev in ("SPELL_AURA_APPLIED", "SPELL_AURA_REMOVED") and len(f) > 12 and dst.startswith("Player-") \
                    and in_raid(dfl) and f[9].isdigit() and int(f[9]) in DEBUFF_TYPE:
                sid, typ = int(f[9]), DEBUFF_TYPE[int(f[9])]
                if ev == "SPELL_AURA_APPLIED":
                    cur["hits"][typ] += 1
                    cur["on"][(dst, sid)] = t
                elif (dst, sid) in cur["on"]:
                    t0 = cur["on"].pop((dst, sid))
                    if (dst, sid) in cur["cured"]:
                        cur["cured"].discard((dst, sid))
                    elif t - t0 >= 14.0:
                        cur["full"][typ] += 1
                    elif typ in cur["totem"] and t - cur["totem"][typ][0] < TOTEM_LIFE:
                        tg = cur["totem"][typ][1]
                        cur["cure"][(tg, typ)] += 1
                        cur["cure_how"][tg][f"{next(k for k, v in TOTEMS.items() if v == typ)} pulse"] += 1
            # utility: interrupts, purges, mid-pull resurrections, boosts and protection on others
            if src.startswith("Player-") and in_raid(sfl) and len(f) > 10:
                kind = None
                if ev == "SPELL_INTERRUPT" and not in_raid(dfl):
                    kind = "Interrupts"
                elif ev in ("SPELL_DISPEL", "SPELL_STOLEN") and not in_raid(dfl):
                    kind = "Purges"
                elif ev == "SPELL_RESURRECT" and dst.startswith("Player-") and in_raid(dfl):
                    kind = "Battle resurrections"
                    pend.pop(dst, None)
                    dn = P[dst]["down"]
                    if dn and dn[-1][1] is None:
                        dn[-1][1] = t - cur["start"]
                elif ev == "SPELL_CAST_SUCCESS" and f[10] in UTIL_CASTS and (
                        UTIL_CASTS[f[10]] == "Raid cooldowns" or (dst.startswith("Player-") and dst != src
                                                                  and in_raid(dfl))):
                    kind = UTIL_CASTS[f[10]]
                if kind:
                    cur["util"][(src, kind)] += 1
                    cur["util_how"][(src, kind)][f[10]] += 1
                    names[src] = f[2]
            # who is acting: a raid player, or a pet credited to its owner
            who = src if src.startswith("Player-") and in_raid(sfl) else None
            if who is None and not src.startswith("Player-"):
                start = 9 if ev.startswith("SWING") else 12
                o = owner.get(src) or (f[start + 1] if start + 1 < len(f) and f[start] == src
                                       and f[start + 1].startswith("Player-") else None)
                if o and (in_raid(sfl) or o in names):
                    who = o
            if who is None:
                continue
            if who == src:
                names[src] = f[2]
            d = P[who]
            label = None
            if ev.startswith(("SWING", "SPELL", "RANGE", "DAMAGE_SHIELD")):
                label = "Melee" if ev.startswith("SWING") else f[10].strip('"') if len(f) > 10 else "?"
                if who != src:
                    label = f"{f[2].strip(chr(34))}: {label}"   # pet or totem, credited to its owner
            if dmg_ev:
                amt, crit = hit_detail(ev, f)
                if cl.friendly(f[7]):
                    if dst != who:
                        d["ff"] += amt          # e.g. Power Overwhelming hitting the raid
                elif not dst.startswith("Player-"):
                    d["dmg"] += amt
                    cur["tgt"][dst] += amt
                    cur["tgt_name"][dst] = f[6].strip('"')
                    d["tl"][int((t - cur["start"]) // 5)] += amt
                    a = d["dab"][label]
                    a[0] += amt
                    a[1] += 1
                    a[2] += crit
            elif ev in ("SPELL_MISSED", "SWING_MISSED", "RANGE_MISSED") and not dst.startswith("Player-") \
                    and not cl.friendly(f[7]):
                d["dab"][label][3] += 1
            elif ev in ("SPELL_HEAL", "SPELL_PERIODIC_HEAL") and who == src and in_raid(dfl):
                h = heal_amount(f)
                if h:
                    d["heal"] += h[0]
                    if dst != who:
                        d["heal_other"] += h[0]
                    d["over"] += h[1]
                    d["tlh"][int((t - cur["start"]) // 5)] += h[0]
                    a = d["hab"][label]
                    a[0] += h[0]
                    a[1] += 1
                    a[2] += heal_crit(f)
                    a[3] += h[1]
            if who == src and ev in ("SPELL_CAST_SUCCESS", "SPELL_CAST_START") and len(f) > 10:
                if ev == "SPELL_CAST_SUCCESS":
                    d["casts"][f[10]] += 1
                    # advanced logging: the caster's power type, power, max power and the cast's cost sit 9 to 6
                    # fields from the end (then x, y, map, facing, level); type 0 is mana
                    if len(f) > 25 and f[12] == src and f[-9] == "0" and f[-8].isdigit() and f[-7].isdigit():
                        d["mana"].append((t - cur["start"], int(f[-8]), int(f[-7])))
                        d["spent"] += int(f[-6]) if f[-6].isdigit() else 0
                d["ct"].append(t)
    return encs, timeline, track


def had_buff(events: list, t: float) -> bool:
    """Was the buff up at time t? From the last event before t, else what the first event after implies."""
    before = [s for x, s in events if x <= t]
    if before:
        return before[-1] != "off"
    after = [s for x, s in events if x > t]
    return bool(after) and after[0] in ("off", "refresh")


def uses_ap(o: dict) -> bool:
    """Does Blessing of Might matter to this raider (a melee attack power user, not a healer)?"""
    return o["role"] != "Healer" and (o["cls"] in ("Rogue", "Warrior", "Hunter") or
                                      (o["cls"], o["spec"]) in (("Paladin", "Retribution"), ("Paladin", "Protection"),
                                                                ("Shaman", "Enhancement"), ("Druid", "Feral"),
                                                                ("Druid", "Guardian")))


def buff_table(people: list[dict], encs, timeline) -> dict:
    """Per raider: on how many real pulls each consumable or buff was up at the pull."""
    real = [e for e in encs if e["end"] - e["start"] >= REAL_PULL]
    rows = []
    for o in people:
        g, cells, names = o["guid"], {}, defaultdict(Counter)
        # only the pulls they were in (the game writes COMBATANT_INFO for each raid member at each pull): someone who
        # swapped out after the first boss is not short of food on the bosses they weren't there for
        mine = [e for e in real if g in e["info"]] or real
        for col in BUFF_COLS:
            ap_user = uses_ap(o)
            if (col in ("Intellect", "Spirit", "Wisdom") and o["cls"] not in MANA_CLASSES) or (col == "Might" and not ap_user):
                cells[col] = None
                continue
            have = 0
            for e in mine:
                if col in ("Flask", "Elixir", "Food", "Extras"):
                    got = [CONSUMABLES[i][1] for i in e["info"].get(g, ()) if i in CONSUMABLES and CONSUMABLES[i][0] == col]
                    names[col].update(got)
                    have += bool(got)
                else:
                    have += had_buff(timeline.get((g, col), []), e["start"])
            cells[col] = [have, len(mine)]
        rows.append({"name": o["name"], "cls": o["cls"], "cells": cells,
                     "used": {c: [n for n, _ in v.most_common()] for c, v in names.items()}})
        o["buffs"] = rows[-1]
    cols = [c for c in BUFF_COLS if any(r["cells"].get(c) and r["cells"][c][0] for r in rows)]
    return {"cols": cols, "rows": rows}


# ---------------------------------------------------------------- per player

def classify(casts: Counter, heal: float, dmg: float, taken_rank: int) -> tuple[str, str, str]:
    cc = Counter()
    for s, v in casts.items():
        if s in CLS:
            cc[CLS[s]] += v
    cls = cc.most_common(1)[0][0] if cc else "Unknown"
    tankish = sum(v for s, v in casts.items() if s in TANK_SPELLS)
    # 20, not more: a three-pull night (Onyxia) has few casts, and the top-2 damage taken already keeps out a damage
    # dealer who sunders
    if tankish >= 20 and taken_rank <= 2:
        role = "Tank"
    elif heal > dmg:
        role = "Healer"
    else:
        role = "Damage"
    g = casts.get
    spec = {
        "Rogue": "Subtlety Death Mark" if g("Death Mark") else "Assassination" if g("Mutilate") else "Combat",
        "Mage": max([("Arcane", g("Arcane Missiles", 0) + g("Arcane Blast", 0)), ("Fire", g("Fireball", 0) + g("Scorch", 0)),
                     ("Frost", g("Frostbolt", 0))], key=lambda x: x[1])[0],
        "Paladin": "Protection" if role == "Tank" else "Holy" if role == "Healer" else "Retribution",
        "Warrior": "Protection" if role == "Tank" else "Fury" if g("Bloodthirst") else "Arms",
        "Shaman": "Restoration" if role == "Healer" else "Enhancement" if g("Stormstrike") else "Elemental",
        "Druid": "Restoration" if role == "Healer" else "Guardian" if role == "Tank" else
                 "Balance" if g("Starfire", 0) + g("Moonfire", 0) > g("Shred", 0) + g("Claw", 0) else "Feral",
        "Priest": ("Discipline" if g("Power Word: Shield", 0) > g("Renew", 0) else "Holy") if role == "Healer" else "Shadow",
        "Hunter": "Marksmanship" if g("Aimed Shot") else "Beast Mastery" if g("Bestial Wrath") else "Survival",
        "Warlock": "Destruction" if g("Conflagrate") or g("Incinerate") else "Affliction" if g("Corruption") else "Demonology",
    }.get(cls, "")
    return cls, spec, role


def rogue_extras(path: Path, name: str, encs) -> dict:
    """Bleed uptimes and Death Mark cadence for a rogue, merged over each boss pull."""
    import fight_history as fh
    try:
        _, fights, _ = cl.read_fights(path, name, tail_bytes=1 << 40)
    except Exception:
        return {}
    ups, gaps = defaultdict(list), []
    for e in encs:
        m = fh.merge(fights, e["start"], e["end"], e["boss"])
        if not m or m.total == 0:
            continue
        s = cl.summarize(m)
        for k in ("Garrote", "Rupture", "Slice and Dice"):
            ups[k].append(s["uptimes"].get(k, 0))
        dm = sorted(m.cast_times.get("Death Mark", []))
        gaps += [b - a for a, b in zip(dm, dm[1:]) if b - a < 60]
    return {"up": {k: st.mean(v) for k, v in ups.items() if v}, "dm_gap": st.median(gaps) if gaps else None}


def boss_guids(e) -> list[str]:
    """The boss's unit ids in a pull: those named as the encounter, else the enemy that took the most raid damage."""
    want = e["boss"].lower()
    g = [x for x, n in e["tgt_name"].items() if n.lower() == want]
    return g or [x for x, _ in e["tgt"].most_common(1)]


def analyse(path: Path, encs) -> list[dict]:
    real = [e for e in encs if e["end"] - e["start"] >= REAL_PULL]
    names = {}
    for e in encs:
        names.update(e["names"])
    tot = defaultdict(lambda: {"dmg": 0, "heal": 0, "over": 0, "taken": 0, "casts": Counter(), "ff": 0})
    for e in encs:
        for g, d in e["P"].items():
            T = tot[g]
            for k in ("dmg", "heal", "over", "taken", "ff"):
                T[k] += d[k]
            T["casts"].update(d["casts"])
    tot = {g: v for g, v in tot.items() if g in names and (v["dmg"] or v["heal"] or v["casts"])}
    taken_rank = {g: i + 1 for i, g in enumerate(sorted(tot, key=lambda g: -tot[g]["taken"]))}
    out = {}
    for g, T in tot.items():
        cls, spec, role = classify(T["casts"], T["heal"], T["dmg"], taken_rank[g])
        out[g] = {"guid": g, "full": names[g], "name": " ".join(names[g].split("-")[:2]), "cls": cls, "spec": spec,
                  "role": role, "tot": T, "rel": [], "idle": [], "alive": [], "early": [], "first": 0,
                  "kill_deaths": 0, "deaths": 0, "taken_s": [], "over": [], "pulls": []}
    for e in real:
        L = e["end"] - e["start"]
        rate = {}
        for g, d in e["P"].items():
            if g not in out:
                continue
            spans = living(d, L)
            alive = sum(b - a for a, b in spans)
            rate[g] = (d["heal"] if out[g]["role"] == "Healer" else d["dmg"]) / max(1.0, alive)
            idle = 0.0
            for a, b in spans:
                prev = e["start"] + a
                for x in sorted(x for x in d["ct"] if e["start"] + a <= x <= e["start"] + b) + [e["start"] + b]:
                    idle += max(0.0, x - prev - IDLE_ALLOW)
                    prev = x
            o = out[g]
            o["idle"].append(idle / max(1.0, alive))
            o["alive"].append(alive / L)
            o["taken_s"].append(d["taken"] / max(1.0, alive))
            if d["heal"] + d["over"]:
                o["over"].append(d["over"] / (d["heal"] + d["over"]))
        for role in ("Damage", "Healer"):
            group = [g for g in rate if out[g]["role"] == role]
            if group:
                med = st.median(rate[g] for g in group) or 1
                for g in group:
                    out[g]["rel"].append(rate[g] / med)
        meds = {}
        for role in ("Damage", "Healer"):
            grp = [g for g in rate if out[g]["role"] == role]
            if grp:
                meds[role] = st.median(rate[g] for g in grp) or 1
        for g in rate:
            o, d = out[g], e["P"][g]
            role = o["role"]
            grp = sorted((x for x in rate if out[x]["role"] == role), key=lambda x: -rate[x])
            first_death = next(((t, k) for t, x, k in sorted(e["deaths"]) if x == g), None)
            alive = sum(b - a for a, b in living(d, L))

            def table(ab, heal=False):
                tot = sum(v[0] for v in ab.values()) or 1
                rows = []
                for nm_, (amt, hits, crits, x) in sorted(ab.items(), key=lambda kv: -kv[1][0]):
                    if amt <= 0 and not x:
                        continue
                    rows.append([nm_, amt, round(100 * amt / tot, 1), d["casts"].get(nm_, 0), hits,
                                 round(100 * crits / hits) if hits else 0, round(amt / hits) if hits else 0,
                                 (round(100 * x / (amt + x)) if heal and amt + x else x)])
                return rows

            nb = int(L // 5) + 1
            o["pulls"].append({
                "i": real.index(e), "tl": [d["tl"].get(b, 0) for b in range(nb)],
                "tlh": [d["tlh"].get(b, 0) for b in range(nb)],
                "boss": e["boss"], "kill": e["kill"], "len": round(L), "alive": round(alive),
                "rate": round(rate[g]), "unit": "HPS" if role == "Healer" else "DPS",
                "rel": round(rate[g] / meds[role], 2) if role in meds else None,
                "rank": [grp.index(g) + 1, len(grp)], "idle": round(100 * o["idle"][-1]),
                "dmg": d["dmg"], "heal": d["heal"], "taken": d["taken"],
                "death": None if not first_death else {
                    "t": round(first_death[0]), "killer": first_death[1],
                    "early": bool(e["kill"] or L - first_death[0] > EARLY), "recap": d["recap"]},
                "cures": sum(c for (x, _), c in e["cure"].items() if x == g),
                "dab": table(d["dab"]), "hab": table(d["hab"], heal=True),
                "taken_by": [[a, v, d["taken_n"][a], int(e["sid"].get(a) in AVOIDABLE)]
                             for a, v in d["taken_by"].most_common(10)],
                "av": {"dmg": sum(v for a, v in d["taken_by"].items() if e["sid"].get(a) in AVOIDABLE),
                       "hits": sum(v for a, v in d["taken_n"].items() if e["sid"].get(a) in AVOIDABLE),
                       "by": [[a, d["taken_n"][a], v] for a, v in d["taken_by"].most_common()
                              if e["sid"].get(a) in AVOIDABLE]},
                **({"mana": {"start": round(100 * d["mana"][0][1] / d["mana"][0][2]),
                             "end": round(100 * d["mana"][-1][1] / d["mana"][-1][2]),
                             "low": round(min(100 * m / mx for _, m, mx in d["mana"])),
                             "spent": d["spent"], "pool": d["mana"][0][2],
                             "per_mana": round(d["heal"] / d["spent"], 2) if d["spent"] else None,
                             "curve": [[round(x), round(100 * m / mx)] for x, m, mx in d["mana"]][::max(1, len(d["mana"]) // 60)]}}
                   if role == "Healer" and d["mana"] else {}),
                "overheal": round(100 * d["over"] / (d["heal"] + d["over"])) if d["heal"] + d["over"] else None,
            })
        ds = sorted(e["deaths"])
        if ds:
            first = ds[0][1]
            if first in out:
                out[first]["first"] += 1
        seen = set()
        for t, g, killer in ds:
            if g not in out:
                continue
            if g not in seen:
                out[g]["deaths"] += 1
                seen.add(g)
            if e["kill"] or L - t > EARLY:
                out[g]["early"].append({"boss": e["boss"], "kill": e["kill"], "t": round(t), "len": round(L),
                                        "killer": killer})
                out[g]["kill_deaths"] += e["kill"]
    avoid_scores(out)
    hits, full, unknown = Counter(), Counter(), Counter()
    for e in real:
        hits.update(e["hits"])
        full.update(e["full"])
        unknown.update(e["unknown"])
        for (g, typ), c in e["cure"].items():
            if g in out:
                out[g].setdefault("cures", Counter())[typ] += c
                out[g].setdefault("cure_how", Counter()).update(e["cure_how"][g])
        for (g, kind), c in e["util"].items():
            if g in out:
                out[g].setdefault("util", Counter())[kind] += c
                out[g].setdefault("util_how", defaultdict(Counter))[kind].update(e["util_how"][(g, kind)])
        for g, d in e["P"].items():
            if g in out and out[g]["role"] != "Healer":
                out[g]["offheal"] = out[g].get("offheal", 0) + d["heal_other"]
    for u, c in unknown.most_common():
        print(f"warning: dispelled debuff with no known type, add it to DEBUFF_TYPE: {u} x{c}", file=sys.stderr)
    for o in out.values():
        n = max(1, len(real))
        rel = st.mean(o["rel"]) if o["rel"] else 0
        cures = sum(o.get("cures", Counter()).values())
        o["cure_bonus"] = 0.0 if o["role"] == "Tank" else CURE_CREDIT * cures / n
        o["missed"] = [(typ, hits[typ], full[typ]) for typ in hits
                       if o["role"] == "Healer" and o["cls"] in CURES[typ] and hits[typ] >= n
                       and not o.get("cures", Counter())[typ]]
        ep = len(o["early"]) / n
        if o["role"] == "Tank":
            o["score"] = 1.0 - 0.8 * ep - 0.05 * o["kill_deaths"]
        elif o["role"] == "Healer":
            o["score"] = rel - 0.4 * ep + o["cure_bonus"] - MISSED_CURE * len(o["missed"])
        else:
            o["score"] = rel - 0.6 * ep - 0.05 * o["kill_deaths"] + o["cure_bonus"]
        o["out"] = rel
        o["tier"] = next(t for t, cut in TIERS if o["score"] >= cut)
        nk = len(o["early"])
        if o["role"] == "Tank":
            rows = [["Tanks start from 1.00 (the log has no threat, so output is not graded)", 1.0],
                    [f"Early deaths: {nk} in {n} pulls × 0.8", -0.8 * ep]]
        else:
            per = 0.4 if o["role"] == "Healer" else 0.6
            what = "effective healing per second" if o["role"] == "Healer" else "damage per second while alive"
            rows = [[f"Output: {what} against the {'healer' if o['role'] == 'Healer' else 'damage dealer'} median, "
                     f"average of {len(o['rel'])} pulls", rel],
                    [f"Early deaths: {nk} in {n} pulls × {per}", -per * ep]]
        if o["role"] != "Healer" and o["kill_deaths"]:
            rows.append([f"Deaths on kills: {o['kill_deaths']} x 0.05", -0.05 * o["kill_deaths"]])
        if o["cure_bonus"]:
            rows.append([f"Cleansing: {cures} harmful effects removed in {n} pulls × {CURE_CREDIT}", o["cure_bonus"]])
        for typ, h, fl in o["missed"]:
            rows.append([f"Never removed a {typ.lower()}, which {o['cls'].lower()}s can", -MISSED_CURE])
        o["breakdown"] = [[a, round(v, 3)] for a, v in rows]
        if o["cls"] == "Rogue":
            o["rogue"] = rogue_extras(path, o["name"], real)
    return sorted(out.values(), key=lambda o: (-o["score"]))


# ---------------------------------------------------------------- text

def k(n: float) -> str:
    return f"{n / 1000:,.0f}k"


def _per_min(o: dict) -> tuple[Counter, Counter, float]:
    """(casts, damage) per ability over the pulls where the raider lived 30 s+, and the seconds alive in them."""
    casts, dmg, alive = Counter(), Counter(), 0.0
    for u in o["pulls"]:
        if u["alive"] < SIM_MIN_ALIVE:
            continue
        alive += u["alive"]
        for row in u.get("dab") or []:
            dmg[row[0]] += row[1]
            if len(row) > 3 and isinstance(row[3], (int, float)):
                casts[row[0]] += row[3]
    return casts, dmg, alive


def strengths(o: dict, everyone: list[dict]) -> list[str]:
    """Things this raider did well, strongest first, each true against the log: an ability used as often as the best
    of their class tonight, a best pull well above their night, coming prepared, never dying early, staying busy."""
    out = []   # (strength, text)
    sims = [u for u in o["pulls"] if u.get("sim")]
    sp = o.get("sim_pct", o.get("parse_pct"))
    if sims and sp is not None:
        best = max(sims, key=lambda u: u["sim"]["pct"])
        b = min(100, round(best["sim"]["pct"]))
        if b >= sp + 8:
            out.append((b - sp, f"Best pull {b}% of their own sim ceiling, on {best['boss']}: that pace is there"))
    peers = [x for x in everyone if x is not o and x["cls"] == o["cls"] and x["spec"] == o["spec"]
             and x["role"] == o["role"]]
    mc, md, ma = _per_min(o)
    mine_dps = sum(md.values()) / ma if ma else 0
    if o["role"] != "Healer" and ma:
        rates = []
        for x in everyone:
            if x["role"] == o["role"]:
                _, d, a = _per_min(x)
                if a:
                    rates.append((sum(d.values()) / a, x is o))
        rates.sort(key=lambda t: -t[0])
        rank = next(i for i, (_, me) in enumerate(rates) if me) + 1 if any(me for _, me in rates) else 0
        if rank and len(rates) >= 4 and rank <= max(1, len(rates) // 4):
            out.append((26 - rank, f"#{rank} of {len(rates)} {'damage dealers' if o['role'] == 'Damage' else 'tanks'} "
                                   f"on damage while alive"))
        pd = []
        for x in peers:
            _, d, a = _per_min(x)
            if a:
                pd.append(sum(d.values()) / a)
        if pd and mine_dps > max(pd):
            out.append((22, f"More damage while alive than every other {o['spec']} {o['cls']} tonight"))
    if o["role"] == "Healer":
        heal = {x["name"]: x["tot"].get("heal", 0) for x in everyone}
        tot_h = sum(heal.values()) or 1
        hs = [x for x in everyone if x["role"] == "Healer"]
        mine = heal[o["name"]] / tot_h
        if hs and mine >= 1.15 / len(hs):
            out.append((18, f"{mine * 100:.0f}% of the raid's healing, more than an even share among {len(hs)} healers"))
    alive_share = sum(u["alive"] for u in o["pulls"]) / max(1, sum(u["len"] for u in o["pulls"]))
    if alive_share >= 0.75:
        out.append((6, f"Alive for {alive_share * 100:.0f}% of the pull time"))
    if peers and o["role"] != "Healer":
        own_tot = sum(md.values()) or 1
        for ab, k in mc.most_common(10):
            if k < 5 or ab in ("Melee", "Auto Shot", "Shoot") or md.get(ab, 0) / own_tot < 0.08:
                continue
            mine = 60 * k / max(1.0, ma)
            theirs = []
            for x in peers:
                c, _, a = _per_min(x)
                if a:
                    theirs.append((60 * c.get(ab, 0) / a, x["name"].split()[0]))
            if not theirs:
                continue
            top, who = max(theirs)
            if top and mine >= 0.85 * top:
                out.append((8 + 10 * min(1.2, mine / top), f"{ab} {mine:.1f} times a minute, "
                            + ("more often than" if mine > top else "about as often as") + f" {who} ({top:.1f})"))
    if not o["early"]:
        out.append((20, "Never died early: alive through everything the bosses did"))
    elif len(o["early"]) <= 1 and len(o["pulls"]) >= 4:
        out.append((9, "Died early only once"))
    # coming prepared is already a card bullet from the buffs grid
    out = [(s, t) for s, t in out if t]
    idle = [st.mean(x["idle"]) for x in everyone if x["role"] == o["role"] and x["idle"]]
    if o["idle"] and len(idle) >= 4 and st.mean(o["idle"]) <= sorted(idle)[len(idle) // 4]:
        out.append((12, f"Busy: nothing cast only {st.mean(o['idle']) * 100:.0f}% of the time, among the least in the raid"))
    if o.get("help_bonus", 0) >= 1:
        out.append((11, "Helped the raid beyond their own job (see Helping the raid in the full parse)"))
    out.sort(key=lambda x: -x[0])
    return [t for _, t in out]


def issues_of(o: dict) -> dict:
    """This night's problems, keyed so a later night can tell a repeat: key -> what it cost."""
    out = {}
    for e in o["early"]:
        out[f"death:{e['killer']}"] = out.get(f"death:{e['killer']}", 0) + 1
    if o.get("prep") is not None and o["prep"] < 90:
        out["prep"] = o["prep"]
    for x in o.get("checks") or []:
        if x.get("ok") is False:
            out[f"check:{x['check']}"] = x.get("got")
    for key in (o.get("fix_keys") or []) + (o.get("rot_keys") or []):
        out[key] = 1
    return out


def repeat_tag(prior: dict, key: str) -> str:
    """A tag for a problem earlier nights (date -> issues) also had: " [N nights in a row]" or " [also on MM-DD]"."""
    ds = [d for d in sorted(prior, reverse=True) if key in prior[d]]
    if not ds:
        return ""
    run = 0
    for d in sorted(prior, reverse=True):
        if key in prior[d]:
            run += 1
        else:
            break
    nights = len(ds) + 1
    return (f" [{nights} nights in a row]" if run == len(prior) and run == len(ds) else
            f" [also on {', '.join(d[5:] for d in sorted(ds))}]")


HINT_RATE = "cast it more often: it is used less than they use it"
HINT_HIT = "about as many casts, less damage each: check its rank, and what feeds it (combo points, debuffs, crits)"


def rotation_review(o: dict, everyone: list[dict]) -> dict:
    """Everything about the rotation in one place, for the full parse: each failed rotation check, each ability set
    against the raider of the same spec and role who did the most damage while alive tonight (casts a minute and DPS
    from it, the gap in DPS, and what to do), and time with nothing cast. Items are ordered by DPS at stake."""
    prior = o.get("prior") or {}
    keys, items = [], []
    for x in o.get("checks") or []:
        if x.get("ok") is False:
            key = f"check:{x['check']}"
            keys.append(key)
            items.append({"t": x.get("fix") or f"{x['check']}: {x['got']} (goal {x['goal']})", "tag": repeat_tag(prior, key),
                          "w": 0, "kind": "check"})
    out = {"items": [], "table": [], "peer": None}
    if o["role"] != "Healer":
        mc, md, ma = _per_min(o)
        mine = sum(md.values()) / ma if ma else 0
        peers = []
        for x in everyone:
            if x is o or x["cls"] != o["cls"] or x["spec"] != o["spec"] or x["role"] != o["role"]:
                continue
            c, d, a = _per_min(x)
            if a >= 60:
                peers.append((sum(d.values()) / a, x, c, d, a))
        if peers:
            pd_, px, pc, pdm, pa = max(peers, key=lambda t: t[0])
            out.update(peer=px["name"], my_dps=round(mine), peer_dps=round(pd_), top=mine >= pd_)
            abil = sorted(set(md) | set(pdm), key=lambda ab: -(pdm.get(ab, 0) / pa))
            for ab in abil[:14]:
                m_d, p_d = md.get(ab, 0) / ma, pdm.get(ab, 0) / pa
                m_r, p_r = 60 * mc.get(ab, 0) / ma, 60 * pc.get(ab, 0) / pa
                if max(m_d, p_d) < 0.02 * max(mine, pd_, 1):
                    continue
                out["table"].append([ab, round(m_r, 1), round(p_r, 1), round(m_d), round(p_d)])
                gap = p_d - m_d
                if mine < pd_ and gap >= 0.04 * max(1, pd_):
                    if ab in ("Melee", "Auto Shot", "Shoot"):
                        how = "more time hitting: stay in range and on the target"
                    elif p_r and m_r < 0.85 * p_r:
                        how = HINT_RATE
                    elif not p_r:
                        how = "a proc, poison, buff or pet: check it is applied and kept up"
                    else:
                        how = HINT_HIT
                    key = f"gap:{ab}"
                    keys.append(key)
                    items.append({"t": f"{ab}: {m_d:.0f} DPS from {m_r:.1f} casts a minute, against {p_d:.0f} from "
                                       f"{p_r:.1f} for {px['name'].split()[0]}; about +{gap:.0f} DPS. {how[0].upper()}{how[1:]}",
                                  "tag": repeat_tag(prior, key), "w": gap, "kind": "gap"})
            mi = st.mean(o["idle"]) if o["idle"] else 0
            pi = st.mean(px["idle"]) if px["idle"] else 0
            if mi - pi >= 0.08:
                key = "gap:idle"
                keys.append(key)
                items.append({"t": f"Nothing cast {mi * 100:.0f}% of the time, against {pi * 100:.0f}% for "
                                   f"{px['name'].split()[0]}: every global cooldown with nothing pressed is lost damage",
                              "tag": repeat_tag(prior, key), "w": (mi - pi) * mine, "kind": "idle"})
    elif o["idle"] and st.mean(o["idle"]) > 0.3:
        items.append({"t": f"Nothing cast {st.mean(o['idle']) * 100:.0f}% of the time: room for more healing",
                      "tag": "", "w": 0, "kind": "idle"})
    # checks first when nothing is priced; priced gaps by DPS; checks on the same ability merge into the gap's line
    items.sort(key=lambda i: -i["w"])
    out["items"] = items
    o["rot_keys"] = keys
    return out


def action_plan(o: dict, n: int) -> list[str]:
    """The fix list as a plan: each problem with what fixing it is worth in points, biggest first, and how many earlier
    nights showed the same problem (o["prior"]: date -> issues). A raider who struggles every week gets the same few
    concrete steps, marked as repeats, rather than a new list each time."""
    prior = o.get("prior") or {}
    again = lambda key: repeat_tag(prior, key)
    plan = []
    per_death = BLEND["survival"] * 100 / max(1, n)
    kc = Counter(e["killer"] for e in o["early"])
    if kc:
        k = sum(kc.values())
        names = ", ".join(f"{x}{f' x{c}' if c > 1 else ''}{' (again)' if again(f'death:{x}') else ''}"
                          for x, c in kc.most_common())
        plan.append((k * per_death, f"Died early {k} time{'s' if k != 1 else ''} ({names}): about +{k * per_death:.0f} "
                                    f"points by staying alive" + (" [early deaths every night on record]"
                                                                  if prior and all(any(i.startswith("death:") for i in v)
                                                                                   for v in prior.values()) else "")))
    prep = o.get("prep")
    if prep is not None and prep < 90:
        pts = BLEND["prep"] * (100 - prep)
        plan.append((pts, f"A flask or battle elixir and food on only {prep}% of pulls: about +{pts:.0f} points by "
                          f"using both every pull" + again("prep")))
    pp = o.get("parse_pct")
    sims = [u for u in o["pulls"] if u.get("sim")]
    failed = [x for x in o.get("checks") or [] if x.get("ok") is False and x.get("fix")
              and not x["check"].endswith(" rank")]
    if pp is not None and sims:
        sp = round(o.get("sim_pct", pp))
        best = min(100, max(u["sim"]["pct"] for u in sims))
        # the sim is half the parse once peers are blended in
        pts = BLEND["parse"] * max(0, best - sp) * ((1 - PEER_W) if o.get("peer") else 1)
        if pts >= 2 and failed:
            plan.append((pts, f"Damage: the best pull ran at {best:.0f}% of the sim and the night at {sp}%; every pull at "
                              f"that pace is about +{pts:.0f} points. Start with: {failed[0]['fix']}" + again(f"check:{failed[0]['check']}")))
            failed = failed[1:]
    plan.sort(key=lambda x: -x[0])
    out = [t for _, t in plan]
    for x in failed[:2]:
        out.append(x["fix"] + again(f"check:{x['check']}"))
    return out


def write_text(o: dict, everyone: list[dict], pulls: int) -> dict:
    T, c = o["tot"], o["tot"]["casts"]
    role, early = o["role"], o["early"]
    same = [x for x in everyone if x["role"] == role]
    rank = sorted(same, key=lambda x: -(x["tot"]["heal"] if role == "Healer" else x["tot"]["dmg"])).index(o) + 1
    killers = Counter(e["killer"] for e in early)
    idle = st.median(o["idle"]) if o["idle"] else 0
    good, fix, nums = [], [], []
    if role == "Tank":
        nums = [[f"{st.median(o['taken_s']):.0f}/s", "damage taken"], [str(len(early)), "early deaths"],
                [str(o["first"]), "times first to die"],
                [str(sum(c.get(s, 0) for s in DEFENSIVES)), "defensive cooldowns"]]
        verdict = ("Never died early: lived through everything the bosses did to the raid." if not early else
                   f"Died early {len(early)} times in {pulls} pulls; the log can't show threat or assignments, so "
                   f"read this grade as survival only.")
        uses = [f"{s} {c[s]} times" for s in ("Shield Block", "Shield Wall", "Last Stand", "Holy Shield", "Divine Shield",
                                              "Lay on Hands") if c.get(s)]
        if uses:
            good.append("Cooldowns used: " + ", ".join(uses))
    elif role == "Healer":
        share = T["heal"] / max(1, sum(x["tot"]["heal"] for x in same))
        nums = [[k(T["heal"]), "effective healing" + (", most" if rank == 1 else "")],
                [f"{o['out']:.2f}×", "healer median"],
                [f"{st.median(o['over']) * 100:.0f}%" if o["over"] else "–", "overhealing"],
                [str(len(early)), "early deaths"]]
        verdict = (f"Did {share * 100:.0f}% of the raid's healing" +
                   (", the most of any healer." if rank == 1 else "."))
        if idle > 0.3:
            fix.append(f"Nothing cast for {idle * 100:.0f}% of the time: room for more healing")
    else:
        nums = [[k(T["dmg"]), "damage" + (f", {'most in raid' if rank == 1 else f'#{rank}'}")],
                [f"{o['out']:.2f}×", "raid damage median"],
                [f"{idle * 100:.0f}%", "time with nothing cast"], [str(len(early)), "early deaths"]]
        verdict = (f"{'Top' if rank == 1 else f'#{rank}'} on damage, {o['out']:.2f} times the raid's median while alive"
                   + ("; " + ("rarely died early." if len(early) <= 2 else f"but died early {len(early)} times.")))
        if idle > 0.33:
            fix.append(f"Nothing cast for {idle * 100:.0f}% of the time while alive")
        elif idle < 0.2:
            good.append(f"Busy: nothing cast only {idle * 100:.0f}% of the time")
    bfix, bgood = [], []
    how = o.get("cure_how")
    if how and sum(how.values()) >= pulls:
        parts = ", ".join(f"{k} {v}" for k, v in how.most_common())
        bgood.append(f"Removed {sum(how.values())} harmful effects from the raid ({parts})"
                     + ("" if o["role"] == "Tank" else f": worth +{o['cure_bonus']:.2f} on the score"))
    ut = o.get("util") or {}
    for kind, cnt in sorted(ut.items(), key=lambda kv: -kv[1] * UTIL_W[kv[0]]):
        most = cnt == max((x.get("util") or {}).get(kind, 0) for x in everyone) and cnt >= 2
        spells = ", ".join(f"{a} {v}" for a, v in o["util_how"][kind].most_common(3))
        if kind in ("Interrupts", "Battle resurrections") and cnt >= 1 or cnt >= 3:
            bgood.append(f"{cnt} {kind.lower()} in the pulls{', most in the raid' if most else ''} ({spells})")
    oh = o.get("offheal", 0)
    if o["role"] != "Healer" and oh >= 25000:
        bgood.append(f"Healed others for {oh / 1000:,.0f}k while also doing their own job")
    for typ, h, fl in o.get("missed", []):
        bfix.append(f"Never removed a {typ.lower()}, though {o['cls'].lower()}s can: {typ.lower()} debuffs hit the raid {h} "
                    f"times and {fl} ran their full length. Use {CURE_SPELLS[typ]} (-{MISSED_CURE:.2f} on the score)")
    b = o.get("buffs")
    if b:
        cells, used = b["cells"], b["used"]
        n = cells["Flask"][1]
        for col in ("Flask", "Elixir", "Food"):
            have = cells[col][0]
            if have == 0 and not (col == "Elixir" and cells["Flask"][0] == n):
                bfix.append(f"No {col.lower()} on any pull")
            elif 0 < have < 0.6 * n:
                bfix.append(f"{col} on only {have} of {n} pulls")
        caster = o["cls"] in ("Mage", "Warlock", "Priest") or role == "Healer"
        melee = o["cls"] in ("Rogue", "Warrior")
        for nm_ in used.get("Elixir", []) + used.get("Flask", []) + used.get("Extras", []):
            if (caster and nm_ in PHYSICAL) or (melee and nm_ in CASTER):
                bfix.append(f"{nm_} does nothing for a {o['cls'].lower()}: use a {'caster' if caster else 'physical'} one")
        if all(cells[c][0] == n for c in ("Flask", "Food")):
            bgood.append("Flask and food on every pull")
    if o["first"] >= 3:
        fix.append(f"First to die in {o['first']} pulls")
    if o["kill_deaths"]:
        fix.append(f"Died on {o['kill_deaths']} kill{'s' if o['kill_deaths'] > 1 else ''}")
    for ab, n in killers.most_common(2):
        if n >= 2:
            fix.append(f"{n} early deaths to {ab}")
    if not early:
        good.append("No early deaths")
    disp = sum(c.get(s, 0) for s in DISPELS)
    if disp >= 30:
        good.append(f"{disp} dispels: work that never shows on a damage meter")
    # interrupts that landed in boss pulls (SPELL_INTERRUPT), not casts of a spell that can interrupt: Enhancement
    # shamans cast Earth Shock for damage
    ints = (o.get("util") or {}).get("Interrupts", 0)
    if ints >= 3:
        good.append(f"{ints} casts interrupted in boss pulls")
    if T["ff"] > 15000:
        worst = sorted(everyone, key=lambda x: -x["tot"]["ff"]).index(o) + 1
        fix.append(f"{k(T['ff'])} damage put onto our own raid (rank {worst}): move away from the raid while you carry "
                   "a debuff that hurts those near you (Power Overwhelming on Well of Sorrow, Reeking Miasma on Gharalis)")
    bad = sorted((u for u in o["pulls"] if (u["av"].get("x") or 0) >= 2.0 and u["av"]["dmg"] >= 8000),
                 key=lambda u: -u["av"]["x"])
    seen_b = set()
    for u in bad:
        if u["boss"] in seen_b or len(seen_b) >= 2:
            continue
        seen_b.add(u["boss"])
        what = ", ".join(f"{a.split(' (')[0]} {n} time{'s' if n != 1 else ''}" for a, n, _ in u["av"]["by"][:2])
        fix.append(f"Took {u['av']['x']:.0f}x the raid's avoidable damage on {u['boss']}: {what}")
    r = o.get("rogue") or {}
    up = r.get("up", {})
    sub = o.get("spec") not in ("Combat", "Assassination", "Mutilate")   # the rows below are the Subtlety build's
    if up:
        g, rp, sd = up.get("Garrote", 0), up.get("Rupture", 0), up.get("Slice and Dice", 0)
        if sub:
            (good if g >= 0.8 else fix).append(f"Garrote up about {g * 100:.0f}% (a perfect rogue holds about 97%)")
        if sub or o.get("spec") == "Combat":   # Assassination's preset barely uses Slice and Dice: no goal there
            (good if sd >= 0.8 else fix).append(f"Slice and Dice up about {sd * 100:.0f}% (the sim holds about "
                                                f"{94 if sub else 92}%)")
        if r.get("dm_gap"):
            (good if r["dm_gap"] <= 13 else fix).append(f"Death Mark about every {r['dm_gap']:.0f} seconds")
        if sub and not c.get("Preparation"):
            fix.append("Preparation never used")
    if o["cls"] == "Rogue":  # rogue bullets come from rogue_extras, not the checklist: add the trinket ones here
        tr = [x for x in o.get("checks") or [] if x["check"].endswith("(on-use trinket)")
              or x["check"].startswith(("Trinket: ", "Weapon: ", "Blade Flurry", "Adrenaline Rush"))]
        good += [x["good"] for x in tr if x["ok"] and x["good"]][:1]
        fix += [x["fix"] for x in tr if x["ok"] is not True and x["fix"]]
    if o["cls"] != "Rogue" and o.get("checks"):
        cg, cf = ck.bullets([x for x in o["checks"] if not x["check"].endswith(" rank")])
        good += cg
        fix += cf
    # a spell below the raid's top rank is the cheapest fix there is: first on the card, every class
    fix[:0] = [x["fix"] for x in o.get("checks") or [] if x["check"].endswith(" rank") and x["ok"] is False]
    # every card names something done well, a D included (design decision, 2026-12-15): when the checks found under two,
    # add the raider's strongest standing against the raid or their own class
    o["rot"] = rotation_review(o, everyone)
    plan = action_plan(o, pulls)
    if plan:
        covered = {x.split(":")[0] for x in plan}
        rest = [f for f in fix if not re.match(r"\d+ early deaths to ", f) and f not in plan
                and not any(f.startswith(x.split(" [")[0][:40]) for x in plan)]
        ranks = [x["fix"] for x in o.get("checks") or [] if x["check"].endswith(" rank") and x["ok"] is False]
        rest = [f for f in rest if f.split(":")[0] not in covered and f not in ranks]
        tagged = []
        for f in rest:
            key = "fix:" + re.split(r"\d", f, 1)[0].strip().lower()
            o.setdefault("fix_keys", []).append(key)
            tagged.append(f + repeat_tag(o.get("prior") or {}, key) if len(key) > 8 and " [" not in f else f)
        fix = ranks + plan + tagged
    have = " ".join(good)
    for s in strengths(o, everyone):
        if len(good) >= 2:
            break
        first = s.split(" ")[0]
        if s in good or ("on every pull" in s and "on every pull" in have) or (first[0].isupper() and first in have
                                                                                and "times a minute" in s):
            continue
        good.append(s)
    return {"verdict": verdict, "numbers": nums, "good": good or ["Kept going through a long first night"],
            "fix": fix or ["Nothing stood out in the log: keep it up"], "buff_fix": bfix, "buff_good": bgood}


# ---------------------------------------------------------------- Armory art

def armory(full: str) -> dict | None:
    """Render and race backdrop for a character, cached; None when the Armory has no page."""
    slug = "-".join(full.split("-")[:2]).lower()
    d = ARMORY_CACHE / slug
    meta = d / "meta.json"
    if meta.exists():
        return json.loads(meta.read_text())
    d.mkdir(parents=True, exist_ok=True)
    try:
        html = fs.http(fs.ARMORY_PAGE.format(lang="us", region="us", slug=urllib.parse.quote(slug)),
                       headers={"User-Agent": "Mozilla/5.0 (forever-sim)"}).decode("utf-8", "replace")
        m = "var characterProfileInitialState = "
        state, _ = json.JSONDecoder().raw_decode(html[html.index(m) + len(m):])
        r = state["character"]["render"]
        fg, bg = r["foreground"]["url"], r["background"]["url"]
        get = lambda u: urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": "Mozilla/5.0"}),
                                               timeout=30).read()
        (d / "model.png").write_bytes(get(fg))
        bgname = bg.rsplit("/", 1)[1].rsplit(".", 1)[0] + ".webp"
        bgsrc = ARMORY_CACHE / "bg" / bgname
        if not bgsrc.exists():
            bgsrc.parent.mkdir(exist_ok=True)
            tmp = bgsrc.with_suffix(".jpg")
            tmp.write_bytes(get(bg))
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(tmp), "-vf", "scale=900:-2", "-q:v", "80",
                            str(bgsrc)], check=True)
        if not (ARMORY_CACHE / "bg" / "shadow.webp").exists():
            tmp = ARMORY_CACHE / "bg" / "shadow.png"
            tmp.write_bytes(get(r["shadow"]["url"]))
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(tmp), str(ARMORY_CACHE / "bg" / "shadow.webp")],
                           check=True)
        crop_model(d / "model.png", d / "model.webp")
        info = {"bg": bgname}
    except Exception as e:  # no Armory page, or the layout changed
        print(f"  armory: {full}: {e}", file=sys.stderr)
        info = None
    meta.write_text(json.dumps(info))
    return info


def crop_model(src: Path, dst: Path) -> None:
    """Crop the 1600x1200 transparent render to the character, 3:4, feet at the bottom, 540x720 WebP."""
    W, H = 1600, 1200
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(src), "-vf", "alphaextract,format=gray", "-f", "rawvideo",
                          "-"], check=True, capture_output=True).stdout
    rows = [y for y in range(H) if max(raw[y * W:(y + 1) * W]) > 12]
    cols = [x for x in range(W) if max(raw[x::W]) > 12]
    x0, x1, y0, y1 = min(cols), max(cols), min(rows), max(rows)
    pad = 10
    h, w = y1 - y0 + 2 * pad, x1 - x0 + 2 * pad
    ch = min(H, max(h, int(w * 4 / 3)))
    cw = min(W, int(ch * 3 / 4))
    cx = (x0 + x1) // 2
    X = max(0, min(W - cw, cx - cw // 2))
    Y = max(0, min(H - ch, y1 + pad - ch))
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(src), "-vf",
                    f"crop={cw}:{ch}:{X}:{Y},scale=540:720:flags=lanczos", "-c:v", "libwebp", "-q:v", "88", str(dst)],
                   check=True)


# ---------------------------------------------------------------- page

SIM_SETUP_VERSION = "v3"   # bump when what a ceiling assumes changes, so cached ceilings from before are not mixed in
SETUP_BUFFS = ("Fortitude", "Mark", "Intellect", "Spirit", "Kings", "Might", "Wisdom")


def pull_setup(o: dict, e: dict, timeline) -> dict:
    """The consumables (by column) and class buffs one raider had when the pull started, for the sim to use. Empty
    when the log has no COMBATANT_INFO line for them on that pull (the sim then keeps its preset)."""
    guid = o["guid"]
    ids = e["info"].get(guid)
    if ids is None:
        return {}
    s = {col.lower(): sorted([i, CONSUMABLES[i][1]] for i in ids if i in CONSUMABLES and CONSUMABLES[i][0] == col)
         for col in ("Flask", "Elixir", "Food", "Extras")}
    s["extra"] = s.pop("extras")
    # a mana user's sim gets Judgement of Wisdom on its boss when a paladin kept it on this pull's boss (the log
    # shows its mana returns): without it an Arcane mage's sim runs dry on any long fight and real mages "beat" it
    if o["cls"] in MANA_CLASSES and e.get("jow", 0) >= JOW_MIN:
        s["boss_debuffs"] = ["judgement_of_wisdom"]
    # only the buffs that matter to the class, as in the buffs grid: a warrior with no Wisdom lost nothing
    s["buffs"] = {c: had_buff(timeline.get((guid, c), []), e["start"]) for c in SETUP_BUFFS
                  if not (c in ("Intellect", "Spirit", "Wisdom") and o["cls"] not in MANA_CLASSES)
                  and not (c == "Might" and not uses_ap(o))}
    return s


def sim_summary(runs: list[dict]) -> dict:
    """One raider's per-pull `assumed` records as what the page shows: each item with the pulls it was in."""
    n = len(runs)
    c = {k: Counter() for k in ("flask", "elixir", "food", "extra", "missing", "skipped", "boss_debuffs")}
    tal = Counter()
    for a in runs:
        for k in ("elixir", "extra", "missing", "skipped", "boss_debuffs"):
            c[k].update(a.get(k) or [])
        for k in ("flask", "food"):
            if a.get(k):
                c[k][a[k]] += 1
        t = a.get("talents", {})
        tal[(t.get("source"), t.get("points") or t.get("armory"), t.get("why"))] += 1
    nice = lambda x: x.replace("_", " ")
    items = {k: [f"{nice(x)} ({v} of {n})" for x, v in c[k].most_common()] for k in ("flask", "elixir", "food", "extra")}
    out = {"pulls": n, "consumables": items,
           "buffs_missing": dict(c["missing"].most_common()), "skipped": sorted(c["skipped"]),
           "talents": [{"source": src, "points": pts, "why": why, "pulls": v} for (src, pts, why), v in tal.most_common()]}
    parts = [f"{label}: " + (", ".join(items[k]) or "none")
             for k, label in (("flask", "flask"), ("elixir", "elixirs"), ("food", "food"), ("extra", "extras"))]
    jw = c["boss_debuffs"].get("judgement_of_wisdom", 0)
    if jw:
        parts.append(f"Judgement of Wisdom on the boss on {jw} of {n} pulls")
    if out["buffs_missing"]:
        parts.append("missing class buffs: " + ", ".join(f"{k} on {v} of {n} pulls" for k, v in out["buffs_missing"].items()))
    own = sum(t["pulls"] for t in out["talents"] if t["source"] == "own")
    top = out["talents"][0] if out["talents"] else {}
    if own == n:
        tal_txt = "their own" + (f" (Armory {top['points']})" if top.get("points") else "")
    elif own == 0:
        tal_txt = "the preset" + (f" ({top['why']})" if top.get("why") else "")
    else:
        tal_txt = f"their own on {own} of {n} pulls, else the preset"
    out["text"] = "; ".join(parts)
    out["talents_text"] = tal_txt
    return out


def sim_ceilings(people: list[dict], night: str, real: list[dict], timeline) -> None:
    """u["sim"] = {"ceiling", "pct"} on every pull of everyone whose spec WoWSims can sim: their own Armory gear, the
    spec's preset rotation, their own Armory talents when those are plausibly the spec played (else the preset's),
    the consumables and class buffs they actually had on that pull, one boss, the pull's length. Cached per raider,
    spec, night, length and setup. o["sim_assumed"] sums up what each raider's ceilings assumed."""
    import hashlib
    from concurrent.futures import ThreadPoolExecutor
    cache = json.loads(SIM_CACHE.read_text()) if SIM_CACHE.exists() else {}
    jobs, keys = {}, {}
    for o in people:
        if not spec_sim.simmable(o["cls"], o["spec"]):
            continue
        for u in o["pulls"]:
            if u["alive"] >= SIM_MIN_ALIVE:
                setup = pull_setup(o, real[u["i"]], timeline)
                h = hashlib.sha1(json.dumps(setup, sort_keys=True).encode()).hexdigest()[:8]
                key = keys[id(u)] = f"{SIM_SETUP_VERSION}|{o['full']}|{o['spec']}|{night}|{u['len']}|{h}"
                if key not in cache:
                    jobs[key] = (o["full"], o["cls"], o["spec"], u["len"], setup)
    if jobs:
        print(f"simming {len(jobs)} ceilings", file=sys.stderr, flush=True)

        def one(item):
            key, (full, cls, spec, ln, setup) = item
            try:
                r = spec_sim.ceiling_detail(full, cls, spec, ln, SIM_ITER, setup=setup)
                return key, {"dps": round(r["dps"], 1), "assumed": r["assumed"]}
            except Exception as e:  # noqa: BLE001 - one bad raider must not sink the report
                print(f"warning: no sim for {full} ({e})", file=sys.stderr)
                return key, None
        with ThreadPoolExecutor(2) as ex:  # each sim already uses every core
            for key, v in ex.map(one, jobs.items()):
                if v:
                    cache[key] = v
        SIM_CACHE.parent.mkdir(parents=True, exist_ok=True)
        SIM_CACHE.write_text(json.dumps(cache, indent=0))
    for o in people:
        runs = []
        for u in o["pulls"]:
            c = cache.get(keys.get(id(u), ""))
            if c and u["alive"] >= SIM_MIN_ALIVE and u["unit"] == "DPS":
                u["sim"] = {"ceiling": c["dps"], "pct": round(100 * u["rate"] / c["dps"], 1)}
                runs.append(c["assumed"])
        if runs:
            o["sim_assumed"] = sim_summary(runs)
    skipped = {x for o in people for x in (o.get("sim_assumed") or {}).get("skipped", [])}
    if skipped:
        print("note: left out of the sims (no damage effect, a potion, or not in the sim): "
              + "; ".join(sorted(skipped)), file=sys.stderr)


def sim_grade(o: dict, n: int) -> bool:
    """Grade one raider on damage per second while alive as a share of their own sim ceiling, averaged over the
    night's pulls weighted by time alive. False when they have no simmed pull."""
    # a pull a damage dealer spent healing (more healing than damage) is not a damage pull: left out (design decision, 2026-12-16)
    healed = [u for u in o["pulls"] if u.get("sim") and o["role"] == "Damage" and u["heal"] > u["dmg"]]
    us = [u for u in o["pulls"] if u.get("sim") and u not in healed]
    if not us:
        return False
    w = sum(u["alive"] for u in us)
    # a pull above 100% is damage to adds, which a one-boss sim cannot do (or something else the sim lacks): it counts
    # as 100, never more, and the page says so. Was: mana the sim lacked (Judgement of Wisdom, now simmed); the rest of
    # the old note:
    # sim's): it counts as 100, never more, and the page says so
    adj = [u for u in us if "adj" in u["sim"]]
    raw = sum(min(100.0, u["sim"]["pct"]) * u["alive"] for u in us) / w
    base = sum((u["sim"]["adj"] if "adj" in u["sim"] else min(100.0, u["sim"]["pct"])) * u["alive"] for u in us) / w
    o["sim_pct"] = round(base, 1)
    over = [u for u in us if u["sim"]["pct"] > 100]
    nk = len(o["early"])
    dpen = min(W_EARLY_CAP, W_EARLY * nk)
    rows = [[f"Share of their own sim ceiling: damage per second while alive on {len(us)} pull"
             f"{'s' if len(us) != 1 else ''}, against a sim of the same {o['spec']} {o['cls']} in their own gear, "
             "with the talents, consumables and class buffs they had, for the same fight length, weighted by time alive"
             + (f" ({len(over)} pull{'s' if len(over) != 1 else ''} above 100%, from damage to adds the one-boss sim cannot do, counted as 100%)" if over else "")
             + (f"; {len(healed)} pull{'s' if len(healed) != 1 else ''} spent healing left out" if healed else "")
             + (f". Weighed by boss ({len(adj)} of {len(us)} pulls, kills only): each kill's share divided by how much of the sim "
                f"the top {boss_factor.TOP_N} {o['spec']} players on Warcraft Logs keep on that boss, against their "
                f"typical boss tonight (raw share {raw:.0f})" if adj else ""), base]]
    pe = o.get("peer")
    if pe:
        # half the sim, half "players like you" on Warcraft Logs (design decision, 2026-12-16: the sim never fights a mechanic)
        rows[0][0] = f"Sim {base:.0f}: " + rows[0][0]
        base = (1 - PEER_W) * base + PEER_W * pe["pct"]
        rows[0] = [f"Parse = {1 - PEER_W:g} × sim + {PEER_W:g} × players like you. " + rows[0][0]
                   + f". Players like you {pe['pct']:.0f}: the share of Warcraft Logs' ranked kills by the same spec, "
                     f"at an item level within {peers.ILVL:g} and a fight length within {peers.LENGTH * 100:.0f}%, "
                     f"that their kills beat ({pe['kills']} kill{'s' if pe['kills'] != 1 else ''}, about {pe['n']:,} "
                     f"comparable kills each)", base]
    rows = [rows[0],
            [f"Early deaths: {nk} × {W_EARLY:g} (at most {W_EARLY_CAP:g})", -dpen]]
    rows.extend(help_rows(o, n))
    cb = o["help_bonus"]
    for typ, h, fl in o["missed"]:
        rows.append([f"Never removed a {typ.lower()}, which {o['cls'].lower()}s can", -W_MISSED])
    o["score"] = base - dpen + cb - W_MISSED * len(o["missed"])
    o["tier"] = next(t for t, cut in SIM_TIERS if o["score"] >= cut)
    o["breakdown"] = [[a, round(v, 1)] for a, v in rows]
    o["graded"] = "sim"
    return True


def help_rows(o: dict, n: int) -> list:
    """Breakdown rows for helping the raid: the cleansing bonus as before (not tanks), then the utility bonus, with
    the two together held to W_CURE_CAP. Rows sum to the points added to the score."""
    rows = []
    cures = sum(o.get("cures", Counter()).values())
    cb = 0.0 if o["role"] == "Tank" else min(W_CURE_CAP, W_CURE * cures / max(1, n))
    if cb:
        rows.append([f"Cleansing: {cures} harmful effects removed in {n} pulls, {W_CURE:g} per pull "
                     f"(at most {W_CURE_CAP:g})", cb])
    parts, raw = [], 0.0
    for kind, c in (o.get("util") or {}).items():
        pts = UTIL_W[kind] * c / max(1, n)
        raw += pts
        parts.append(f"{c} {kind.lower()} × {UTIL_W[kind]:g}")
    oh = o.get("offheal", 0) if o["role"] != "Healer" else 0
    if oh >= OFFHEAL_UNIT:
        raw += W_OFFHEAL * oh / OFFHEAL_UNIT / max(1, n)
        parts.append(f"{oh / 1000:,.0f}k healing on others × {W_OFFHEAL:g} per 10k")
    ub = min(W_CURE_CAP - cb, raw)
    if ub > 0:
        rows.append([f"Utility: {', '.join(parts)}, over {n} pulls (cleansing and utility together at most "
                     f"{W_CURE_CAP:g})", ub])
    o["help_bonus"] = sum(v for _, v in rows)
    return rows



HEAL_OVER_OK = 30.0   # overhealing up to this share is normal; each point above it comes off that pull


def heal_grade(o: dict, n: int) -> bool:
    """Grade a healer against their own potential, from the log: the share of time spent casting, less any
    overhealing above HEAL_OVER_OK (healing nobody needed is not potential used), per pull, weighted by time
    alive. The sim has no healer model that knows how much damage the raid took."""
    us = [u for u in o["pulls"] if u["alive"] >= SIM_MIN_ALIVE]
    if o["role"] != "Healer" or not us:
        return False
    for u in us:
        over = max(0.0, (u.get("overheal") or 0) - HEAL_OVER_OK)
        u["potential"] = {"active": 100 - u["idle"], "over_cut": round(over), "pct": max(0, 100 - u["idle"] - over)}
    w = sum(u["alive"] for u in us)
    active = sum((100 - u["idle"]) * u["alive"] for u in us) / w
    over_cut = sum(u["potential"]["over_cut"] * u["alive"] for u in us) / w
    nk = len(o["early"])
    dpen = min(W_EARLY_CAP, W_EARLY * nk)
    rows = [[f"Time spent casting: {len(us)} pulls, weighted by time alive", active]]
    if over_cut:
        rows.append([f"Overhealing above {HEAL_OVER_OK:g}% (healing nobody needed), per pull", -over_cut])
    rows.append([f"Early deaths: {nk} × {W_EARLY:g} (at most {W_EARLY_CAP:g})", -dpen])
    rows.extend(help_rows(o, n))
    cb = o["help_bonus"]
    for typ, h, fl in o["missed"]:
        rows.append([f"Never removed a {typ.lower()}, which {o['cls'].lower()}s can", -W_MISSED])
    o["score"] = sum(v for _, v in rows)
    o["tier"] = next(t for t, cut in SIM_TIERS if o["score"] >= cut)
    o["breakdown"] = [[a, round(v, 1)] for a, v in rows]
    o["graded"] = "self"
    return True


def avoid_scores(out: dict) -> None:
    """Avoidable damage per second alive, against the average of the non-tank raiders on the same pull (fight luck and
    boss both cancel out). Tanks are not judged: tank hits and positioning are forced. Sets, per pull, u["av"]["x"]
    (multiple of the raid's rate) and u["av"]["bad"] (0 at the raid's average or better, 1 at AV_FULL times it), and per
    raider o["av_bad"] (mean of bad over judged pulls), o["av_pulls"], o["av_tot"]."""
    byp = defaultdict(list)
    for o in out.values():
        for u in o["pulls"]:
            byp[u["i"]].append((o, u))
    for i, rows in byp.items():
        rates = [u["av"]["dmg"] / max(1, u["alive"]) for o, u in rows if o["role"] != "Tank"]
        tot = sum(u["av"]["dmg"] for o, u in rows if o["role"] != "Tank")
        ref = st.mean(rates) if rates else 0
        for o, u in rows:
            u["av"]["x"] = None
            if o["role"] == "Tank" or tot < AV_MIN or ref <= 0:
                continue
            x = (u["av"]["dmg"] / max(1, u["alive"])) / ref
            u["av"]["x"] = round(x, 2)
            u["av"]["bad"] = min(1.0, max(0.0, (x - 1) / (AV_FULL - 1)))
    for o in out.values():
        js = [u["av"]["bad"] for u in o["pulls"] if u["av"].get("x") is not None]
        o["av_bad"] = st.mean(js) if js else 0.0
        o["av_pulls"] = len(js)
        o["av_tot"] = {"dmg": sum(u["av"]["dmg"] for u in o["pulls"]), "hits": sum(u["av"]["hits"] for u in o["pulls"])}


BLEND = {"parse": 0.55, "survival": 0.30, "prep": 0.15}
PEER_W = 0.5   # the parse's share from "players like you" (peers.py) where a raider has it; the sim keeps the rest
FF_CUT = 15.0       # most a raider loses from survival for damage dumped on the raid (Power Overwhelming), at the raid's worst


RANK_USE: dict = defaultdict(Counter)   # raider guid -> spell id -> casts in boss pulls
# heals are often cast below top rank on purpose, to save mana: shown, never a fix
HEAL_WORDS = ("Heal", "Holy Light", "Flash of Light", "Rejuvenation", "Regrowth", "Renew", "Prayer of", "Healing",
              "Holy Shock", "Tranquility", "Holy Nova", "Lifebloom", "Swiftmend", "Wild Growth", "Penance")
RANK_MIN = 3        # casts of a lower rank before it is mentioned
RANK_CACHE = fs.CACHE_DIR / "raids" / "top-ranks.json"   # spell name -> highest rank any raider cast, any night
RANK_SKIP = {"Fade", "Feint", "Cower", "Feign Death",   # threat drops: the rank barely matters
             "Wing Clip", "Hamstring", "Frost Shock"}   # snares: cast for the slow, not the damage


def rank_table() -> dict:
    """spell id -> (name, rank) for every ranked spell in WoWSims' database."""
    try:
        db = json.loads((fs.tools_dir() / "db.json").read_text())
    except Exception:
        return {}
    return {s["id"]: (s["name"], s["rank"]) for s in db.get("spellIcons", []) if s.get("rank")}


def rank_checks(people: list[dict]) -> dict:
    """Rotation-check rows per raider guid for spells cast below the highest rank anyone in the raid cast that night
    (the raid's top rank, not the database's: Forever may not have the book ranks yet). Damage spells and seals below
    it are a fix; heals are information (downranking saves mana); rank 1 is never flagged (a snare or a cheap filler)."""
    R = rank_table()
    if not R:
        return {}
    top: dict = {}
    for g, c in RANK_USE.items():
        for sid in c:
            if sid in R:
                n, rk = R[sid]
                top[n] = max(top.get(n, 0), rk)
    who_top = defaultdict(set)
    names = {o["guid"]: o["name"] for o in people}
    for g, c in RANK_USE.items():
        for sid in c:
            if sid in R and R[sid][1] == top[R[sid][0]] and g in names:
                who_top[R[sid][0]].add(names[g])
    # ranks seen on earlier nights count too: a rank someone had last week exists for everyone
    seen_now = dict(top)
    try:
        known = json.loads(RANK_CACHE.read_text()) if RANK_CACHE.exists() else {}
    except ValueError:
        known = {}
    for n, v in known.items():
        if v["rank"] > top.get(n, 0) and n in top:
            top[n] = v["rank"]
    for n, rk in seen_now.items():
        if rk > known.get(n, {}).get("rank", 0):
            known[n] = {"rank": rk, "by": sorted(who_top[n])[:3]}
    try:
        RANK_CACHE.parent.mkdir(parents=True, exist_ok=True)
        RANK_CACHE.write_text(json.dumps(known, indent=1, sort_keys=True))
    except OSError:
        pass
    out = defaultdict(list)
    for o in people:
        c = RANK_USE.get(o["guid"], Counter())
        tot, low = Counter(), defaultdict(Counter)
        for sid, k in c.items():
            if sid in R:
                n, rk = R[sid]
                tot[n] += k
                if 1 < rk < top[n]:
                    low[n][rk] += k
        for n, rks in sorted(low.items()):
            k = sum(rks.values())
            if k < RANK_MIN or n in RANK_SKIP:
                continue
            used = ", ".join(f"rank {rk}" for rk in sorted(rks))
            heal = any(w in n for w in HEAL_WORDS)
            if seen_now.get(n, 0) >= top[n]:
                others = sorted(who_top[n] - {o["name"]})[:3]
                src = f"highest rank cast in the raid tonight: {top[n]}" + (f" ({', '.join(others)})" if others else "")
            else:
                others = [x for x in known.get(n, {}).get("by", []) if x != o["name"]][:3]
                src = f"highest rank seen on our raid nights: {top[n]}" + (f" ({', '.join(others)})" if others else "")
            got = f"{used}, {k} of {tot[n]} casts"
            if heal:
                out[o["guid"]].append(ck.R(f"{n} rank", got, "information (a lower rank saves mana)", None, src))
            else:
                out[o["guid"]].append(ck.R(f"{n} rank", got, f"rank {top[n]}", False, src,
                                           fix=f"{n} cast at {used} ({k} of {tot[n]} casts) while rank {top[n]} is out"
                                               + (f" ({others[0]} has it)" if others else "")
                                               + ": train or buy the top rank"))
    return out


def blend_verdict(o: dict, n: int) -> str:
    """A draft verdict in the blend's own terms: the parse, what early deaths and preparation cost in points, the
    helping bonus, and the biggest gain. Neutral wording, no pronouns."""
    pp, kind = o.get("parse_pct"), o.get("graded")
    sims = [u for u in o["pulls"] if u.get("sim")]
    if kind == "sim" and sims:
        best = max(sims, key=lambda u: u["sim"]["pct"])
        head = (f"{round(o.get('sim_pct', pp))}% of their own sim ceiling, best pull {min(100, round(best['sim']['pct']))}% on {best['boss']}"
                + (" (damage to adds pushes a pull past a one-boss sim)" if best["sim"]["pct"] > 100 else "") + ".")
        if o.get("peer"):
            head += (f" Against players like them on Warcraft Logs (same spec, similar item level and fight length) "
                     f"their kills beat {o['peer']['pct']:.0f}%; the parse is the two halved, {pp}.")
    elif kind == "self":
        head = f"Cast for {pp}% of the night, less any heavy overhealing."
    elif kind == "raid":
        head = f"Damage {pp} on the sim scale, measured against the raid median (no sim or upload for this spec)."
    elif kind == "world":
        head = f"World percentile {pp}."
    else:
        head = ""
    k = len(o["early"])
    death_cost = BLEND["survival"] * 100 * k / max(1, n)
    prep = o.get("prep", 100)
    prep_cost = BLEND["prep"] * (100 - prep)
    parse_cost = BLEND["parse"] * (100 - (pp or 0))
    parts = [head]
    parts.append(f"{k} early death{'s' if k != 1 else ''} cost {death_cost:.0f} points." if k else "Never died early.")
    if prep_cost >= 1:
        parts.append(f"A flask or elixir and food on {prep}% of pulls cost {prep_cost:.0f}.")
    if o.get("help_bonus", 0) >= 1:
        parts.append(f"Helping the raid earned {o['help_bonus']:.0f}.")
    gains = {"staying alive": death_cost, "coming prepared": prep_cost, "the rotation": parse_cost}
    top, val = max(gains.items(), key=lambda kv: kv[1])
    if val >= 3:
        parts.append(f"Biggest gain: {top}.")
    return " ".join(x for x in parts if x)


def living(d: dict, L: float) -> list[tuple[float, float]]:
    """The stretches of a pull (seconds from its start) a raider was alive: up to their first death, and again from a
    battle res to their next death or the pull's end."""
    out, at = [], 0.0
    for died, raised in d.get("down") or ([[d["death"], None]] if d.get("death") is not None else []):
        if died > at:
            out.append((at, min(died, L)))
        if raised is None:
            return out
        at = raised
    if at < L:
        out.append((at, L))
    return out


def blend_grade(o: dict, n: int, ff_max: float, raid_scale: float | None = None) -> None:
    """The parse is half the grade, not all of it: parse (as graded above, before adjustments), survival (early
    deaths, damage dumped on our own raid) and preparation (battle elixir or flask, and food, on each real pull),
    weighted by BLEND, then the cleansing bonus and missed-cure penalty on top as before. Sets o["parse_pct"] too."""
    base = o["breakdown"][0][1] if o.get("graded") in ("sim", "self", "world") else None
    if base is None and o.get("graded", "raid") == "raid" and raid_scale and o["breakdown"]:
        # no sim and no Warcraft Logs upload: output against the role's raid median (1.0 = median), put on the sim
        # scale so the raid's median equals the raid's median share of own sim ceiling
        base = min(100.0, o["breakdown"][0][1] * raid_scale)
        o["graded"] = "raid"
    if base is None:
        return
    ep = len(o["early"]) / max(1, n)
    ff = o["tot"].get("ff", 0)
    ff_cut = FF_CUT * ff / ff_max if ff_max else 0.0
    av_cut = AV_CUT * o.get("av_bad", 0.0)
    survival = max(0.0, 100 * (1 - ep) - ff_cut - av_cut)
    cells = (o.get("buffs") or {}).get("cells", {})
    fe = [max((cells.get(c) or [0, 1])[0] for c in ("Flask", "Elixir")) / max(1, (cells.get("Elixir") or [0, 1])[1])]
    food = (cells.get("Food") or [0, 1])
    prep = 100 * (fe[0] + food[0] / max(1, food[1])) / 2
    what = {"sim": "half sim, half players like you" if o.get("peer") else "share of own sim ceiling", "self": "time spent casting", "world": "world percentile",
            "raid": f"no sim or upload for this spec: output against the raid median, scaled so the median is "
                    f"{raid_scale:.0f}" if raid_scale else "raid"}[o["graded"]]
    rows = [[f"Parse ({what}): {base:.0f} × {BLEND['parse']:g}", BLEND["parse"] * base],
            [f"Survival: {100 * (1 - ep):.0f} for {len(o['early'])} early deaths in {n} pulls"
             + (f", minus {ff_cut:.0f} for {ff / 1000:,.0f}k damage dumped on the raid" if ff_cut >= 0.5 else "")
             + (f", minus {av_cut:.0f} for avoidable damage ({o['av_tot']['hits']} hits, {o['av_tot']['dmg'] / 1000:,.0f}k)"
                f" above the raid's average" if av_cut >= 0.5 else "")
             + f" = {survival:.0f} × {BLEND['survival']:g}", BLEND["survival"] * survival],
            [f"Preparation: {prep:.0f} (battle elixir or flask, and food, on each pull) × {BLEND['prep']:g}",
             BLEND["prep"] * prep]]
    rows.extend(help_rows(o, n))
    cb = o["help_bonus"]
    for typ, h, fl in o["missed"]:
        rows.append([f"Never removed a {typ.lower()}, which {o['cls'].lower()}s can", -W_MISSED])
    o["score"] = sum(v for _, v in rows)
    o["tier"] = next(t for t, cut in SIM_TIERS if o["score"] >= cut)
    o["breakdown"] = [[a, round(v, 1)] for a, v in rows]
    o["blend"] = True
    o["survival"], o["prep"] = round(survival), round(prep)


# The scoring's version history, newest first: (version, date, what changed). Shown at the bottom of every page.
# Add an entry whenever the scoring changes.
VERSIONS = [
    ("10", "17 Dec 2026", "Hard bosses count for more", [
        "The sim is one boss standing still, so each pull is now weighed by how much of the sim the top 10 players of "
        "the spec on Warcraft Logs keep on that boss, against their typical boss that night",
        "Kills only: a wipe keeps its plain share of the sim. An add or cleave boss (Bandalar) counts for less, a mechanic-heavy one (Gharalis, Battalion) for more; the "
        "night's overall level stays the same",
        "Rotation checks now follow each rogue spec's own sim (Combat no longer checked on Garrote or Preparation)",
    ]),
    ("9", "17 Dec 2026", "Every damage spec simmed", [
        "Every damage spec WoWSims has is now simmed (Balance, Feral, Enhancement, Shadow, Fire, Combat, hunters, "
        "warlocks)",
        "A pull a damage dealer spent healing no longer counts against their damage",
        "Five-man dungeon runs on a raid night are no longer graded",
        "New, not graded: on-use trinket checks, and trinket and weapon tips from the top players on Warcraft Logs",
    ]),
    ("8", "13 Dec 2026", "Fix: mages no longer \"beat\" their sim", [
        "Mages' sims ran out of mana on long fights, so real mages scored over 100%",
        "Mana users' sims now get the paladins' Judgement of Wisdom when the boss had it, as in the real fight",
        "A pull still above 100% comes from damage to adds, which a one-boss sim cannot do",
    ]),
    ("7", "13 Dec 2026", "Fairer sims, more of the job counted", [
        "Your sim uses the talents, consumables and buffs you actually had",
        "Skipping consumables now costs points once (preparation), not twice",
        "A pull above your sim counts as 100%",
        "Survival also counts avoidable boss damage you took",
        "Battle res, Innervate, blessings, raid cooldowns, interrupts and off-healing earn credit, like cleansing",
        "New, not graded: rotation checks and your trend across nights",
    ]),
    ("6", "13 Dec 2026", "The blend", [
        "Tier = parse 55% + survival 30% + preparation 15%",
        "Your parse shows as a badge beside every tier",
        "Warcraft Logs average shown beside it, not graded",
    ]),
    ("5", "13 Dec 2026", "Healers graded on their own effort", [
        "Share of each fight spent casting, less overhealing above 30%",
    ]),
    ("4", "13 Dec 2026", "Graded against your own best", [
        "Your damage as a share of a sim of your spec in your own gear",
        "The world percentile became a data point",
    ]),
    ("3", "13 Dec 2026", "Graded against the world", [
        "Warcraft Logs percentile against everyone of your spec",
    ]),
    ("2", "13 Dec 2026", "Cleansing, buffs and the full parse", [
        "Credit for cleansing, totem pulses included",
        "Healers lose points for never curing what their class can",
        "Buffs and consumables grid, and the full parse per raider",
    ]),
    ("1", "12 Dec 2026", "First report", [
        "Each raider against the raid's median for their role, less early deaths",
    ]),
]


def blend_method(people: list[dict] = ()) -> list[str]:
    """The method notes for the blended tier, in the order a curious reader needs them."""
    util = ", ".join(f"{k.lower()} {v:g}" for k, v in UTIL_W.items())
    return [
        "Source: one combat log, every boss pull of the night, each raider's gear from the Armory, and WoWSims Forever. "
        f"Pulls under {REAL_PULL:g} seconds (resets) are left out.",
        "Parse, damage dealers and tanks: damage per second while alive as a share of their own sim ceiling. The sim "
        "plays the same spec in their own gear, with the consumables and class buffs they had on that pull and their "
        "own talents (the spec's standard talents when the Armory shows another spec), against one boss for the same "
        f"length of fight. Pulls are weighted by time alive; anyone alive under {SIM_MIN_ALIVE:g} seconds is left out. "
        "Mana users' sims get a paladin's Judgement of Wisdom on the boss when the log shows it on that pull. A pull above "
        "100% comes from damage to adds, which a one-boss sim cannot do, and counts as 100%. A pull a damage dealer "
        "spent healing (more healing than damage) is left out.",
        *([f"Players like you: the sim never moves or dodges, so the parse is {1 - PEER_W:g} sim and {PEER_W:g} how "
            "each kill compares on Warcraft Logs with ranked kills of the same boss by the same spec, at a similar item "
            "level and fight length."] if any(o.get("peer") for o in people) else []),
        "Gear tips (not graded): the trinkets the top 100 kills of your spec on these bosses wear on Warcraft Logs, "
        "and for melee their main hand per boss, simmed in your own gear; a tip shows when the sim gains 1% or more.",
        "Parse, healers: no sim models how much damage a raid took, so it is the share of each pull spent casting, less "
        f"overhealing above {HEAL_OVER_OK:g}%, weighted by time alive.",
        f"Tier = parse × {BLEND['parse']:g} + survival × {BLEND['survival']:g} + preparation × {BLEND['prep']:g}, plus "
        "the helping bonus.",
        "Survival: 100, less the share of pulls with an early death (one on a kill, or more than 20 seconds before a "
        f"wipe ended), less up to {FF_CUT:g} for damage dumped on our own raid (the raid's worst loses all of it), less up "
        f"to {AV_CUT:g} for avoidable boss damage taken above the raid's average ({AV_FULL:g}x the average loses all of "
        "it; tanks are not judged).",
        "Preparation: the share of pulls started with a flask or battle elixir, averaged with the share started with food.",
        f"Helping bonus: {W_CURE:g} per harmful effect removed from the raid per pull (not tanks), plus utility per pull "
        f"({util}, and 1 per 10k healing on others by a non-healer), at most {W_CURE_CAP:g} together; minus "
        f"{W_MISSED:g} for a healer who never removed a debuff type their class can.",
        "Tiers: S from 90, A from 80, B from 70, C from 60, else D. Boss fights cost everyone some of the ceiling, so 80 "
        "is a very good night.",
        "Shown, not graded: the Warcraft Logs world percentile, rotation checks against the sim's rotation, mana, the "
        "trend across nights, and each pull against this raid's median.",
    ]


def world_grade(o: dict, n: int) -> bool:
    """Regrade one raider from their Warcraft Logs kill percentiles. False (raid-based grade kept) when they have no
    ranked kill."""
    ws = [u["world"] for u in o["pulls"] if u.get("world")]
    if not ws:
        o["graded"] = "raid"
        return False
    base = st.mean(w["pct"] for w in ws)
    spec = ws[0].get("spec") or o["spec"]
    nk = len(o["early"])
    dpen = min(W_EARLY_CAP, W_EARLY * nk)
    metric = "healing" if ws[0]["metric"] == "hps" else "damage"
    rows = [[f"World percentile: {metric} on {len(ws)} ranked kill{'s' if len(ws) != 1 else ''}, against every logged "
             f"{spec} {o['cls']} on that boss (Warcraft Logs), averaged", base],
            [f"Early deaths: {nk} × {W_EARLY:g} (at most {W_EARLY_CAP:g})", -dpen]]
    rows.extend(help_rows(o, n))
    cb = o["help_bonus"]
    for typ, h, fl in o["missed"]:
        rows.append([f"Never removed a {typ.lower()}, which {o['cls'].lower()}s can", -W_MISSED])
    o["score"] = base - dpen + cb - W_MISSED * len(o["missed"])
    o["tier"] = next(t for t, cut in WORLD_TIERS if o["score"] >= cut)
    o["breakdown"] = [[a, round(v, 1)] for a, v in rows]
    o["graded"] = "world"
    return True


SIM_ROLE_TEXT = {
    "Damage": {"title": "Damage dealers", "conf": "hi", "label": "Against their own ceiling",
               "uses": "Damage per second while alive on every pull, as a share of what a sim of the same spec in "
                       "their own gear does over the same length of fight, then a few points off per early death and "
                       "on for cleansing. Their world percentile is shown as a data point, not graded.",
               "missing": "The sim is one boss standing still with full buffs: movement, adds and mechanics are not "
                          "in it, so nobody reaches 100. Not seen: who was told to switch or handle a mechanic."},
    "Tank": {"title": "Tanks *", "conf": "lo", "label": "Damage against their ceiling, not tanking",
             "uses": "Damage per second while alive against a sim of the same tank spec in their own gear, then early "
                     "deaths.",
             "missing": "Threat, positioning, taunt swaps and raid calls are in no log or sim. Treat tank grades as "
                        "rough."},
}
SIM_MARK = {"Tank": ("*", "tank grade: damage against their own sim, not tanking"),
            "Healer": ("†", "healer grade: time spent casting, not healing needed")}
SELF_HEALER_TEXT = {"title": "Healers †", "conf": "mid", "label": "Against their own potential, roughly",
                    "uses": "The share of each pull spent casting, less overhealing above 30% (healing nobody needed), "
                            "then early deaths, cleansing, and cures their class could do but never did. Mana use and "
                            "their world percentile are shown, not graded.",
                    "missing": "No sim models how much damage a raid took, so this measures effort and waste, not "
                               "whether the right person was healed. Assignments are not in any log."}
SIM_METHOD = [
    "Source: one combat log, every boss pull of the night, each raider's gear from the Armory, and WoWSims Forever.",
    "Damage dealers and tanks start at their damage per second while alive as a share of their own sim ceiling: the "
    "same spec's preset rotation and talents in their own gear, with full raid buffs and consumables, against one "
    "boss for the same length of fight. Pulls are weighted by time alive; anyone alive under 30 seconds is left out.",
    f"Then: minus {W_EARLY:g} per early death (at most {W_EARLY_CAP:g}), plus {W_CURE:g} per harmful effect removed "
    f"from the raid per pull (at most {W_CURE_CAP:g}, not tanks), plus utility for helping the raid in the pulls "
    "(" + ", ".join(f"{k.lower()} {v:g}" for k, v in UTIL_W.items()) + f", and {W_OFFHEAL:g} per {OFFHEAL_UNIT / 1000:g}k "
    f"healing on others by a non-healer, each per pull; cleansing and utility together at most {W_CURE_CAP:g}), minus "
    f"{W_MISSED:g} for a healer who never removed a debuff type their class can. An early death is one on a kill, or more than 20 seconds before a wipe ended.",
    "Tiers on the share of the ceiling: S from 90, A from 80, B from 70, C from 60, else D. Boss fights cost "
    "everyone some of the ceiling, so 80 is a very good night.",
    "Healers have no sim (none models how much damage a raid took), so they are graded against their own potential "
    f"from the log: the share of each pull spent casting, less overhealing above {HEAL_OVER_OK:g}%, weighted by time "
    "alive, with the same adjustments and tiers. Their mana (lowest point, spent, healing per mana) is shown, not "
    "graded.",
    "World percentiles are shown for everyone as a data point for the audience. The full parse also shows each "
    "pull against this raid's median, as context.",
]

WORLD_ROLE_TEXT = {
    "Damage": {"title": "Damage dealers", "conf": "hi", "label": "Ranked against the world",
               "uses": "Damage per second on each kill, as a percentile against everyone of the same spec who logged "
                       "that boss on Warcraft Logs, then a few points off per early death and on for cleansing.",
               "missing": "Kills only: wipes are not ranked anywhere. Not seen: who was told to switch to adds or "
                          "handle a mechanic, which costs damage and is the job."},
    "Healer": {"title": "Healers †", "conf": "mid", "label": "Ranked against the world, roughly",
               "uses": "Healing per second on each kill against every healer of the same spec on that boss, then "
                       "early deaths, cleansing, and cures their class could do but never did.",
               "missing": "Healing rankings reward healing done, not healing needed: a raid that takes little damage "
                          "holds its healers' percentiles down. Assignments are not in any log."},
    "Tank": {"title": "Tanks *", "conf": "lo", "label": "Ranked on damage, not tanking",
             "uses": "Warcraft Logs ranks tanks by damage done against other tanks of the same spec, then early "
                     "deaths.",
             "missing": "Threat, positioning, taunt swaps and raid calls are in no log. Treat tank grades as rough."},
}
WORLD_MARK = {"Tank": ("*", "tank grade: a damage ranking, not a tanking one"),
              "Healer": ("†", "healer grade: healing done, not healing needed")}
WORLD_METHOD = [
    "Source: one combat log, every boss pull of the night, and the same night uploaded to Warcraft Logs.",
    "Each raider's grade starts at their average world percentile over the night's kills: damage (healing for "
    "healers) per second against everyone of the same spec who logged that boss. Wipes are not ranked anywhere.",
    f"Then: minus {W_EARLY:g} per early death (at most {W_EARLY_CAP:g}), plus {W_CURE:g} per harmful effect removed "
    f"from the raid per pull (at most {W_CURE_CAP:g}, not tanks), plus utility for helping the raid in the pulls "
    "(" + ", ".join(f"{k.lower()} {v:g}" for k, v in UTIL_W.items()) + f", and {W_OFFHEAL:g} per {OFFHEAL_UNIT / 1000:g}k "
    f"healing on others by a non-healer, each per pull; cleansing and utility together at most {W_CURE_CAP:g}), minus "
    f"{W_MISSED:g} for a healer who never removed a debuff type their class can. An early death is one on a kill, or more than 20 seconds before a wipe ended.",
    "Tiers use Warcraft Logs' colour bands: S from 95 (orange), A from 75 (purple), B from 50 (blue), C from 25 "
    "(green), else D (grey).",
    "The full parse still shows each pull against this raid's median, as context. A raider with no ranked kill is "
    "graded against the raid instead, and the parse says so.",
]

ROLE_TEXT = {
    "Damage": {"title": "Damage dealers", "conf": "hi", "label": "The log sees most of the job",
               "uses": "Damage per second while alive, against the middle of the raid, plus deaths that happened while "
                       "the raid still needed you. Damage dealt to our own raid is not counted.",
               "missing": "Not seen: who was told to switch to adds or handle a mechanic, and spec strength. Some specs "
                          "simply hit harder this patch."},
    "Healer": {"title": "Healers †", "conf": "mid", "label": "The log sees about half",
               "uses": "Healing that landed (overhealing taken out), against the other healers, plus early deaths and "
                       "time spent casting nothing.",
               "missing": "Not seen: who was assigned to heal whom, mana pressure late in a fight, and whether a death "
                          "came from a heal that could never have landed in time."},
    "Tank": {"title": "Tanks *", "conf": "lo", "label": "The log sees the least",
             "uses": "Only survival and cooldown use: deaths, damage taken, and defensive cooldowns.",
             "missing": "Not seen: threat, which is not in the log at all; assignments and taunt swaps; where the boss "
                        "and adds were held; and raid calls. Treat tank grades as rough."},
}
MARK = {"Tank": ("*", "tank grade: survival and cooldowns only"), "Healer": ("†", "healer grade: no assignments in the log")}
BUFFS_NOTE = ("How many of the night's real pulls each raider started with each buff. Flasks, elixirs, food and extras "
              "come from the raid's own pull snapshot; class and world buffs are traced from when they were cast and "
              "when they fell off. Buffs are shown here, not graded.")
METHOD = [
    "Source: one combat log, every boss pull of the night; pulls under 40 seconds (resets) are left out of averages.",
    "Output is per second while alive, against the middle of the raid for the same role. Damage to friendly players "
    "is never counted as damage.",
    "An early death is a death on a kill, or more than 20 seconds before a wipe ended.",
    "Damage dealers: output minus 0.6 per early death per pull. Healers: output minus 0.4 per early death per pull. "
    "Tanks: survival only. S from 1.35, A from 0.88, B from 0.72, C from 0.55.",
    f"Cleansing counts: +{CURE_CREDIT} per harmful effect removed from the raid, per pull, for damage dealers and "
    "healers (a cleansing totem's pulses count for the shaman who dropped it). A healer who could remove a debuff "
    f"type that hit the raid every pull, and never did, loses {MISSED_CURE}.",
    "Specs are read from what people cast, since the Armory shows whichever spec someone logged out in.",
]


def build(args) -> None:
    log = Path(args.log) if args.log else None
    if args.from_wcl:
        code = wcl.report_code(args.from_wcl)
        try:
            log = wcl_log.write(code)
        except wcl.WclError as e:
            fs.die(str(e))
        args.wcl = args.wcl or code
    if log is None:
        logdir = Path(fs.load_config().get("log_dir") or fs.DEFAULT_LOG_DIR)
        for p in sorted(logdir.glob("WoWCombatLog*.txt"), key=lambda p: -p.stat().st_mtime):
            with open(p, "rb") as fh:
                if b"ENCOUNTER_START" in fh.read():
                    log = p
                    break
        if log is None:
            fs.die("no combat log with boss encounters")
    print(f"reading {log.name}", file=sys.stderr, flush=True)
    encs, timeline, track = read_log(log)
    if not encs:
        fs.die("no boss encounters in that log")
    real = [e for e in encs if e["end"] - e["start"] >= REAL_PULL]
    night = dt.datetime.fromtimestamp(encs[0]["start"])
    notes = json.loads(Path(args.notes).read_text()) if args.notes else {}
    people = analyse(log, encs)
    bosses = [boss_guids(e) for e in real]
    ranks = rank_checks(people)
    for o in people:
        o["checks"] = ck.checklist(o, real, track, people, bosses) + ranks.get(o["guid"], []) \
            + trinkets.rows(ck.Ctx(o, real, track, people, bosses), o, real)
    code = args.wcl or notes.get("wcl")
    world = None
    if not code and wcl.read_creds().get(wcl.KEYS["id"]) and not args.no_wcl:
        # look the night up on Warcraft Logs: our raiders, in a window around the log's pulls
        try:
            uid = fs.load_config().get("wcl_user_id")
            found = wcl.find_report(int((encs[0]["start"] - 12 * 3600) * 1000), int((encs[-1]["end"] + 12 * 3600) * 1000),
                                    [o["full"] for o in people], sorted({e["boss"] for e in encs}), uid)
            if found:
                code = found.get("codes") or [found["code"]]
                print(f"warcraft logs: found {found['url']} ({found['title']}, uploaded by {found['owner']}, "
                      f"{found['raiders']} of our raiders, {found['bosses']} of our bosses)"
                      + (f"; the night is split over {len(code)} reports, all used: {', '.join(code)}"
                         if len(code) > 1 else ""), file=sys.stderr)
            else:
                print("warcraft logs: this night isn't uploaded" + ("" if uid else " (or not in the first "
                      f"{wcl.FIND_PAGES * 100} reports; set wcl_user_id in config.toml for an exact search)"),
                      file=sys.stderr)
        except wcl.WclError as e:
            print(f"warning: couldn't search Warcraft Logs ({e})", file=sys.stderr)
    if code:
        try:
            world = wcl.world_rankings(code)
            print(f"warcraft logs: {len(world['kills'])} kills in {world['title']}", file=sys.stderr)
        except wcl.WclError as e:
            print(f"warning: no world percentiles ({e})", file=sys.stderr)
    if world:
        # the n-th kill of a boss in our log is the n-th kill of that boss on the site
        theirs = {}
        for k in world["kills"]:
            theirs.setdefault(k["name"].lower(), []).append(k)
        seen = Counter()
        real_e = [e for e in encs if e["end"] - e["start"] >= REAL_PULL]
        for i, e in enumerate(real_e):
            if not e["kill"]:
                continue
            nth = seen[e["boss"].lower()]
            seen[e["boss"].lower()] += 1
            lst = theirs.get(e["boss"].lower(), [])
            if nth >= len(lst):
                continue
            ranks = {cl.norm(n): r for n, r in lst[nth]["ranks"].items()}
            for o in people:
                r = ranks.get(cl.norm(o["full"]))
                for u in o["pulls"]:
                    if u["i"] == i and r:
                        u["world"] = {"pct": r["pct"], "metric": r["metric"], "amount": r["amount"],
                                      "spec": r.get("spec")}
    n_real = len([e for e in encs if e["end"] - e["start"] >= REAL_PULL])
    if not args.no_sim:
        sim_ceilings(people, night.strftime("%Y-%m-%d"), real, timeline)
        if args.boss_factor and wcl.read_creds().get(wcl.KEYS["id"]):
            # the sim is Patchwerk: weigh each pull by how much of the sim the top players keep on that boss (design
            # decision, 2026-12-17), so a mechanic-heavy boss is not graded like a target dummy
            for (c_, s_), f_ in boss_factor.apply(people, real).items():
                print(f"boss factors {s_} {c_}: " + ", ".join(f"{next(e['boss'] for e in real if e.get('eid') == k)} "
                                                             f"{v:.2f}" for k, v in f_.items()), file=sys.stderr)
    if args.peers and wcl.read_creds().get(wcl.KEYS["id"]):
        # off by default (design decision, 2026-12-17): Warcraft Logs lists only the top 2,000 kills of a spec per boss, and
        # most of our raiders rank below that, so only a few raiders (mostly tanks) would get the figure
        for w_ in peers.annotate(people, real):
            print(f"warning: {w_}", file=sys.stderr)
    if wcl.read_creds().get(wcl.KEYS["id"]) and not args.no_gear_tips:
        seen_w = set()
        for o in people:
            r_, w2 = gear_tips.rows(o, real)
            o["checks"] = (o.get("checks") or []) + r_
            for w_ in w2:
                if w_ not in seen_w:
                    seen_w.add(w_)
                    print(f"warning: {w_}", file=sys.stderr)
    for o in people:
        if args.no_sim or not (sim_grade(o, n_real) or heal_grade(o, n_real)):
            if world:
                world_grade(o, n_real)
    order_g = {"sim": 0, "self": 0, "world": 1}
    people.sort(key=lambda o: (order_g.get(o.get("graded"), 2), -o["score"]))
    buffs = buff_table(people, encs, timeline)
    if args.blend:
        ff_max = max((o["tot"].get("ff", 0) for o in people), default=0)
        sims = sorted(o["breakdown"][0][1] for o in people if o.get("graded") == "sim")
        raid_scale = sims[len(sims) // 2] if sims else None
        for o in people:
            # early deaths per pull they were in, not per pull of the night (swaps, late arrivals)
            blend_grade(o, sum(1 for e in real if o["guid"] in e["info"]) or n_real, ff_max, raid_scale)
        people.sort(key=lambda o: -o["score"])
    over = notes.get("players", {})

    out = Path(args.out) if args.out else fs.CACHE_DIR / "raids" / night.strftime("%Y-%m-%d")
    site = out / "site"
    if site.exists():
        shutil.rmtree(site)
    (site / "img").mkdir(parents=True)
    (site / "bg").mkdir()

    wmode = any(o.get("graded") == "world" for o in people)
    smode = any(o.get("graded") == "sim" for o in people)
    tiers_of = {"sim": SIM_TIERS, "self": SIM_TIERS, "world": WORLD_TIERS}
    marks_of = {"sim": SIM_MARK, "self": SIM_MARK, "world": WORLD_MARK}

    def role_text(r):
        g = {o.get("graded") for o in people if o["role"] == r}
        if "self" in g:
            return SELF_HEALER_TEXT
        return (SIM_ROLE_TEXT if "sim" in g and r in SIM_ROLE_TEXT else WORLD_ROLE_TEXT if "world" in g
                else ROLE_TEXT)[r]
    players, draft = [], {}
    try:
        _h = load_history(history_path(args))
    except Exception:
        _h = {}
    _key = night.strftime("%Y-%m-%d")
    for o in people:
        o["prior"] = {d: v["players"][o["full"]].get("issues", {}) for d, v in sorted(_h.items())
                      if d < _key and o["full"] in v.get("players", {})}
    for o in people:
        if o.get("graded") in ("sim", "self", "world") and not o.get("blend"):
            o["parse_pct"] = round(o["breakdown"][0][1])
        elif o.get("blend"):
            o["parse_pct"] = round(o["breakdown"][0][1] / BLEND["parse"])
        ws = [u["world"]["pct"] for u in o["pulls"] if u.get("world")]
        o["world_avg"] = round(st.mean(ws)) if ws else None
        text = write_text(o, people, len(real))
        if o.get("blend"):
            text["verdict"] = blend_verdict(o, n_real)
        draft[o["name"]] = {"tier": o["tier"], "score": round(o["score"], 2), "role": o["role"],
                            "spec": o["spec"], **text}
        ov = over.get(o["name"], {})
        mark, mark_note = marks_of.get(o.get("graded"), MARK).get(o["role"], ("", ""))
        p = {"id": o["full"].replace(" ", "-"), "name": o["name"], "cls": o["cls"], "spec": ov.get("spec", o["spec"]),
             "role": ov.get("role_label", {"Damage": "Damage", "Healer": "Healer", "Tank": "Tank"}[o["role"]]),
             "tier": ov.get("tier", o["tier"]), "mark": mark, "mark_note": mark_note,
             "verdict": ov.get("verdict", text["verdict"]) + (" " + ov["verdict_append"] if ov.get("verdict_append") else ""),
             "numbers": ov.get("numbers", text["numbers"]),
             # buff bullets are facts from the pull snapshots: always added, also under hand-written text
             "good": ov.get("good", text["good"]) + text["buff_good"],
             "fix": ([x["fix"] for x in o.get("checks") or [] if x["check"].endswith(" rank") and x["ok"] is False]
                     + ov["fix"] if "fix" in ov else text["fix"]) + text["buff_fix"], "score": o["score"],
             "parse": {"role": o["role"], "breakdown": o["breakdown"], "score": round(o["score"], 2), "auto_tier": o["tier"],
                       "pulls": o["pulls"], "graded": o.get("graded", "raid"), "sim_assumed": o.get("sim_assumed"),
                       "tiers": (SIM_TIERS if o.get("blend") else tiers_of.get(o.get("graded"), TIERS))[:-1],
                       "blend": bool(o.get("blend")),
                       "help": {"cleanses": sum(o.get("cures", Counter()).values()),
                                "util": [[k, c, ", ".join(f"{a} {v}" for a, v in o["util_how"][k].most_common(4))]
                                         for k, c in (o.get("util") or {}).items()],
                                "offheal": round(o.get("offheal", 0)) if o["role"] != "Healer" else 0},
                       "rot": o.get("rot"),
                       "checks": [{k_: v for k_, v in r_.items() if k_ not in ("good", "fix")} for r_ in o["checks"]]},
             "parse_pct": o.get("parse_pct"), "parse_kind": o.get("graded"), "world_avg": o.get("world_avg"),
             "sim_pct": o.get("sim_pct"), "peer": o.get("peer")}
        art = armory(o["full"])
        if art:
            shutil.copy(ARMORY_CACHE / "-".join(o["full"].split("-")[:2]).lower() / "model.webp", site / "img" / f"{p['id']}.webp")
            shutil.copy(ARMORY_CACHE / "bg" / art["bg"], site / "bg" / art["bg"])
            p["img"], p["bg"] = f"{p['id']}.webp", art["bg"]
        else:
            p["img"], p["bg"] = "", ""
        players.append(p)
    shutil.copy(ARMORY_CACHE / "bg" / "shadow.webp", site / "bg" / "shadow.webp")
    order = "SABCD"
    players.sort(key=lambda p: (order.index(p["tier"]), -p["score"]))

    # history across nights: save this night, then give every raider their own trend
    hpath, nkey = history_path(args), night.strftime("%Y-%m-%d")
    hist = load_history(hpath)
    cur = night_record(people, encs, n_real)
    hist[nkey] = {"raid_parse": raid_parse_avg(cur), "players": cur}
    hpath.parent.mkdir(parents=True, exist_ok=True)
    hpath.write_text(json.dumps(dict(sorted(hist.items())), indent=1, ensure_ascii=False))
    dates = [d for d in sorted(hist) if d <= nkey]
    by_id = {o["full"].replace(" ", "-"): o["full"] for o in people}
    for p in players:
        full_name = by_id[p["id"]]
        p["nights"] = [{"date": d, **{k: hist[d]["players"][full_name][k] for k in ("tier", "parse", "kind", "world", "boss", "bossw") if k in hist[d]["players"][full_name]}}
                       for d in dates if full_name in hist[d]["players"]]
    prev_dates = [d for d in dates if d < nkey]
    prev = hist[prev_dates[-1]] if prev_dates else None

    deaths = [d for e in encs for d in e["deaths"]]
    killers = Counter(k for _, _, k in deaths)
    melee = sum(v for a, v in killers.items() if a.startswith("Melee"))
    kl = [[a, v] for a, v in killers.most_common() if not a.startswith("Melee") and v >= 2]
    if melee:
        kl.append(["Melee from bosses and adds", melee])
    kl.sort(key=lambda x: -x[1])
    early_n = sum(len(o["early"]) for o in people)
    kills = sum(e["kill"] for e in encs)
    zone_bosses = sorted({e["boss"] for e in encs})
    roles_present = [r for r in ("Damage", "Healer", "Tank") if any(o["role"] == r for o in people)]
    how = {"lead": notes.get("how_lead", "A grade rates what one night's combat log shows, against the other people in "
                                          "this raid. It is not a verdict on the person. The log sees some roles far "
                                          "better than others, so read each one with that in mind."),
           "roles": [{**role_text(r), **notes.get("role_text", {}).get(r, {})}
                     for r in roles_present]}
    if args.blend:
        # the blend replaced "parse, then points off per death" (scoring v6/v7): say what it really adds up
        how["lead"] = (f"Each tier blends three things: the parse ({BLEND['parse']:.0%}, the badge beside each tier), "
                       f"survival ({BLEND['survival']:.0%}: early deaths, damage dumped on our own raid, and avoidable "
                       f"boss damage taken above the raid's average) and preparation ({BLEND['prep']:.0%}: a battle "
                       f"elixir or flask, and food, on each pull). On top, up to {W_CURE_CAP:g} points for helping the "
                       "raid (cleansing, interrupts, battle res, Innervate and the like), and a healer loses "
                       f"{W_MISSED:g} for a debuff type their class can remove and never did. "
                       + notes.get("how_lead", "A grade rates what one night's combat log shows, not the person. The "
                                   "log sees some roles far better than others, so read each one with that in mind."))
        parse_of = {"sim": "Damage per second while alive on every pull, as a share of what a sim of the same spec in "
                           "their own gear does over the same length of fight, weighed by how much of the sim the "
                           "top players keep on that boss. That share is the parse; the tier adds "
                           "survival, preparation and helping the raid. Their world percentile is shown, not graded.",
                    "self": "The share of each pull spent casting, less overhealing above 30% (healing nobody "
                            "needed). That is the parse; the tier adds survival, preparation, cleansing, and the "
                            "missed-cure cut. Mana use and their world percentile are shown, not graded.",
                    "tank": "Damage per second while alive against a sim of the same tank spec in their own gear. "
                            "That is the parse; the tier adds survival, preparation and helping the raid (tanks get "
                            "no cleansing credit)."}
        for r, rt in zip(roles_present, how["roles"]):
            g = {o.get("graded") for o in people if o["role"] == r}
            key = "self" if "self" in g else "tank" if r == "Tank" and "sim" in g else "sim" if "sim" in g else None
            if key and "uses" not in notes.get("role_text", {}).get(r, {}):
                rt["uses"] = parse_of[key]
    data = {
        "title": args.title or notes.get("title", "Raid report card"),
        "intro": notes.get("intro", f"{night:%A %d %B}, {len(people)} raiders, read straight from the combat log. "
                           + ("Graded against each raider's own best: a sim of their spec in their own gear, with "
                              "small adjustments for early deaths and cleansing." if smode else
                              "Graded against everyone of the same spec on Warcraft Logs, with small adjustments for "
                              "early deaths and cleansing." if wmode else "Graded on what each person put out for "
                              "their role, and how often they died when the raid still needed them.")
                           + " Everyone has something to fix, including the S."),
        "facts": notes.get("facts", [[f"{kills} / {len(encs)}", "pulls killed"],
                                     [str(len(zone_bosses)), "bosses pulled"],
                                     [str(sum(o['deaths'] for o in people)), "raider deaths"],
                                     [str(early_n), "early deaths, before the wipe was over"]])
        + ([[str(round(st.mean(wa))), "Warcraft Logs average (world percentile, kills)"]] if (
            wa := [o["world_avg"] for o in people if o.get("world_avg") is not None]) else
           [["–", "Warcraft Logs average: this night has no upload, so no world percentiles"]])
        + ([[f"{cur_avg}%", f"raid parse average (last night {prev['raid_parse']}%, {prev_dates[-1]})"]]
           if prev and prev.get("raid_parse") is not None and (cur_avg := hist[nkey]["raid_parse"]) is not None else []),
        "how": how, "players": players, "killers": notes.get("killers", kl[:10]),
        "lessons": notes.get("lessons", []), "versions": [list(v) for v in VERSIONS],
        "method": blend_method(people) if args.blend else (SIM_METHOD if smode else WORLD_METHOD if wmode else METHOD),
        "buffs": {**buffs, "note": (BUFFS_NOTE.replace("Buffs are shown here, not graded.", "Flask or battle elixir, "
                                    "and food, count for preparation in the grade; the other columns are shown, not "
                                    "graded.") if args.blend else notes.get("buffs_note", BUFFS_NOTE)),
                  "key": COLUMN_KEY},
    }
    html = (HERE / "template.html").read_text()
    html = html.replace("__STYLE__", (HERE / "style.css").read_text()).replace("__TITLE__", data["title"])
    html = html.replace("__DATA__", json.dumps(data, ensure_ascii=False).replace("</", "<\\/"))
    (site / "index.html").write_text(html)
    (out / "notes.draft.json").write_text(json.dumps({"title": data["title"], "players": draft}, indent=2,
                                                     ensure_ascii=False))
    for p in players:
        print(f"  {p['tier']}  {p['score']:5.2f}  {p['name']:22} {p['spec']} {p['cls']} ({p['role']})", file=sys.stderr)
    print(site)


def history_path(args) -> Path:
    return Path(args.history) if getattr(args, "history", None) else Path(
        os.environ.get("WRS_HISTORY") or fs.CACHE_DIR / "raids" / "history.json")


def load_history(path: Path) -> dict:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return {}


def night_record(people: list, encs: list, n_real: int) -> dict:
    """One compact record per raider for the history store, keyed by full character name."""
    rec = {}
    for o in people:
        boss, bossw = {}, {}
        for u in o["pulls"]:
            if u.get("world"):
                bossw[u["boss"]] = max(bossw.get(u["boss"], 0), int(u["world"]["pct"]))
            v = (u.get("sim") or {}).get("pct") if o.get("graded") in ("sim", "self") else None
            if v is None and o.get("graded") == "self":
                v = (u.get("potential") or {}).get("pct")
            if v is None and u.get("world"):
                v = u["world"]["pct"]
            if v is not None:
                boss[u["boss"]] = max(boss.get(u["boss"], 0), round(v))
        rec[o["full"]] = {"name": o["name"], "tier": o["tier"], "score": round(o["score"], 2), "parse": o.get("parse_pct"),
                          "kind": o.get("graded"), "world": o.get("world_avg"), "early": len(o["early"]),
                          "pulls": len(o["pulls"]), "kills": sum(1 for u in o["pulls"] if u["kill"]),
                          "survival": o.get("survival"), "prep": o.get("prep"), "sim_pct": o.get("sim_pct"),
                          "peer": (o.get("peer") or {}).get("pct"), "spec": o["spec"], "cls": o["cls"],
                          "role": o["role"], "boss": boss, "bossw": bossw, "issues": issues_of(o)}
    return rec


def raid_parse_avg(rec: dict):
    v = [r["parse"] for r in rec.values() if r.get("parse") is not None and r.get("kind") in ("sim", "self")]
    return round(sum(v) / len(v)) if v else None


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--log")
    ap.add_argument("--from-wcl", metavar="CODE", help="rebuild the night's log from a Warcraft Logs report (code or "
                    "link) someone else uploaded, then grade it")
    ap.add_argument("--wcl", help="Warcraft Logs report code or link: adds world percentiles for kills "
                                  "(needs scripts/wcl.py credentials)")
    ap.add_argument("--no-wcl", action="store_true", help="don't look the night up on Warcraft Logs")
    ap.add_argument("--peers", action="store_true",
                    help="blend in the comparison with Warcraft Logs players at a similar item level (off: the top "
                         "2,000 cut-off leaves most raiders without one)")
    ap.add_argument("--no-peers", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--no-boss-factor", dest="boss_factor", action="store_false",
                    help="grade on the raw share of the sim, not weighed by how hard each boss is (boss_factor.py)")
    ap.add_argument("--no-gear-tips", action="store_true", help="skip the trinket and weapon tips (Warcraft Logs)")
    ap.add_argument("--no-sim", action="store_true", help="don't sim ceilings; grade on world percentiles")
    ap.add_argument("--no-blend", dest="blend", action="store_false",
                    help="tier from the parse alone, not parse 55%%, survival 30%%, preparation 15%% (the default)")
    ap.add_argument("--notes", help="JSON of hand-written context and overrides (see nights/)")
    ap.add_argument("--title")
    ap.add_argument("--out")
    ap.add_argument("--history", help="history store (default $WRS_HISTORY or ~/.cache/forever-sim/raids/history.json)")
    build(ap.parse_args())


if __name__ == "__main__":
    main()
