"""Read a WoW combat log (WoWCombatLog*.txt) and break down one rogue's fights.

Written before a real WoW Forever log was available, against the Classic-family format:
    12/8/2026 20:15:32.1234  SPELL_CAST_SUCCESS,Player-...,"Name",0x511,0x0,Creature-...,"Mob",0x10a48,0x0,1752,"Hemorrhage",0x1,...
Older clients write "12/8 20:15:32.123". With Advanced Combat Logging a block of unit info (GUIDs, health, power,
position, facing, level) sits between the spell fields and the damage fields; it is found by its shape, not a fixed
length. Anything the parser does not understand is counted and reported rather than guessed at.
"""

from __future__ import annotations

import csv
import datetime as dt
import re
from collections import Counter, defaultdict
from pathlib import Path

TS = re.compile(r"^(\d{1,2})/(\d{1,2})(?:/(\d{4}))?\s+(\d{1,2}):(\d{2}):(\d{2})\.(\d+)(?:[-+]\d+)?\s\s?(.*)$")
DAMAGE = ("SWING_DAMAGE", "SPELL_DAMAGE", "SPELL_PERIODIC_DAMAGE", "RANGE_DAMAGE", "DAMAGE_SHIELD")
WATCH_TARGET = ["Garrote", "Rupture", "Hemorrhage", "Death Mark"]
WATCH_SELF = ["Slice and Dice"]
FIGHT_GAP = 6.0  # seconds without the player dealing damage that end a fight


def _num(s: str) -> bool:
    return bool(re.fullmatch(r"-?\d+", s))


def _float(s: str) -> bool:
    return bool(re.fullmatch(r"-?\d+\.\d+", s))


def parse_line(line: str, year: int):
    m = TS.match(line.rstrip("\r\n"))
    if not m:
        return None
    mo, d, y, h, mi, s, frac, rest = m.groups()
    t = dt.datetime(int(y) if y else year, int(mo), int(d), int(h), int(mi), int(s),
                    int(frac.ljust(6, "0")[:6])).timestamp()
    fields = next(csv.reader([rest]))
    return t, fields


def damage_amount(ev: str, f: list[str]) -> int | None:
    """The amount of a damage event, wherever the advanced block put it."""
    start = 9 if ev.startswith("SWING") else 12  # after the base fields, and the spell fields for SPELL_/RANGE_
    if start >= len(f):
        return None
    if _num(f[start]) and not (start + 1 < len(f) and f[start + 1].startswith(("Player-", "Creature-", "0000"))):
        return int(f[start])
    # Advanced logging: the block ends "..., x, y, uiMapID, facing, level", and the amount follows it.
    for k in range(start + 10, min(start + 26, len(f) - 1)):
        if _float(f[k - 2]) and _num(f[k - 1]) and _num(f[k]):
            return int(f[k])
    return None


def friendly(flags: str) -> bool:
    """A unit friendly to the player (reaction bit 0x10), e.g. a raid member."""
    try:
        return bool(int(flags, 16) & 0x10)
    except ValueError:
        return False


def norm(name: str) -> str:
    """'Jane-Doe-PvP-US' and 'Jane Doe' both -> 'janedoe' (Forever names carry ruleset and region)."""
    parts = [p for p in re.split(r"[\s-]+", name) if p]
    return re.sub(r"[^a-z]", "", "".join(parts[:2]).lower())


class Fight:
    def __init__(self):
        self.start = self.end = None
        self.damage = Counter()        # ability -> damage
        self.casts = Counter()         # ability -> casts
        self.cast_times = defaultdict(list)
        self.target_damage = Counter() # target guid -> damage
        self.target_names = {}
        self.auras = defaultdict(list) # (guid or 'self', aura) -> [(t, 'on'|'off')]
        self.boss = None
        self.immune = Counter()       # ability -> IMMUNE misses

    @property
    def length(self):
        return max(1e-6, (self.end or 0) - (self.start or 0))

    @property
    def total(self):
        return sum(self.damage.values())


def read_fights(path: Path, player: str | None, tail_bytes: int = 64 << 20):
    size = path.stat().st_size
    year = dt.date.fromtimestamp(path.stat().st_mtime).year
    with open(path, "rb") as fh:
        if size > tail_bytes:
            fh.seek(size - tail_bytes)
            fh.readline()
        raw = fh.read().decode("utf-8", "replace").splitlines()

    events = []
    unknown = 0
    for line in raw:
        p = parse_line(line, year)
        if p:
            events.append(p)
        elif line.strip():
            unknown += 1

    # Who is the player: the named character if it appears, else the player who cast the most rogue spells.
    rogue_spells = {"Hemorrhage", "Garrote", "Rupture", "Slice and Dice", "Death Mark", "Ghostly Strike", "Shank",
                    "Mutilate", "Sinister Strike", "Backstab", "Eviscerate"}
    by_guid, names = Counter(), {}
    for _, f in events:
        if len(f) > 10 and f[0] == "SPELL_CAST_SUCCESS" and f[1].startswith("Player-") and f[10] in rogue_spells:
            by_guid[f[1]] += 1
            names[f[1]] = f[2]
    if not by_guid:
        return None, [], unknown
    guid = None
    if player:
        want = norm(player)
        guid = next((g for g in by_guid if norm(names[g]) == want), None)
    guid = guid or by_guid.most_common(1)[0][0]

    fights, cur, last_hit, boss = [], None, None, None
    for t, f in events:
        ev = f[0]
        if ev == "ENCOUNTER_START" and len(f) > 2:
            boss = f[2]
        elif ev == "ENCOUNTER_END":
            boss = None
        if len(f) < 9:
            continue
        src, dst = f[1], f[5]
        mine = src == guid
        if mine and ev in DAMAGE and friendly(f[7]):
            continue  # Well of Sorrow's Power Overwhelming makes you hit your own raid: that is not your damage
        if mine and ev in DAMAGE:
            amt = damage_amount(ev, f)
            if amt is None:
                unknown += 1
                continue
            if cur is None or (last_hit is not None and t - last_hit > FIGHT_GAP):
                cur = Fight()
                cur.start = t
                cur.boss = boss
                fights.append(cur)
            cur.end = last_hit = t
            ability = "Melee" if ev.startswith("SWING") else f[10]
            cur.damage[ability] += amt
            cur.target_damage[dst] += amt
            cur.target_names[dst] = f[6]
        opener = mine and ev in ("SPELL_CAST_SUCCESS", "SPELL_AURA_APPLIED") and dst.startswith(("Creature-", "Vehicle-"))
        if opener and (cur is None or (last_hit is not None and t - last_hit > FIGHT_GAP)):
            cur = Fight()  # a fight also starts at the first ability on an enemy, so stealth openers count
            cur.start = cur.end = last_hit = t
            cur.boss = boss
            fights.append(cur)
        if cur is None or (last_hit is not None and t - last_hit > FIGHT_GAP):
            continue
        if mine and ev in ("SPELL_MISSED", "SPELL_PERIODIC_MISSED") and "IMMUNE" in f[12:]:
            cur.immune[f[10]] += 1
        if mine and ev == "SPELL_CAST_SUCCESS":
            cur.casts[f[10]] += 1
            cur.cast_times[f[10]].append(t)
        if mine and ev in ("SPELL_AURA_APPLIED", "SPELL_AURA_REFRESH", "SPELL_AURA_REMOVED") and len(f) > 10:
            aura = f[10]
            state = "off" if ev == "SPELL_AURA_REMOVED" else "on"
            if aura in WATCH_SELF and dst == guid:
                cur.auras[("self", aura)].append((t, state))
            elif aura in WATCH_TARGET:
                cur.auras[(dst, aura)].append((t, state))
    return names.get(guid, guid), fights, unknown


def uptime(marks: list, start: float, end: float) -> float:
    up, on_since = 0.0, None
    for t, state in sorted(marks):
        if state == "on" and on_since is None:
            on_since = max(t, start)
        elif state == "off" and on_since is not None:
            up += max(0.0, min(t, end) - on_since)
            on_since = None
    if on_since is not None:
        up += max(0.0, end - on_since)
    return up / max(1e-6, end - start)


def summarize(fight: Fight) -> dict:
    main = fight.target_damage.most_common(1)[0][0] if fight.target_damage else None
    ups = {}
    for aura in WATCH_TARGET:
        ups[aura] = uptime(fight.auras.get((main, aura), []), fight.start, fight.end)
    for aura in WATCH_SELF:
        ups[aura] = uptime(fight.auras.get(("self", aura), []), fight.start, fight.end)
    # Ghostly Strike -> Garrote: the delay to the next Garrote within 8 s.
    gs, ga = fight.cast_times.get("Ghostly Strike", []), fight.cast_times.get("Garrote", [])
    delays = [min((g - s for g in ga if 0 <= g - s <= 8), default=None) for s in gs]
    followed = [d for d in delays if d is not None]
    # Idle: time between casts beyond a 1.5 s allowance (global cooldown plus reaction).
    times = sorted(t for v in fight.cast_times.values() for t in v)
    idle = sum(max(0.0, b - a - 1.5) for a, b in zip([fight.start] + times, times + [fight.end]))
    return {
        "length": fight.length, "dps": fight.total / fight.length, "total": fight.total,
        "target": fight.target_names.get(main, "?"), "targets": len(fight.target_damage), "boss": fight.boss,
        "damage": fight.damage, "casts": fight.casts, "uptimes": ups,
        "ghostly": len(gs), "ghostly_followed": len(followed),
        "ghostly_delay": sum(followed) / len(followed) if followed else None,
        "idle": idle,
        "immune": fight.immune,
    }
