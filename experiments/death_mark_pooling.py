#!/usr/bin/env python3
"""Does pooling energy before Death Mark help? Sims the Subtlety Death Mark preset on the Armory gear with the APL's
Death Mark rule changed to also require N energy.

Result 2026-12-12 (v1.0.44, 6000 iterations, raid buffs): pressing it at 4+ combo points as soon as it is ready is
best. Requiring 30 energy is the same; 50 costs about 15-19 DPS, 70 about 34-43, 90 about 166, because Death Mark
uptime falls (50% -> 40% -> 34%).

    python3 experiments/death_mark_pooling.py [--iterations 6000]
"""
import argparse
import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import forever_sim as f  # noqa: E402

RULE = "  cast death_mark if and(current_combo_points >= 4)"

ap = argparse.ArgumentParser()
ap.add_argument("--iterations", type=int, default=6000)
ap.add_argument("--energy", type=int, nargs="*", default=[0, 30, 50, 70, 90])
ap.add_argument("--lengths", type=int, nargs="*", default=[180, 90])
a = ap.parse_args()

data = f.Data(f.tools_dir())
ch = json.loads((f.CACHE_DIR / "character.json").read_text())
talents = {b["name"]: b for b in data.presets()}["Subtlety Death Mark"]["talents"]
eq = {i["slot"]: i for i in ch["items"]}
mh = f.Weapon(data, eq["MAIN_HAND"]["id"], eq["MAIN_HAND"].get("enchant"), "")
oh = f.Weapon(data, eq["OFF_HAND"]["id"], eq["OFF_HAND"].get("enchant"), "")
base = f.build_siml(data, ch, talents, False, mh, oh, a.iterations)
apl_path = data.dir / "default.apl.siml"
apl = apl_path.read_text()
if RULE not in apl:
    f.die("the APL's Death Mark rule changed; update RULE")
tmp = Path(tempfile.mkdtemp())
wd = f.CACHE_DIR / "runs" / "dmtest"
wd.mkdir(parents=True, exist_ok=True)
for length in a.lengths:
    for e in a.energy:
        variant = tmp / f"dm_{e}.siml"
        variant.write_text(apl if not e else apl.replace(RULE, f"  cast death_mark if and(current_combo_points >= 4, "
                                                                 f"current_energy >= {e})"))
        siml = base.replace(str(apl_path), str(variant)).replace("  duration 180\n", f"  duration {length}\n")
        m = f.sim_metrics(f.run_sim(data, siml, wd, f"dm{e}", full=True), a.iterations, length)
        print(f"{length:4}s  Death Mark at 4+ CP{f' and {e}+ energy' if e else ' when ready'}: {m['dps']:.0f} DPS, "
              f"Death Mark up {m['uptimes'].get('Death Mark', 0) * 100:.0f}%", flush=True)
