#!/usr/bin/env python3
"""The sim numbers behind the raid report's spec checklists (raidreport/checklists.py): one raider's spec simmed with
full metrics, printed as casts a minute and aura uptimes.

    check_ref_sim.py "First Last" Mage Arcane 240      240 s fight, the raider's own Armory gear

Spell ids are named from the WoWSims names table. Pre-applied raid debuffs (Sunder, Demoralizing Shout) show at 100%
in the sim, which is why those goals come from the rotation's refresh rules instead.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import forever_sim as fs  # noqa: E402
import spec_sim as ss  # noqa: E402

ITER = 300


def names() -> dict:
    out = {}

    def walk(o):
        for k, v in o.items():
            if isinstance(v, dict) and isinstance(v.get("spellId"), int):
                out.setdefault(v["spellId"], k)
            elif isinstance(v, dict):
                walk(v)
    walk(json.loads((fs.tools_dir() / "names.json").read_text()))
    return out


def main() -> None:
    who, cls, spec, secs = sys.argv[1], sys.argv[2], sys.argv[3], float(sys.argv[4])
    data = fs.Data(fs.tools_dir())
    ch = fs.fetch_armory_page("us", "-".join(who.split()[:2]).lower())
    wd = fs.CACHE_DIR / "runs" / "spec"
    wd.mkdir(parents=True, exist_ok=True)
    siml = ss.rogue_siml(data, ch, spec, secs, ITER) if cls == "Rogue" else ss.build(data, ch, cls, spec, secs, ITER)
    d = fs.run_sim(data, siml, wd, f"ref-{who.split()[0].lower()}-{spec.lower()}", full=True)
    nm = names()
    pl = d["raidMetrics"]["parties"][0]["players"][0]

    def label(a):
        i = a["id"]
        return nm.get(i.get("spellId"), i.get("spellId") or i.get("otherId") or str(i))
    print(f"{who} as {spec} {cls}, {secs:.0f} s: {pl['dps']['avg']:.0f} DPS")
    print("casts a minute:")
    for a, c in sorted(((a, sum(t["casts"] for t in a["targets"]) / ITER) for a in pl["actions"]), key=lambda x: -x[1]):
        if c:
            print(f"  {label(a):32}{c * 60 / secs:6.2f}")
    print("uptime on the raider / on the target:")
    for title, auras in (("self", pl["auras"]), ("target", d["encounterMetrics"]["targets"][0].get("auras", []))):
        for a in auras:
            if a["uptimeSecondsAvg"] / secs > 0.02:
                print(f"  {title:7}{label(a):32}{a['uptimeSecondsAvg'] / secs:5.0%}")


if __name__ == "__main__":
    if len(sys.argv) != 5:
        print(__doc__)
        sys.exit(2)
    main()
