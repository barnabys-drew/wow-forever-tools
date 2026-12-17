"""On-use trinkets: what each raider wore at each pull and how they used it.

The game writes every raider's gear into COMBATANT_INFO at each pull (19 slots: 12 and 13 are the trinkets, 15 to 17
the weapons). WoWSims' item database (db.json) says which trinkets have an on-use effect, the buff it puts on the
wearer and its cooldown. A use is a cast of that spell by the wearer (Forever turned some into debuffs on the target,
Blackhand's Breadth among them), or where the log has no cast, the buff landing on the wearer from themselves. From that: uses against the most the
cooldown allows (pressed the moment it is ready inside a pull, as checklists.Ctx.on_cooldown counts casts) and how
long into the pull the first press came. Display and card bullets only: grades never move.
"""
from __future__ import annotations

import json
import re
import statistics as st
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "scripts"))
import forever_sim as fs  # noqa: E402

SLOTS = ("head", "neck", "shoulder", "shirt", "chest", "waist", "legs", "feet", "wrist", "hands", "finger1", "finger2",
         "trinket1", "trinket2", "back", "main_hand", "off_hand", "ranged", "tabard")
TRINKETS = (12, 13)
WEAPONS = (15, 16, 17)
PRE_PULL = 3.0     # a press this close before the pull line counts for the pull
GOAL = 0.85        # share of the possible uses that passes
LATE = 20.0        # median first press later than this into a pull gets a timing note (damage dealers and tanks)
# On-use trinkets whose effect adds damage or threat, judged on being pressed at the pull and on cooldown. The item data
# has nothing that tells these from defensive or mana trinkets (Defender's Grip Stabilizer shares Eye of the Beast's
# cooldown category), so it is a list: anything else is shown, never judged. Add a trinket once its effect is checked
# on wowhead.com/forever.
OFFENSIVE = {
    "Eye of the Beast", "Blackhand's Breadth", "Adaptive Combat Assistant", "Weakness Analyzer", "Sanctified Orb",
    "Kiss of the Spider", "Earthstrike", "Jom Gabbar", "Badge of the Swarmguard", "Zandalarian Hero Medallion",
    "Zandalarian Hero Badge", "Talisman of Ephemeral Power", "Mind Quickening Gem", "Devilsaur Eye",
    "Diamond Flask", "Rune of the Guard Captain", "Royal Seal of Eldre'Thalas", "Renataki's Charm of Beasts",
    "The Restrained Essence of Sapphiron", "Slayer's Crest", "Arcanite Dragonling",
}
# one gear entry: (item id, item level, (enchants), (gems), (bonus ids))
GEAR_ITEM = re.compile(r"\((\d+),(\d+),\(([\d,]*)\),\([^()]*\),\([^()]*\)\)")


def gear(line: str) -> list[tuple[int, int, int]]:
    """[(item id, first enchant, item level)] for the 19 slots of a COMBATANT_INFO line (0 = empty)."""
    return [(int(i), int(e.split(",")[0] or 0), int(il)) for i, il, e in GEAR_ITEM.findall(line)]


_DB: dict | None = None


def items() -> dict:
    global _DB
    if _DB is None:
        try:
            _DB = {i["id"]: i for i in json.loads((fs.tools_dir() / "db.json").read_text())["items"]}
        except (OSError, ValueError, KeyError):
            _DB = {}
    return _DB


def on_use(item_id: int) -> dict | None:
    """{"name", "buff", "cd", "dur"} for a trinket with an on-use effect that buffs the wearer, else None."""
    it = items().get(item_id)
    for e in (it or {}).get("itemEffects") or []:
        if e.get("onUse") and e.get("buffName") and e["onUse"].get("cooldownMs"):
            return {"name": it["name"], "buff": re.sub(r"\s*\(\d+\)$", "", e["buffName"]),
                    "cd": e["onUse"]["cooldownMs"] / 1000, "dur": (e.get("effectDurationMs") or 0) / 1000}
    return None


def buff_names() -> set[str]:
    """Every on-use trinket spell, for checklists.WATCH_AURAS and WATCH_CASTS (the tracker keeps only what it is told
    to)."""
    out = set()
    for iid, it in items().items():
        if it.get("type") == 12:
            u = on_use(iid)
            if u:
                out.add(u["buff"])
    return out


def worn(o: dict, real: list) -> dict[int, int]:
    """{trinket id: pulls worn} over the raider's own pulls."""
    out: dict[int, int] = {}
    for e in real:
        g = (e.get("gear") or {}).get(o["guid"])
        if g and len(g) > max(TRINKETS):
            for k in TRINKETS:
                if g[k][0]:
                    out[g[k][0]] = out.get(g[k][0], 0) + 1
    return out


def usage(c, buff: str, cd: float) -> dict:
    """Uses of an on-use buff on the raider (their own presses) inside their pulls, against the most the cooldown
    allows, and the first press of each pull in seconds from the pull line."""
    times = sorted(c.tr.casts.get((c.g, buff), [])) or \
        sorted(t for t, ev, src, _ in c.tr.auras.get((c.g, buff), []) if ev == "SPELL_AURA_APPLIED" and src == c.g)
    first = c.wins[0][0] if c.wins else 0
    ready = max([t + cd for t in times if t < first - PRE_PULL], default=-1e18)
    possible = used = 0
    firsts = []
    for a, b, _, _ in c.wins:
        t = max(a, ready)
        while t <= b - 3:
            possible += 1
            ready = t + cd
            t = ready
        mine = [t for t in times if a - PRE_PULL <= t <= b]
        used += len(mine)
        if mine:
            firsts.append(max(0.0, mine[0] - a))
    return {"used": used, "possible": max(possible, used), "first": st.median(firsts) if firsts else None,
            "pulls_used": len(firsts), "pulls": len(c.wins)}


def rows(c, o: dict, real: list) -> list[dict]:
    """Checklist rows (checklists.R shape) for each on-use trinket the raider wore on at least half their pulls."""
    import checklists as ck
    if not c.wins:
        return []
    out = []
    n = len([e for e in real if o["guid"] in e["P"]]) or 1
    for iid, k in sorted(worn(o, real).items(), key=lambda kv: -kv[1]):
        u = on_use(iid)
        if not u or k * 2 < n:
            continue
        r = usage(c, u["buff"], u["cd"])
        x = r["used"] / r["possible"] if r["possible"] else 1.0
        cd = f"{u['cd'] / 60:g} min" if u["cd"] >= 60 else f"{u['cd']:g} s"
        when = "" if r["first"] is None else f"; first press {r['first']:.0f} s into the pull (median)"
        late = r["first"] is not None and r["first"] > LATE
        if o["role"] == "Healer" or u["name"] not in OFFENSIVE:
            # mana, healing and defensive trinkets are pressed when the raid, the mana bar or the tank needs them:
            # shown, never judged
            out.append(ck.R(f"{u['name']} (on-use trinket)", f"{r['used']} of {r['possible']} possible{when}",
                            "information: pressed when needed", None, "from the log and the item's cooldown"))
            continue
        ok = x >= GOAL and not late
        fix = None
        if x < GOAL:
            fix = (f"{u['name']} used {r['used']} of {r['possible']} possible times: press it at the pull, and again "
                   f"each time it is ready ({cd} cooldown)")
        elif late:
            fix = (f"{u['name']} pressed {r['first']:.0f} s into the pull on average: press it at the pull, so it "
                   f"comes back sooner and covers the opening burst")
        out.append(ck.R(f"{u['name']} (on-use trinket)", f"{r['used']} of {r['possible']} possible{when}",
                        f"{GOAL * 100:.0f}% or more of the uses its {cd} cooldown allows, first press within "
                        f"{LATE:.0f} s", ok, "from the log and the item's cooldown",
                        good=f"{u['name']} used {r['used']} of {r['possible']} possible times", fix=fix))
    return out
