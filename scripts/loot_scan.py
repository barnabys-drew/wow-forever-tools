#!/usr/bin/env python3
"""Find the biggest gear upgrades for the character, across the whole game or among newly added items.

    loot_scan.py --all            every rogue-usable item of item level 55+ (screened, then simmed), plus sets
    loot_scan.py --new [--notify] only items the sim data did not have at the last run (for the daily timer)

How it works: one sim run measures DPS per point of each stat on the current gear (the same probes as
`forever_sim.py weights`). Those weights score every candidate quickly; each slot's best-scoring items, plus every
item with a proc or use effect (weights cannot value those), are then simmed for real in that slot. `--new` sims every
new usable item without screening. Results go to ~/.cache/forever-sim/loot/: <mode>-latest.json, a dated copy, and
a Markdown summary.

--notify posts the summary to a Discord-compatible webhook when FOREVER_LOOT_WEBHOOK is set in the environment or
in ~/.config/forever-sim/notify.env (keep that file chmod 600: a webhook URL is a password).
"""
from __future__ import annotations

import argparse
import copy
import datetime as dt
import json
import os
import sys
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import forever_sim as f  # noqa: E402

LOOT_DIR = f.CACHE_DIR / "loot"
SLOT = {1: ["HEAD"], 2: ["NECK"], 3: ["SHOULDER"], 4: ["BACK"], 5: ["CHEST"], 6: ["WRIST"], 7: ["HANDS"],
        8: ["WAIST"], 9: ["LEGS"], 10: ["FEET"], 11: ["FINGER_1", "FINGER_2"], 12: ["TRINKET_1", "TRINKET_2"],
        14: ["RANGED"]}
ROGUE = 4  # class id in the sim data's classAllowlist
ROGUE_WEAPONS = (1, 2, 3, 4, 9)  # axe (Forever lets rogues use one-hand axes), dagger, fist, mace, sword
PROBES = [("ap", "attack_power=60", 60), ("agi", "agility=40", 40), ("str", "strength=40", 40),
          ("crit", "crit_rating=28", 2), ("hit", "hit_rating=20", 2)]
STRIKING = 1897


MAX_PHASE = 1  # content phase that is live; set by --phase or `phase` in config.toml


def usable(it: dict, daggers_only: bool) -> bool:
    if (it.get("phase") or 1) > MAX_PHASE:  # the data also carries Classic raids and PvP ranks not in the game yet
        return False
    al = it.get("classAllowlist")
    if al and ROGUE not in al:
        return False
    t = it.get("type")
    if t == 13:
        wt, ht = it.get("weaponType"), it.get("handType")
        return ht != 4 and wt in ROGUE_WEAPONS and (wt == 2 or not daggers_only)
    return t in SLOT and (it.get("armorType") or 0) <= 2


def source_text(it: dict, db: dict) -> str:
    zones = {z["id"]: z["name"] for z in db["zones"]}
    npcs = {n["id"]: n["name"] for n in db["npcs"]}
    factions = {x["id"]: x["name"] for x in db.get("factions", [])}
    out = []
    for s in it.get("sources") or []:
        kind, v = next(iter(s.items()))
        if kind == "drop":
            who = npcs.get(v.get("npcId"), "")
            where = zones.get(v.get("zoneId"), "")
            out.append(f"{who} ({where})" if who and where else who or where or "drop")
        elif kind == "quest":
            out.append(f"Quest: {v.get('name', '?')}")
        elif kind == "crafted":
            out.append("Crafted")
        elif kind == "soldBy":
            out.append(f"Vendor: {v.get('npcName') or npcs.get(v.get('npcId'), '?')}")
        elif kind == "rep":
            out.append(f"Reputation: {factions.get(v.get('repFactionId'), v.get('repFactionId', '?'))}")
        elif kind == "pvp":
            out.append("PvP reward")
        else:
            out.append(kind)
    seen = []
    for o in out:
        if o not in seen:
            seen.append(o)
    return "; ".join(seen[:2]) or "source not in the data yet"


class Scanner:
    def __init__(self, build: str, mh: str | None, oh: str | None, iterations: int):
        self.data = f.Data(f.tools_dir())
        self.db = json.loads((self.data.dir / "db.json").read_text())
        # Rank on Blizzard's current numbers: item_patches changes WoWSims does not have yet (forever_sim.Data).
        self.db["items"] = [self.data.items.get(it["id"], it) for it in self.db["items"]]
        self.ch = json.loads((f.CACHE_DIR / "character.json").read_text())
        builds = {b["name"]: b for b in self.data.presets()}
        if build not in builds:
            f.die(f"no preset build '{build}'. Choices: {', '.join(builds)}")
        self.build, self.talents = build, builds[build]["talents"]
        self.daggers_only = "Muti" in build
        eq = {e["slot"]: e for e in self.ch["items"]}
        self.mh = f.parse_bag_weapon(self.data, mh) if mh else f.Weapon(self.data, eq["MAIN_HAND"]["id"], eq["MAIN_HAND"].get("enchant"), "MH")
        self.oh = f.parse_bag_weapon(self.data, oh) if oh else f.Weapon(self.data, eq["OFF_HAND"]["id"], eq["OFF_HAND"].get("enchant"), "OH")
        self.n = iterations
        # One folder per build, so scans of different builds can run side by side.
        self.wd = f.CACHE_DIR / "runs" / "loot" / "".join(c if c.isalnum() else "-" for c in build.lower())
        self.wd.mkdir(parents=True, exist_ok=True)
        self.base = self.sim(self.ch, self.mh, self.oh)

    def sim(self, ch, mh, oh, bonus=None, n=None) -> float:
        return f.run_sim(self.data, f.build_siml(self.data, ch, self.talents, False, mh, oh, n or self.n, bonus=bonus),
                         self.wd, "x")

    def weights(self) -> dict:
        w = {}
        for key, bonus, size in PROBES:
            w[key] = (self.sim(self.ch, self.mh, self.oh, bonus) - self.base) / size
        for key, hand in (("mhDps", "mh"), ("ohDps", "oh")):
            wpn = self.mh if hand == "mh" else self.oh
            plain, strk = f.Weapon(self.data, wpn.id, None, ""), f.Weapon(self.data, wpn.id, STRIKING, "")
            pair = (lambda x: (x, self.oh)) if hand == "mh" else (lambda x: (self.mh, x))
            speed = self.data.items[wpn.id].get("weaponSpeed") or 2.0
            w[key] = (self.sim(self.ch, *pair(strk)) - self.sim(self.ch, *pair(plain))) / (5 / speed)
        return w

    def score(self, it: dict, w: dict, hand: str | None = None) -> float:
        """Estimated DPS of the item's own stats, from the weights (procs and use effects not counted)."""
        so = it.get("scalingOptions", {}).get("0", {})
        st = so.get("stats") or {}
        v = (st.get("0", 0) * w["str"] + st.get("1", 0) * w["agi"] + st.get("14", 0) * w["ap"]
             + st.get("17", 0) / 10 * w["hit"] + st.get("18", 0) / 14 * w["crit"])
        if it.get("type") == 13 and so.get("weaponDamageMin") and it.get("weaponSpeed"):
            dps = (so["weaponDamageMin"] + so["weaponDamageMax"]) / 2 / it["weaponSpeed"]
            v += dps * (w["mhDps"] if hand == "mh" else w["ohDps"])
        return v

    def try_item(self, iid: int) -> dict | None:
        it = self.data.items[iid]
        t = it.get("type")
        best = None
        if t in SLOT:
            for sl in SLOT[t]:
                c = copy.deepcopy(self.ch)
                for e in c["items"]:
                    if e["slot"] == sl:
                        e["id"] = iid
                        if t in (2, 11, 12):
                            e.pop("enchant", None)
                v = self.sim(c, self.mh, self.oh)
                if best is None or v > best[0]:
                    best = (v, sl)
        elif t == 13:
            ht = it.get("handType")
            if ht in (1, 2):
                best = (self.sim(self.ch, f.Weapon(self.data, iid, self.mh.enchant, ""), self.oh), "MAIN_HAND")
            if ht in (2, 3):
                v = self.sim(self.ch, self.mh, f.Weapon(self.data, iid, self.oh.enchant, ""))
                if best is None or v > best[0]:
                    best = (v, "OFF_HAND")
        if not best:
            return None
        old = {"MAIN_HAND": self.mh.id, "OFF_HAND": self.oh.id}.get(best[1]) or next(
            (e["id"] for e in self.ch["items"] if e["slot"] == best[1]), None)
        return {"dps": round(best[0] - self.base, 1), "id": iid, "name": it["name"], "slot": best[1],
                "replaces": self.data.items[old]["name"] if old in self.data.items else "",
                "replaces_id": old, "source": source_text(it, self.db), "reqLvl": it.get("reqLvl"),
                "effect": bool(it.get("itemEffects"))}

    def set_rows(self, singles: dict[int, dict], only_sets: set[str] | None = None) -> list[dict]:
        """Set bonuses: for each armor set, wear its best 1, 2, 3... missing pieces together and sim that.

        Pieces are added in order of their single-piece gain, so a bonus that needs N pieces is reached the cheapest
        way; whatever the swaps break (another set's bonus) the sim counts too."""
        worn = {e["slot"]: e["id"] for e in self.ch["items"]}
        sets: dict[str, list[dict]] = {}
        for it in self.db["items"]:
            name = it.get("setName")
            if not name or (only_sets and name not in only_sets) or not usable(it, self.daggers_only):
                continue
            if it.get("type") not in SLOT or it.get("type") in (11, 12):
                continue
            sets.setdefault(name, []).append(it)
        out = []
        for name, items in sets.items():
            if any(it.get("armorType") == 1 for it in items):
                continue  # cloth sets: wearable, never worth it for a rogue, and slow to sim
            by_slot: dict[str, dict] = {}
            for it in items:
                sl = SLOT[it["type"]][0]
                if worn.get(sl) == it["id"]:
                    continue
                if it["id"] not in singles:
                    try:
                        r = self.try_item(it["id"])
                    except Exception as e:
                        print(f"skip {it['id']}: {str(e)[:120]}", file=sys.stderr)
                        continue
                    if r:
                        singles[it["id"]] = r
                r = singles.get(it["id"])
                if r and (sl not in by_slot or r["dps"] > by_slot[sl]["dps"]):
                    by_slot[sl] = r
            have = sum(1 for it in items if it["id"] in worn.values())
            pieces = sorted(by_slot.items(), key=lambda kv: -kv[1]["dps"])
            if len(pieces) + have < 2:
                continue
            for k in range(1, len(pieces) + 1):
                if have + k < 2:
                    continue
                c = copy.deepcopy(self.ch)
                for sl, r in pieces[:k]:
                    for e in c["items"]:
                        if e["slot"] == sl:
                            e["id"] = r["id"]
                v = self.sim(c, self.mh, self.oh) - self.base
                out.append({"set": name, "pieces": have + k, "worn": have, "dps": round(v, 1),
                            "add": [r["name"] for _, r in pieces[:k]], "add_ids": [r["id"] for _, r in pieces[:k]],
                            "replaces": [r["replaces"] for _, r in pieces[:k]], "source": pieces[0][1]["source"]})
                print(f"set {name} {have + k}pc {v:+.1f}", file=sys.stderr)
        return out

    def candidates_all(self, w: dict, per_slot: int, min_level: int) -> list[int]:
        """Each slot's best-scoring items above what is worn, plus near-misses that have effects."""
        worn = {e["slot"]: e["id"] for e in self.ch["items"]}
        worn_ids = set(worn.values()) | {self.mh.id, self.oh.id}
        pools: dict[str, list[tuple[float, int, bool]]] = {}
        for it in self.db["items"]:
            ilvl = it.get("scalingOptions", {}).get("0", {}).get("ilvl") or 0
            if it["id"] in worn_ids or (it.get("quality") or 0) < 3 or ilvl < min_level:
                continue
            if not usable(it, self.daggers_only):
                continue
            t = it.get("type")
            if t == 13:
                ht = it.get("handType")
                groups = ([("MAIN_HAND", "mh")] if ht in (1, 2) else []) + ([("OFF_HAND", "oh")] if ht in (2, 3) else [])
            else:
                groups = [(SLOT[t][0], None)]
            for slot, hand in groups:
                cur_id = self.mh.id if slot == "MAIN_HAND" else self.oh.id if slot == "OFF_HAND" else None
                if cur_id is None:
                    slots = SLOT[t]
                    cur = min(self.score(self.data.items[worn[s]], w) for s in slots if worn.get(s) in self.data.items)
                else:
                    cur = self.score(self.data.items[cur_id], w, hand)
                gain = self.score(it, w, hand) - cur
                pools.setdefault(slot, []).append((gain, it["id"], bool(it.get("itemEffects"))))
        pick = []
        for slot, pool in pools.items():
            pool.sort(reverse=True)
            if slot in ("MAIN_HAND", "OFF_HAND"):
                # Every weapon is simmed: the weights value a weapon's stats but not its own damage and speed well,
                # and there are few enough. Measured 2026-12-12: Persuader (+31 DPS main hand for Subtlety) ranked
                # outside the top 10 by weights and was never simmed.
                pick += [i for _, i, _ in pool]
                continue
            pick += [i for g, i, _ in pool[:per_slot] if g > -2]
            pick += [i for g, i, fx in pool if fx and g > -25][:per_slot]
        return list(dict.fromkeys(pick))


def write_report(mode: str, sc: Scanner, rows: list[dict], extra: dict) -> Path:
    LOOT_DIR.mkdir(parents=True, exist_ok=True)
    rows.sort(key=lambda r: -r["dps"])
    stamp = dt.datetime.now().strftime("%Y-%m-%d_%H%M")
    rep = {"mode": mode, "generated": dt.datetime.now().isoformat(timespec="minutes"),
           "release": sc.data.dir.resolve().name, "build": sc.build, "base": round(sc.base, 1),
           "mh": sc.mh.id, "oh": sc.oh.id, "gear": sc.ch.get("fetched"), **extra, "items": rows}
    for name in (f"{mode}-latest.json", f"{mode}-{stamp}.json"):
        (LOOT_DIR / name).write_text(json.dumps(rep, indent=1))
    lines = [f"# {sc.build}: {'new loot' if mode == 'new' else 'biggest upgrades in the game'}",
             f"{rep['release']}, baseline {rep['base']} DPS ({sc.mh.label()} / {sc.oh.label()}), {rep['generated']}", ""]
    for r in [r for r in rows if r["dps"] >= 3][:40]:
        lines.append(f"- **{r['dps']:+.1f}** {r['name']} ({r['slot'].replace('_', ' ').lower()}, replaces "
                     f"{r['replaces']}): {r['source']}")
    if not any(r["dps"] >= 3 for r in rows):
        lines.append("No item worth +3 DPS or more.")
    best_sets = {}
    for srow in extra.get("sets") or []:
        if srow["set"] not in best_sets or srow["dps"] > best_sets[srow["set"]]["dps"]:
            best_sets[srow["set"]] = srow
    if best_sets:
        lines += ["", "## Sets (pieces worn together, set bonuses counted)"]
        for srow in sorted(best_sets.values(), key=lambda r: -r["dps"]):
            lines.append(f"- **{srow['dps']:+.1f}** {srow['set']}, {srow['pieces']} pieces: add "
                         f"{', '.join(srow['add'])} ({srow['source']})")
    md = LOOT_DIR / f"{mode}-latest.md"
    md.write_text("\n".join(lines) + "\n")
    return md


def notify(text: str) -> None:
    url = os.environ.get("FOREVER_LOOT_WEBHOOK")
    env = f.CONF_DIR / "notify.env"
    if not url and env.exists():
        for line in env.read_text().splitlines():
            if line.startswith("FOREVER_LOOT_WEBHOOK="):
                url = line.split("=", 1)[1].strip().strip("'\"")
    if not url:
        print("no FOREVER_LOOT_WEBHOOK set: report written, no notification sent", file=sys.stderr)
        return
    body = json.dumps({"content": text[:1900]}).encode()
    req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json",
                                                          "User-Agent": "forever-loot-watch"})
    urllib.request.urlopen(req, timeout=20).read()


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = ap.add_mutually_exclusive_group(required=True)
    mode.add_argument("--all", action="store_true", help="the whole game (required level --min-level and up)")
    mode.add_argument("--new", action="store_true", help="only items new since the last --new run")
    ap.add_argument("--build", default="Subtlety Death Mark")
    ap.add_argument("--mh", help="main hand for the baseline, e.g. \"Dal'Rend's Sacred Charge + Fiery Weapon\"")
    ap.add_argument("--oh", help="off hand for the baseline")
    ap.add_argument("--iterations", type=int, default=3000)
    ap.add_argument("--per-slot", type=int, default=10, help="--all: items simmed per slot after screening")
    ap.add_argument("--min-level", type=int, default=55, help="--all: lowest item level considered")
    ap.add_argument("--notify", action="store_true", help="post the summary to the webhook if there is news")
    ap.add_argument("--phase", type=int, help="highest content phase that is live (default: config `phase`, else 1)")
    args = ap.parse_args()
    cfg = f.load_config()
    global MAX_PHASE
    MAX_PHASE = args.phase or int(cfg.get("phase", 1))
    sc = Scanner(args.build, args.mh or cfg.get("loot_mh"), args.oh or cfg.get("loot_oh"), args.iterations)
    print(f"baseline {sc.base:.1f} DPS, {sc.build}, {sc.data.dir.resolve().name}", file=sys.stderr)

    if args.all:
        w = sc.weights()
        print("weights " + ", ".join(f"{k} {v:.3f}" for k, v in w.items()), file=sys.stderr)
        ids = sc.candidates_all(w, args.per_slot, args.min_level)
        print(f"{len(ids)} candidates to sim", file=sys.stderr)
        singles: dict[int, dict] = {}
        for n, iid in enumerate(ids, 1):
            try:
                r = sc.try_item(iid)
            except Exception as e:  # one broken item must not sink the run
                print(f"skip {iid}: {str(e)[:120]}", file=sys.stderr)
                continue
            if r:
                singles[iid] = r
                print(f"[{n}/{len(ids)}] {r['dps']:+6.1f} {r['name']} ({r['slot']})", file=sys.stderr)
        sets = sc.set_rows(singles)
        md = write_report("all", sc, list(singles.values()), {"weights": w, "sets": sets})
        print(md)
        return

    seen_file = LOOT_DIR / "seen.json"
    all_ids = {it["id"] for it in sc.db["items"]}
    if not seen_file.exists():
        LOOT_DIR.mkdir(parents=True, exist_ok=True)
        seen_file.write_text(json.dumps(sorted(all_ids)))
        print(f"first run: remembered {len(all_ids)} items; later runs report what is new", file=sys.stderr)
        return
    seen = set(json.loads(seen_file.read_text()))
    new = [it for it in sc.db["items"] if it["id"] not in seen]
    # Every build in `loot_builds` (config) gets the new items simmed, each on its own weapons.
    builds = cfg.get("loot_builds") or {args.build: [args.mh or cfg.get("loot_mh"), args.oh or cfg.get("loot_oh")]}
    hist_file = LOOT_DIR / "history.json"
    history = json.loads(hist_file.read_text()) if hist_file.exists() else []
    today = dt.date.today().isoformat()
    notes = []
    for build, (mh, oh) in builds.items():
        b = sc if build == sc.build else Scanner(build, mh, oh, args.iterations)
        use = [it["id"] for it in new if usable(it, b.daggers_only) and (it.get("quality") or 0) >= 2]
        print(f"{build}: {len(new)} new items, {len(use)} usable", file=sys.stderr)
        rows = []
        for iid in use:
            try:
                r = b.try_item(iid)
            except Exception as e:
                print(f"skip {iid}: {str(e)[:120]}", file=sys.stderr)
                continue
            if r:
                rows.append(r)
        touched = {b.data.items[i].get("setName") for i in use if b.data.items[i].get("setName")}
        sets = b.set_rows({r["id"]: r for r in rows}, touched) if touched else []
        md = write_report("new", b, rows, {"new_items": len(new), "new_usable": len(use), "sets": sets})
        print(md)
        if new:
            history.append({"date": today, "release": b.data.dir.resolve().name, "build": build,
                            "base": round(b.base, 1), "new_items": len(new), "new_usable": len(use),
                            "items": sorted(rows, key=lambda r: -r["dps"]), "sets": sets})
            ups = [r for r in rows if r["dps"] >= 3]
            notes.append(f"{build}: {len(ups)} upgrades" + "".join(
                f"\n  {r['dps']:+.1f} {r['name']} ({r['slot'].replace('_', ' ').lower()}): {r['source']}"
                for r in sorted(ups, key=lambda r: -r["dps"])[:6]))
    if new:
        hist_file.write_text(json.dumps(history[-400:], indent=1))
    seen_file.write_text(json.dumps(sorted(all_ids | seen)))
    if args.notify and new:
        notify(f"WoW Forever: {len(new)} new items in {sc.data.dir.resolve().name}.\n" + "\n".join(notes))

if __name__ == "__main__":
    main()
