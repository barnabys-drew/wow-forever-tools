#!/usr/bin/env python3
"""Our own best-in-slot list for every damage spec in the raid, found by simming, not copied from WoWSims' presets.

    bis_sim.py                      every spec in SPECS (one JSON per spec in ~/.cache/forever-sim/bis/)
    bis_sim.py "Mage Fire" ...      only those
    bis_sim.py --list               the specs and whose gear each starts from

How a list is made (one spec):
1. Start from a raider's real Armory gear (the raider who played the spec most), on the spec's preset talents,
   rotation, consumables and raid buffs, against a level 63 boss for a 180 s fight. The boss has no creature type,
   so slayer gear ("+AP against Undead") counts for nothing in the list; such items are listed apart.
2. Stat weights: DPS per point of each stat, from one sim per stat on the current gear.
3. Candidates: every item live in the current phase (config.toml `phase`), rare or better, item level 55+, that the
   class can wear (armor type, weapon skills, class-only items). Per slot the best few by weights are simmed, plus
   every item with a proc or use effect near the top (weights cannot value those), plus every weapon a melee or
   hunter spec can hold (weights value a weapon's own damage poorly).
4. Slot by slot, each candidate is simmed in place of what is worn and the best one is kept (coordinate ascent).
   Weapons are a setup of their own: the best two-hander against the best main hand + off hand pair. Rings and
   trinkets fill both slots with two different items. Armor sets: each set's best 2, 3, ... pieces are tried together, so
   a set bonus that no single piece shows is still found.
5. Repeat 2-4 until a pass changes nothing (at most --passes). The final pass's numbers are each slot's
   alternatives: what the next-best items cost against the BIS item, with everything else BIS.

Healers and tanks are not here: the sim has no model of how much healing a raid needs, and a tank's gear is
chosen for survival, which the sim does not score.
"""
from __future__ import annotations

import argparse
import copy
import datetime as dt
import json
import re
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "scripts"))
import forever_sim as fs  # noqa: E402
import loot_scan as ls  # noqa: E402
import spec_sim as ss  # noqa: E402

OUT_DIR = fs.CACHE_DIR / "bis"
SECONDS = 180
ITER = 1000          # per candidate sim
FINAL_ITER = 4000    # the BIS set's own number
WORKERS = 14

# (class, spec as the raid report names it): the raid's damage specs. Each list starts from the gear of whoever played
# the spec on the most raid nights (raids/history.json, written by the raid report), so no names live in this file.
SPECS = [("Mage", "Fire"), ("Mage", "Arcane"), ("Paladin", "Retribution"), ("Shaman", "Enhancement"),
         ("Druid", "Balance"), ("Druid", "Feral"), ("Hunter", "Marksmanship"), ("Warrior", "Fury"),
         ("Warlock", "Affliction"), ("Priest", "Shadow"), ("Rogue", "Subtlety Death Mark"), ("Rogue", "Combat")]
HISTORY = fs.CACHE_DIR / "raids" / "history.json"


def regulars() -> dict[tuple[str, str], str]:
    """(class, spec) -> the raider who played it on the most nights; ties go to the latest night."""
    nights: dict[tuple[str, str], dict[str, list]] = {}
    for date, night in sorted(json.loads(HISTORY.read_text()).items()):
        for p in night.get("players", {}).values():
            n = nights.setdefault((p.get("cls"), p.get("spec")), {}).setdefault(p["name"], [0, ""])
            n[0] += 1
            n[1] = date
    return {k: max(v, key=lambda name: tuple(v[name])) for k, v in nights.items()}


CLASS_ID = {"Warrior": 1, "Paladin": 2, "Hunter": 3, "Rogue": 4, "Priest": 5, "Shaman": 7, "Mage": 8,
            "Warlock": 9, "Druid": 11}
ARMOR_MAX = {"Warrior": 4, "Paladin": 4, "Hunter": 3, "Shaman": 3, "Rogue": 2, "Druid": 2, "Priest": 1,
             "Mage": 1, "Warlock": 1}
AXE, DAGGER, FIST, MACE, OFFHAND, POLEARM, SHIELD, STAFF, SWORD = 1, 2, 3, 4, 5, 6, 7, 8, 9
BOW, XBOW, GUN, THROWN, WAND, IDOL, LIBRAM, TOTEM = 1, 2, 3, 4, 5, 6, 7, 8
# weapon skills at 60 (Forever lets rogues use one-hand axes): one-hand types, two-hand types, ranged types
WEAPONS = {
    "Warrior": ({AXE, DAGGER, FIST, MACE, SWORD, SHIELD}, {AXE, MACE, SWORD, POLEARM, STAFF}, {BOW, XBOW, GUN, THROWN}),
    "Paladin": ({AXE, MACE, SWORD, SHIELD}, {AXE, MACE, SWORD, POLEARM}, {LIBRAM}),
    "Hunter": ({AXE, DAGGER, FIST, SWORD}, {AXE, SWORD, POLEARM, STAFF}, {BOW, XBOW, GUN}),
    "Rogue": ({AXE, DAGGER, FIST, MACE, SWORD}, set(), {BOW, XBOW, GUN, THROWN}),
    "Priest": ({DAGGER, MACE, OFFHAND}, {STAFF}, {WAND}),
    "Shaman": ({AXE, DAGGER, FIST, MACE, SHIELD, OFFHAND}, {AXE, MACE, STAFF}, {TOTEM}),
    "Mage": ({DAGGER, SWORD, OFFHAND}, {STAFF}, {WAND}),
    "Warlock": ({DAGGER, SWORD, OFFHAND}, {STAFF}, {WAND}),
    "Druid": ({DAGGER, FIST, MACE, OFFHAND}, {MACE, STAFF, POLEARM}, {IDOL}),
}
DUAL_WIELD = {"Warrior", "Rogue", "Hunter"}
MELEE = {("Warrior", "Fury"), ("Paladin", "Retribution"), ("Shaman", "Enhancement"), ("Druid", "Feral"),
         ("Rogue", "Subtlety Death Mark"), ("Rogue", "Combat"), ("Hunter", "Marksmanship")}
# stat index (proto Stat) -> (siml bonus_stats name, probe size)
PROBES = {0: ("strength", 40), 1: ("agility", 40), 3: ("intellect", 40), 5: ("spell_damage", 40),
          6: ("arcane_damage", 40), 7: ("fire_damage", 40), 8: ("frost_damage", 40), 10: ("nature_damage", 40),
          11: ("shadow_damage", 40), 13: ("spirit", 40), 14: ("attack_power", 80), 15: ("ranged_attack_power", 80),
          16: ("feral_attack_power", 80), 17: ("hit_rating", 20), 18: ("crit_rating", 28), 19: ("haste_rating", 20),
          31: ("mp5", 20)}
CASTER_STATS = (3, 5, 6, 7, 8, 10, 11, 13, 17, 18, 19, 31)
PHYS_STATS = (0, 1, 14, 15, 16, 17, 18, 19)
SLOT_TYPE = {"HEAD": 1, "NECK": 2, "SHOULDER": 3, "BACK": 4, "CHEST": 5, "WRIST": 6, "HANDS": 7, "WAIST": 8,
             "LEGS": 9, "FEET": 10, "FINGER_1": 11, "FINGER_2": 11, "TRINKET_1": 12, "TRINKET_2": 12, "RANGED": 14}
ARMOR_SLOTS = ["HEAD", "NECK", "SHOULDER", "BACK", "CHEST", "WRIST", "HANDS", "WAIST", "LEGS", "FEET", "RANGED"]
PAIRS = [("FINGER_1", "FINGER_2"), ("TRINKET_1", "TRINKET_2")]
PER_SLOT = 7         # best-by-weights candidates simmed per slot
FX_PER_SLOT = 6      # plus this many with procs / use effects
MIN_ILVL = 55
EPS = 0.15           # % DPS a swap must win by (sim noise at 1000 iterations is about 0.1 %)


def log(*a):
    print(*a, file=sys.stderr, flush=True)


class Spec:
    def __init__(self, cls: str, spec: str, who: str, data: fs.Data, db: dict, phase: int):
        self.cls, self.spec, self.who, self.data, self.db, self.phase = cls, spec, who, data, db, phase
        slug = "-".join(who.replace("-", " ").split()[:2]).lower()
        ch = fs.fetch_armory_page("us", slug)
        if not ch:
            raise RuntimeError(f"no Armory data for {who}")
        self.race = ch.get("race")
        self.start = {i["slot"]: {"id": i["id"], **({"enchant": i["enchant"]} if i.get("enchant") else {})}
                      for i in ch["items"] if i["slot"] in fs.SLOTS}
        self.ch = ch
        self.enchants = {s: e.get("enchant") for s, e in self.start.items() if e.get("enchant")}
        self.wd = fs.CACHE_DIR / "runs" / "bis" / re.sub(r"\W+", "-", f"{cls}-{spec}".lower())
        self.wd.mkdir(parents=True, exist_ok=True)
        self.n_sims = 0
        self._lock = threading.Lock()
        self.cache: dict[tuple, float] = {}
        self.melee = (cls, spec) in MELEE
        self.stats = PHYS_STATS if self.melee else CASTER_STATS
        self.freeze = False  # True: measure every candidate against the gear, change nothing (the alternatives)

    # ------------------------------------------------------------ sim

    def siml(self, gear: dict, iterations: int, bonus: str | None = None) -> str:
        items = [{"slot": s, **g} for s, g in gear.items() if g]
        ch = {**self.ch, "items": items}
        if self.cls == "Rogue":
            if "OFF_HAND" not in gear or not gear["OFF_HAND"]:
                raise ValueError("a rogue needs two weapons")
            s = ss.rogue_siml(self.data, ch, self.spec, SECONDS, iterations)
        else:
            s = ss.build(self.data, ch, self.cls, self.spec, SECONDS, iterations)
        s = re.sub(r"(?m)^\s*mob_type=\w+,\n", "", s)  # a boss of no creature type: slayer stats count for nothing
        if bonus:  # inside the gear section, which is not always the last one (the rogue setup ends with others)
            i = s.index("\ngear:\n") + len("\ngear:\n")
            j = s.find("\n\n", i)
            j = len(s.rstrip("\n")) if j < 0 else j
            s = s[:j] + f"\n  bonus_stats(stats({bonus}))" + s[j:]
        return s

    def dps(self, gear: dict, iterations: int = ITER, bonus: str | None = None) -> float:
        key = (tuple(sorted((s, g["id"], g.get("enchant")) for s, g in gear.items() if g)), iterations, bonus)
        with self._lock:
            if key in self.cache:
                return self.cache[key]
            self.n_sims += 1
            tag = f"s{self.n_sims}"
        v = fs.run_sim(self.data, self.siml(gear, iterations, bonus), self.wd, tag)
        for p in self.wd.glob(f"{tag}.*"):
            p.unlink(missing_ok=True)
        with self._lock:
            self.cache[key] = v
        return v

    def many(self, gears: list[dict], iterations: int = ITER) -> list[float | None]:
        def one(g):
            try:
                return self.dps(g, iterations)
            except Exception as e:  # an item the sim refuses (no such item in its data): skipped, not fatal
                log(f"    skip: {str(e)[:160]}")
                return None
        with ThreadPoolExecutor(WORKERS) as ex:
            return list(ex.map(one, gears))

    # ------------------------------------------------------------ items

    def stats_of(self, it: dict) -> dict[int, float]:
        so = it.get("scalingOptions", {}).get("0", {})
        return {int(k): v for k, v in (so.get("stats") or {}).items()}

    def usable(self, it: dict) -> bool:
        if (it.get("phase") or 1) > self.phase or (it.get("quality") or 0) < 3:
            return False
        if (it.get("scalingOptions", {}).get("0", {}).get("ilvl") or 0) < MIN_ILVL:
            return False
        al = it.get("classAllowlist")
        if al and CLASS_ID[self.cls] not in al:
            return False
        if it["id"] not in self.data.item_name and it["id"] not in self.data.patched:
            return False  # the sim's own name list lacks it: gear_row would write raw JSON the sim may refuse
        t = it.get("type")
        one, two, rng = WEAPONS[self.cls]
        if t == 13:
            wt, ht = it.get("weaponType"), it.get("handType")
            return wt in (two if ht == 4 else one)
        if t == 14:
            return it.get("rangedWeaponType") in rng
        if t in (1, 3, 5, 6, 7, 8, 9, 10):
            return (it.get("armorType") or 0) <= ARMOR_MAX[self.cls]
        return t in (2, 4, 11, 12)

    def score(self, it: dict, w: dict) -> float:
        return sum(v * w.get(k, 0) for k, v in self.stats_of(it).items())

    def weights(self, gear: dict) -> dict[int, float]:
        base = self.dps(gear, ITER * 2)
        jobs = [(k, PROBES[k]) for k in self.stats]
        with ThreadPoolExecutor(WORKERS) as ex:
            got = list(ex.map(lambda kv: self.dps(gear, ITER * 2, f"{kv[1][0]}={kv[1][1]}"), jobs))
        w = {k: (v - base) / size for (k, (_, size)), v in zip(jobs, got)}
        if self.melee:
            w[16] = 0  # feral AP is on a druid weapon only; let the sim judge it
        return w

    def pool(self) -> dict[str, list[dict]]:
        """Usable items by gear group: each armor type slot, MH (1H and main-hand only), OH, TWO (two-handers)."""
        out: dict[str, list[dict]] = {}
        for it in self.db["items"]:
            it = self.data.items.get(it["id"], it)
            if not self.usable(it):
                continue
            t = it.get("type")
            if t == 13:
                ht, wt = it.get("handType"), it.get("weaponType")
                if ht == 4:
                    out.setdefault("TWO", []).append(it)
                    continue
                if ht in (1, 2):
                    out.setdefault("MH", []).append(it)
                if ht == 3 or (ht == 2 and self.cls in DUAL_WIELD):
                    out.setdefault("OH", []).append(it)
            else:
                out.setdefault({11: "FINGER", 12: "TRINKET"}.get(t, next(s for s, x in SLOT_TYPE.items() if x == t)),
                               []).append(it)
        return out

    def shortlist(self, items: list[dict], w: dict, worn: list[int], weapons: bool) -> list[int]:
        if weapons and self.melee:
            return [it["id"] for it in items]  # every weapon: weights value weapon damage poorly
        ranked = sorted(items, key=lambda it: -self.score(it, w))
        pick = [it["id"] for it in ranked[:PER_SLOT]]
        pick += [it["id"] for it in ranked[:60] if it.get("itemEffects")][:FX_PER_SLOT]
        return [i for i in dict.fromkeys(pick) if i not in worn]

    def with_item(self, gear: dict, slot: str, iid: int | None) -> dict:
        g = dict(gear)
        if iid is None:
            g.pop(slot, None)
            return g
        it = self.data.items[iid]
        ench = self.enchants.get(slot) if slot not in ("NECK", "FINGER_1", "FINGER_2", "TRINKET_1", "TRINKET_2") \
            else None
        if slot == "OFF_HAND" and it.get("weaponType") in (OFFHAND,):
            ench = None
        if slot == "MAIN_HAND" and it.get("handType") == 4:
            ench = self.enchants.get("TWO_HAND") or self.enchants.get("MAIN_HAND")
            g.pop("OFF_HAND", None)
        g[slot] = {"id": iid, **({"enchant": ench} if ench else {})}
        return g

    # ------------------------------------------------------------ search

    def best_in_slot(self, gear: dict, slot: str, cands: list[int], record: dict) -> dict:
        """Sim every candidate in that slot; keep the best if it wins by EPS. record[slot] gets every result."""
        base = self.dps(gear)
        gears = [self.with_item(gear, slot, i) for i in cands]
        got = self.many(gears)
        res = [(v, i) for v, i in zip(got, cands) if v is not None]
        record[slot] = {"base": base, "worn": gear.get(slot, {}).get("id"), "alts": sorted(res, reverse=True)}
        if res and not self.freeze:
            v, i = max(res)
            if v > base * (1 + EPS / 100):
                log(f"    {slot:<10} {self.name(gear.get(slot))} -> {self.data.items[i]['name']} "
                    f"({v - base:+.1f} DPS)")
                return self.with_item(gear, slot, i)
        return gear

    def best_pair(self, gear: dict, slots: tuple[str, str], cands: list[int], record: dict) -> dict:
        a, b = slots
        for _ in range(2):
            for sl, other in ((a, b), (b, a)):
                oid = gear.get(other, {}).get("id")
                ok = [i for i in cands if i != oid]  # two of one ring or trinket: not a list anyone can loot
                gear = self.best_in_slot(gear, sl, ok, record)
        return gear

    def weapons(self, gear: dict, pool: dict, w: dict, record: dict) -> dict:
        """Best two-hander vs best main hand + off hand; keeps whichever setup sims higher."""
        mh_now = self.data.items.get(gear.get("MAIN_HAND", {}).get("id"), {})
        two = self.shortlist(pool.get("TWO", []), w, [], True)
        mh = self.shortlist(pool.get("MH", []), w, [], True)
        oh = self.shortlist(pool.get("OH", []), w, [], True)
        if self.freeze:
            self.best_in_slot(gear, "MAIN_HAND", [i for i in mh + two if not self._clash(gear, "OFF_HAND", i)
                                                  and i != gear.get("MAIN_HAND", {}).get("id")], record)
            if mh_now.get("handType") != 4 and oh:
                self.best_in_slot(gear, "OFF_HAND", [i for i in oh if not self._clash(gear, "MAIN_HAND", i)
                                                     and i != gear.get("OFF_HAND", {}).get("id")], record)
            return gear
        setups = []
        # two-hand setup
        if two:
            g_two = gear if mh_now.get("handType") == 4 else \
                self.with_item(self.with_item(gear, "OFF_HAND", None), "MAIN_HAND", max(
                    two, key=lambda i: self.score(self.data.items[i], w) + self._wdps(i) * 3))
            rec_two: dict = {}
            g_two = self.best_in_slot(g_two, "MAIN_HAND", two, rec_two)
            setups.append((self.dps(g_two), g_two, rec_two))
        # one-hand + off-hand setup
        if mh and (oh or self.cls != "Rogue"):
            g_one = gear
            if mh_now.get("handType") == 4 or "MAIN_HAND" not in gear:
                g_one = self.with_item(gear, "MAIN_HAND", max(mh, key=lambda i: self.score(self.data.items[i], w)
                                                         + self._wdps(i) * 3))
            if oh and "OFF_HAND" not in g_one:
                g_one = self.with_item(g_one, "OFF_HAND", max(oh, key=lambda i: self.score(self.data.items[i], w)
                                                       + self._wdps(i) * 3))
            rec_one: dict = {}
            for _ in range(2):
                g_one = self.best_in_slot(g_one, "MAIN_HAND", [i for i in mh if not self._clash(g_one, "OFF_HAND", i)], rec_one)
                if oh:
                    g_one = self.best_in_slot(g_one, "OFF_HAND", [i for i in oh if not self._clash(g_one, "MAIN_HAND", i)],
                                           rec_one)
            setups.append((self.dps(g_one), g_one, rec_one))
        if not setups:
            return gear
        v, g, r = max(setups, key=lambda x: x[0])
        record.update(r)
        if len(setups) == 2:
            record["_setups"] = {"two_hand": round(setups[0][0], 1), "one_hand": round(setups[1][0], 1)}
        return g

    def _clash(self, gear: dict, other: str, iid: int) -> bool:
        return gear.get(other, {}).get("id") == iid and bool(self.data.items[iid].get("unique"))

    def _wdps(self, iid: int) -> float:
        it = self.data.items[iid]
        so = it.get("scalingOptions", {}).get("0", {})
        sp = it.get("weaponSpeed") or 0
        return (so.get("weaponDamageMin", 0) + so.get("weaponDamageMax", 0)) / 2 / sp if sp and self.melee else 0

    def sets(self, gear: dict, pool: dict, w: dict) -> dict:
        """Each armor set's best 2, 3, ... pieces worn together, against the current gear."""
        by_set: dict[str, list[dict]] = {}
        for grp, items in pool.items():
            if grp in ("MH", "OH", "TWO"):
                continue
            for it in items:
                if it.get("setName"):
                    by_set.setdefault(it["setName"], []).append(it)
        base = self.dps(gear)
        best = (base, gear, None)
        for name, items in by_set.items():
            slots: dict[str, dict] = {}
            for it in items:
                sl = {11: "FINGER_1", 12: "TRINKET_1"}.get(it["type"]) or \
                    next(s for s, x in SLOT_TYPE.items() if x == it["type"])
                if sl not in slots or self.score(it, w) > self.score(slots[sl], w):
                    slots[sl] = it
            if len(slots) < 2:
                continue
            worn = {g["id"] for g in gear.values() if g}
            order = sorted(slots.items(), key=lambda kv: (kv[1]["id"] not in worn, -self.score(kv[1], w)))
            trials = []
            for k in range(2, len(order) + 1):
                g = gear
                for sl, it in order[:k]:
                    g = self.with_item(g, sl, it["id"])
                trials.append((k, g))
            got = self.many([g for _, g in trials])
            for (k, g), v in zip(trials, got):
                if v is not None and v > best[0] * (1 + EPS / 100):
                    best = (v, g, f"{name} {k} pieces")
        if best[2]:
            log(f"    set: {best[2]} ({best[0] - base:+.1f} DPS)")
        return best[1]

    def name(self, g) -> str:
        if not g:
            return "(empty)"
        return self.data.items.get(g["id"], {}).get("name", str(g["id"]))

    def one_pass(self, gear: dict, pool: dict, w: dict, record: dict) -> dict:
        gear = self.weapons(gear, pool, w, record)
        for slot in ARMOR_SLOTS:
            worn = [gear.get(slot, {}).get("id")]
            cands = self.shortlist(pool.get(slot, []), w, worn, slot == "RANGED" and self.cls == "Hunter")
            if cands:
                gear = self.best_in_slot(gear, slot, cands, record)
        for a, b in PAIRS:
            grp = "FINGER" if a.startswith("FINGER") else "TRINKET"
            worn = [gear.get(a, {}).get("id"), gear.get(b, {}).get("id")]
            cands = [i for i in self.shortlist(pool.get(grp, []), w, [], False) if i not in worn]
            gear = self.best_pair(gear, (a, b), cands, record)
        if not self.freeze:
            gear = self.sets(gear, pool, w)
        return gear

    def alternatives(self, gear: dict, pool: dict) -> tuple[dict, dict]:
        """Every slot's candidates measured against the finished set, which stays as it is."""
        w = self.weights(gear)
        record: dict = {}
        self.freeze = True
        try:
            self.one_pass(gear, pool, w, record)
        finally:
            self.freeze = False
        return w, record

    def run(self, passes: int) -> dict:
        pool = self.pool()
        gear = {s: g for s, g in self.start.items()}
        if "TWO_HAND" not in self.enchants and self.data.items.get(gear.get("MAIN_HAND", {}).get("id"), {}) \
                .get("handType") == 4:
            self.enchants["TWO_HAND"] = self.enchants.get("MAIN_HAND")
        start = self.dps(gear, FINAL_ITER)
        log(f"{self.spec} {self.cls} from {self.who}'s gear: {start:.1f} DPS; pool "
            + ", ".join(f"{k} {len(v)}" for k, v in pool.items()))
        record: dict = {}
        w: dict = {}
        for p in range(1, passes + 1):
            before = json.dumps(gear, sort_keys=True)
            w = self.weights(gear)
            log(f"  pass {p}: weights " + ", ".join(f"{PROBES[k][0]} {v:.2f}" for k, v in w.items() if v > 0.005))
            gear = self.one_pass(gear, pool, w, {})
            log(f"  pass {p} done: {self.dps(gear):.1f} DPS, {self.n_sims} sims")
            if json.dumps(gear, sort_keys=True) == before:
                converged = True
                break
        else:
            converged = False
        final = self.dps(gear, FINAL_ITER)
        w, record = self.alternatives(gear, pool)
        doc = self.report(gear, start, final, w, record, pool)
        doc["converged"] = converged
        return doc

    def refresh(self, doc: dict) -> dict:
        """Recompute a saved list's alternatives (and weights) against its BIS set, without searching again."""
        gear = {s["slot"]: {"id": s["id"], **({"enchant": s["enchant"]} if s.get("enchant") else {})}
                for s in doc["slots"] if s.get("id")}
        pool = self.pool()
        bis = doc["bis_dps"]
        for rnd in range(4):
            w, record = self.alternatives(gear, pool)
            # an alternative that beats the BIS item by more than noise: the search never simmed it against the
            # finished set (each pass shortlists by that pass's weights). Take the biggest such win and look again.
            wins = []
            for slot, rec in record.items():
                if slot.startswith("_") or not rec.get("alts"):
                    continue
                v, iid = rec["alts"][0]
                if v > rec["base"] * (1 + EPS / 100):
                    wins.append((v - rec["base"], slot, iid))
            if not wins:
                break
            gain, slot, iid = max(wins)
            log(f"  polish: {slot} {self.name(gear.get(slot))} -> {self.data.items[iid]['name']} ({gain:+.1f} DPS)")
            gear = self.with_item(gear, slot, iid)
            bis = self.dps(gear, FINAL_ITER)
        new = self.report(gear, doc["start_dps"], bis, w, record, pool)
        new.update({k: doc[k] for k in ("setups", "converged", "date") if k in doc})
        new["sims"] = doc.get("sims", 0) + self.n_sims
        return new

    def report(self, gear, start, final, w, record, pool) -> dict:
        def src(iid):
            return ls.source_text(self.data.items[iid], self.db)
        slots = []
        for slot in fs.SLOT_ORDER:
            sl = next(k for k, v in fs.SLOTS.items() if v == slot)
            g = gear.get(sl)
            rec = record.get(sl, {})
            alts = []
            bis_id = g["id"] if g else None
            top = next((v for v, i in rec.get("alts", []) if i == bis_id), None) or rec.get("base")
            for v, i in rec.get("alts", []):
                if i == bis_id or (top and v < top * 0.9):
                    continue
                other = {"FINGER_1": "FINGER_2", "FINGER_2": "FINGER_1", "TRINKET_1": "TRINKET_2",
                         "TRINKET_2": "TRINKET_1"}.get(sl)
                if other and gear.get(other, {}).get("id") == i:
                    continue
                alts.append({"id": i, "name": self.data.items[i]["name"], "loss": round(v - top, 1),
                             "source": src(i)})
                if len(alts) >= 4:
                    break
            slots.append({"slot": sl, "id": bis_id, "name": self.name(g) if g else None,
                          "enchant": g.get("enchant") if g else None, "source": src(bis_id) if g else "",
                          "start": self.start.get(sl, {}).get("id"), "alts": alts})
        slayer = []
        for grp, items in pool.items():
            for it in items:
                so = it.get("scalingOptions", {}).get("0", {})
                if so.get("mobTypeStats") and (it.get("quality") or 0) >= 4:
                    slayer.append(it["id"])
        return {"class": self.cls, "spec": self.spec, "from": self.who, "seconds": SECONDS,
                "release": self.data.version, "phase": self.phase, "date": dt.date.today().isoformat(),
                "start_dps": round(start, 1), "bis_dps": round(final, 1), "sims": self.n_sims,
                "weights": {PROBES[k][0]: round(v, 3) for k, v in w.items()},
                "setups": record.get("_setups"), "slots": slots, "slayer": slayer}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("specs", nargs="*", help='"Class Spec", e.g. "Mage Fire"')
    ap.add_argument("--passes", type=int, default=4)
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--refresh-alts", action="store_true", help="redo only the alternatives of saved lists")
    a = ap.parse_args()
    who = regulars()
    if a.list:
        for c, s in SPECS:
            print(f"{c:<8} {s:<22} from {who.get((c, s), '(nobody in the raid history)')}")
        return
    want = [k for k in SPECS if (not a.specs or f"{k[0]} {k[1]}" in a.specs) and k in who]
    data = ss._data()
    db = json.loads((data.dir / "db.json").read_text())
    phase = int(fs.load_config().get("phase", 1))
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    for cls, spec in want:
        out = OUT_DIR / re.sub(r"\W+", "-", f"{cls}-{spec}".lower()).strip("-")
        try:
            sp = Spec(cls, spec, who[(cls, spec)], data, db, phase)
            if a.refresh_alts:
                if not out.with_suffix(".json").exists():
                    continue
                doc = sp.refresh(json.loads(out.with_suffix(".json").read_text()))
            else:
                doc = sp.run(a.passes)
        except Exception as e:
            log(f"!! {spec} {cls}: {e}")
            continue
        out.with_suffix(".json").write_text(json.dumps(doc, indent=1, ensure_ascii=False) + "\n")
        log(f"== {spec} {cls}: {doc['start_dps']} -> {doc['bis_dps']} DPS ({doc['sims']} sims) -> {out}.json")


if __name__ == "__main__":
    main()
