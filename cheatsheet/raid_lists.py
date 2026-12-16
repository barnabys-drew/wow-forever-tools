"""Sims every raid drop in raid_sources.json for each loot build: the page's per-raid upgrade lists.

    python3 raid_lists.py            # all three: upgrades.json (Subtlety), up-venom.json, up-muti.json
    python3 raid_lists.py venom      # one of them

Each build is simmed on its weapons from `[loot_builds]` in config.toml, the way the daily loot watch does.
Tier tokens are simmed as the piece they buy. Rerun after gear changes or an item_patches.json update.
"""
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "scripts"))
import forever_sim as f  # noqa: E402
import loot_scan as ls  # noqa: E402

LISTS = {"sub": ("Subtlety Death Mark", "upgrades.json"), "venom": ("Combat Venom", "up-venom.json"),
         "muti": ("Asn Muti", "up-muti.json")}
TOKEN = {280930: 273930, 280931: 273931}  # tier tokens -> the rogue piece they buy


def main() -> None:
    cfg = f.load_config()
    ls.MAX_PHASE = int(cfg.get("phase", 1))
    src = json.loads((HERE / "raid_sources.json").read_text())
    for key in sys.argv[1:] or list(LISTS):
        build, out = LISTS[key]
        mh, oh = cfg["loot_builds"][build]
        sc = ls.Scanner(build, mh, oh, 3000)
        print(f"{build}: baseline {sc.base:.1f} DPS ({sc.data.version})", file=sys.stderr)
        rows = []
        for raid, bosses in src.items():
            for boss, ids in bosses.items():
                for iid in ids:
                    iid = TOKEN.get(iid, iid)
                    it = sc.data.items.get(iid)
                    if not it or not ls.usable(it, sc.daggers_only):
                        continue
                    r = sc.try_item(iid)
                    if r:
                        rows.append({"dps": r["dps"], "id": iid, "name": r["name"], "slot": r["slot"],
                                     "replaces": r["replaces"], "raid": raid, "boss": boss})
                        print(f"  {r['dps']:+6.1f} {r['name']}", file=sys.stderr)
        rows.sort(key=lambda r: -r["dps"])
        doc = {"base": round(sc.base, 1), "build": build, "mh": sc.mh.id, "oh": sc.oh.id,
               "release": sc.data.version, "items": rows}
        (HERE / out).write_text(json.dumps(doc, indent=1, ensure_ascii=False) + "\n")
        print(f"{out}: {len(rows)} items", file=sys.stderr)


if __name__ == "__main__":
    main()
