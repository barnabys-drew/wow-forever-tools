"""How much of a Patchwerk sim each boss lets a top player reach (design decision, 2026-12-17).

The sim is one boss standing still: movement, adds and mechanics cost real damage the sim never loses, and they cost
more on some bosses than others. So a share of the sim ceiling on Old Gloomlurker and the same share on Bandalar are
not the same night's work. This measures the cost per boss and spec from the best players:

- The top kills of the spec on the boss come from Warcraft Logs' first rankings page (gear_tips.top_gear, which keeps
  every slot's item and enchant, cached a week). Only page 1 is read, so the 2,000-kill limit that sank "players like
  you" (peers.py) never comes up.
- Each of the top TOP_N is simmed in their own gear from that kill (the spec's preset talents: Warcraft Logs' talent
  ids do not map to the sim's; the preset rotation, full buffs and consumables, one boss) for their own kill length.
  Their real damage per second over the sim's is what that boss let them keep.
- Top players beat their own sim on most bosses (world buffs, adds and cleave the one-boss sim lacks; 12-16 Hyjal:
  Fury 1.11 on Gharalis to 1.68 on Bandalar), so the raw figure would measure everyone against the best, which is a
  harder standard, not a fairer one. Only the shape is used: a boss's factor is the top players' median share there
  over the median of those medians across the night's bosses for the same spec (at least MIN_BOSSES of them). Above
  1 the boss gives more than usual (adds to cleave); below 1 it takes more (movement, mechanics).
- A raider's pull counts as their share of their own sim (uncapped) over that factor, at most 100. The night's
  overall level stays where it was; what moves is which bosses count for more.

Kills only: Warcraft Logs ranks kills, and a wipe may end before the part of the fight the factor measures, so a
wipe keeps its raw share (as does a boss and spec without a factor). Cached in raids/boss-factors.json (each boss's top-player shares); delete an entry to recompute it.
"""
from __future__ import annotations

import json
import statistics as st
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "scripts"))
import forever_sim as fs  # noqa: E402
import spec_sim  # noqa: E402
import gear_tips  # noqa: E402

TOP_N = 10          # top kills simmed per boss and spec
MIN_SIMS = 5        # sims that must succeed before a boss is measured
MIN_BOSSES = 4      # bosses measured for a spec before its factors are used
ITER = 1000
CACHE = fs.CACHE_DIR / "raids" / "boss-factors.json"
VERSION = "v1"      # bump when how a factor is measured changes
# Warcraft Logs gear order -> Armory slot names the sim builder reads (3 shirt and 18 tabard are left out)
WCL_SLOT = {0: "HEAD", 1: "NECK", 2: "SHOULDER", 4: "CHEST", 5: "WAIST", 6: "LEGS", 7: "FEET", 8: "WRIST",
            9: "HANDS", 10: "FINGER_1", 11: "FINGER_2", 12: "TRINKET_1", 13: "TRINKET_2", 14: "BACK",
            15: "MAIN_HAND", 16: "OFF_HAND", 17: "RANGED"}


def _cache() -> dict:
    return json.loads(CACHE.read_text()) if CACHE.exists() else {}


def _ch(t: dict) -> dict:
    items = [{"slot": WCL_SLOT[k], "id": iid, **({"enchant": ench} if ench else {})}
             for k, (iid, ench) in t["all"].items() if k in WCL_SLOT]
    return {"name": t["name"], "items": items, "talents": [], "race": None}


def _share(t: dict, cls: str, spec: str) -> float | None:
    try:
        r = spec_sim.ceiling_detail(t["name"], cls, spec, t["seconds"], ITER, ch=_ch(t))
        return t["amount"] / r["dps"] if r["dps"] else None
    except Exception as x:  # noqa: BLE001 - an item the sim lacks drops one player, not the boss
        print(f"warning: boss factor sim for {t['name']} ({spec} {cls}) failed ({str(x)[-100:]})", file=sys.stderr)
        return None


def factor(eid: int, cls: str, spec: str) -> float | None:
    """The top players' median share of their own sim on a boss for a spec, or None when it cannot be measured."""
    cache = _cache()
    key = f"{VERSION}|{eid}|{cls}|{spec}"
    if key not in cache:
        try:
            top = [t for t in gear_tips.top_gear(eid, cls, spec) if t.get("all")][:TOP_N]
        except Exception as x:  # noqa: BLE001 - refused or offline: no factor this build, try again next build
            print(f"warning: no top players for boss {eid} {spec} {cls} ({str(x)[-100:]})", file=sys.stderr)
            return None
        with ThreadPoolExecutor(2) as ex:  # each sim already uses every core
            shares = [s for s in ex.map(lambda t: _share(t, cls, spec), top) if s]
        cache = _cache()   # another thread of the build may have written meanwhile
        cache[key] = {"shares": [round(s, 3) for s in shares]}
        CACHE.parent.mkdir(parents=True, exist_ok=True)
        CACHE.write_text(json.dumps(cache, indent=0))
    sh = cache[key]["shares"]
    return st.median(sh) if len(sh) >= MIN_SIMS else None


def apply(people: list[dict], real: list[dict]) -> dict:
    """u["sim"]["boss_f"] and ["adj"] on every simmed pull whose spec has factors; returns {(cls, spec): {eid: f}}."""
    eids = sorted({e["eid"] for e in real if e.get("eid")})
    out = {}
    for cs in sorted({(o["cls"], o["spec"]) for o in people if any(u.get("sim") for u in o["pulls"])}):
        m = {e: f for e in eids if (f := factor(e, *cs))}
        if len(m) < MIN_BOSSES:
            continue
        mid = st.median(m.values())
        out[cs] = {e: round(f / mid, 3) for e, f in m.items()}
    for o in people:
        fs_ = out.get((o["cls"], o["spec"]))
        for u in o["pulls"]:
            sim, e = u.get("sim"), real[u["i"]]
            # kills only: the factor is measured on kills, and a wipe may end before what it measures (12-12: Well
            # of Sorrow's top kills beat the sim 1.3x, which dragged down every raider's wipes there)
            if sim and fs_ and e.get("kill") and e.get("eid") in fs_:
                sim["boss_f"] = fs_[e["eid"]]
                sim["adj"] = round(min(100.0, sim["pct"] / sim["boss_f"]), 1)
    return out


if __name__ == "__main__":
    # boss_factor.py EID Class "Spec": measure one and print it
    print(factor(int(sys.argv[1]), sys.argv[2], sys.argv[3]))
