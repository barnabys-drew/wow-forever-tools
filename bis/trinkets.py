#!/usr/bin/env python3
"""Trinket study for one or more specs: every usable trinket, not a weight-picked shortlist.

    trinkets.py "Rogue Subtlety Death Mark" "Rogue Combat"

For each spec, on its BIS set (~/.cache/forever-sim/bis/<spec>.json):
1. Singles: every trinket the class can use in the live phase, simmed in each trinket slot beside the other BIS
   trinket (the better slot counts), 180 s typeless boss.
2. Pairs: the best singles, every pair of two different ones, at 120, 180 and 300 s on a typeless boss and 180 s on a
   humanoid boss. On-use trinkets with long cooldowns change value with fight length; Humanoid bonuses only count on
   humanoids.
3. Modeling check: each trinket's effect text as the game shows it (Wowhead's Forever tooltip) against the effects
   WoWSims models (db.json itemEffects). A trinket whose Use / Equip / Chance-on-hit text has no modelled effect is
   flagged: the sim values its stats only, so its number is a floor, not an answer.

Output: ~/.cache/forever-sim/bis/trinkets-<spec>.json, which build_page.py shows.
"""
from __future__ import annotations

import itertools
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "cheatsheet"))
import bis_sim as b  # noqa: E402
import item_cards  # noqa: E402
import spec_sim as ss  # noqa: E402

ITER = 3000
TOP = 12
LENGTHS = (120, 180, 300)
# stat-only equip lines ("Equip: +20 Attack Power", "Equip: Improves your chance to hit by 1%") are ordinary item
# stats the sim does read; anything else on a Use / Equip / Chance on hit line is an effect
PLAIN = re.compile(r"^Equip: (Increases|Improves) (attack power|your chance to (hit|get a critical strike)|damage and "
                   r"healing done by magical spells|ranged attack power|your attack speed|defense rating|the block "
                   r"value|your dodge|your parry|healing done)|^Equip: \+\d+ [A-Za-z ]+$|^Equip: Restores \d+ mana per",
                   re.I)


def modelled(iid: int, data) -> dict:
    it = data.items[iid]
    fx = it.get("itemEffects") or []
    lines = item_cards.wowhead_effects(iid) or []
    special = [ln for ln in lines if re.match(r"^(Use|Equip|Chance on hit):", ln) and not PLAIN.match(ln)]
    if lines == [] and not fx:
        verdict = "stats only"
    elif special and not fx:
        verdict = "NOT MODELLED"
    elif special and len(fx) < len(special):
        verdict = "partly modelled"
    else:
        verdict = "modelled"
    return {"verdict": verdict, "text": special or lines, "sim_effects": len(fx)}


def study(cls: str, spec: str) -> dict:
    key = re.sub(r"\W+", "-", f"{cls}-{spec}".lower()).strip("-")
    doc = json.loads((b.OUT_DIR / f"{key}.json").read_text())
    data = ss._data()
    db = json.loads((data.dir / "db.json").read_text())
    sp = b.Spec(cls, spec, doc["from"], data, db, int(b.fs.load_config().get("phase", 1)))
    b.WORKERS = 8  # shares the machine with a BIS run
    gear = {s["slot"]: {"id": s["id"], **({"enchant": s["enchant"]} if s.get("enchant") else {})}
            for s in doc["slots"] if s.get("id")}
    sp.enchants.update({k: v["enchant"] for k, v in gear.items() if v.get("enchant")})
    pool = [it["id"] for it in sp.pool().get("TRINKET", [])]
    t1, t2 = gear["TRINKET_1"]["id"], gear["TRINKET_2"]["id"]
    base = sp.dps(gear, ITER)
    b.log(f"{spec} {cls}: BIS {base:.1f} with {sp.name(gear['TRINKET_1'])} + {sp.name(gear['TRINKET_2'])}; "
          f"{len(pool)} trinkets")

    # 1. singles: each trinket beside each BIS trinket, the better of the two
    jobs = []
    for iid in pool:
        for slot, keep in (("TRINKET_1", t2), ("TRINKET_2", t1)):
            if iid != keep:
                jobs.append((iid, keep, sp.with_item(gear, slot, iid)))
    got = sp.many([g for _, _, g in jobs], ITER)
    single: dict[int, tuple[float, int]] = {}
    for (iid, keep, _), v in zip(jobs, got):
        if v is not None and (iid not in single or v > single[iid][0]):
            single[iid] = (v, keep)
    ranked = sorted(single, key=lambda i: -single[i][0])
    b.log("  singles done; top: " + ", ".join(f"{sp.name({'id': i})} {single[i][0] - base:+.1f}" for i in ranked[:6]))

    # 2. pairs of the best singles, at three fight lengths and on a humanoid boss
    top = ranked[:TOP]
    pairs = [(a, c) for a, c in itertools.combinations(top, 2)]
    cases = [(n, None) for n in LENGTHS] + [(180, "humanoid")]
    table = {}
    for secs, mob in cases:
        sp.seconds, sp.mob = secs, mob
        ref = sp.dps(gear, ITER)
        gs = [sp.with_item(sp.with_item(gear, "TRINKET_1", a), "TRINKET_2", c) for a, c in pairs]
        vals = sp.many(gs, ITER)
        label = f"{secs}s" + (f" {mob}" if mob else "")
        table[label] = {"bis": round(ref, 1),
                        "pairs": sorted(([a, c, round(v, 1)] for (a, c), v in zip(pairs, vals) if v is not None),
                                        key=lambda r: -r[2])}
        best = table[label]["pairs"][0]
        b.log(f"  {label}: BIS pair {ref:.1f}; best {sp.name({'id': best[0]})} + {sp.name({'id': best[1]})} "
              f"{best[2]:.1f}")
    sp.seconds, sp.mob = b.SECONDS, None

    # 3. modeling check
    checks = {i: modelled(i, data) for i in pool}
    flagged = [i for i in pool if checks[i]["verdict"] in ("NOT MODELLED", "partly modelled")]
    b.log(f"  modeling: {len(flagged)} of {len(pool)} trinkets have effects the sim does not model")
    return {"class": cls, "spec": spec, "bis_pair": [t1, t2], "base": round(base, 1), "iterations": ITER,
            "singles": [{"id": i, "dps": round(single[i][0] - base, 1), "beside": single[i][1],
                         "model": checks[i]["verdict"], "text": checks[i]["text"]} for i in ranked],
            "unsimmed": [{"id": i, "model": checks[i]["verdict"], "text": checks[i]["text"]}
                         for i in pool if i not in single],
            "pairs": table}


def main() -> None:
    for arg in sys.argv[1:] or ["Rogue Subtlety Death Mark", "Rogue Combat"]:
        cls, spec = arg.split(" ", 1)
        out = study(cls, spec)
        key = re.sub(r"\W+", "-", f"{cls}-{spec}".lower()).strip("-")
        (b.OUT_DIR / f"trinkets-{key}.json").write_text(json.dumps(out, indent=1, ensure_ascii=False) + "\n")
        b.log(f"== trinkets-{key}.json")


if __name__ == "__main__":
    main()
