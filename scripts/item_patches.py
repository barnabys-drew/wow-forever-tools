#!/usr/bin/env python3
"""Item stat changes Blizzard has made that the WoWSims item database does not have yet.

`item_patches.json` holds, per item id, the new values of whatever Blizzard changed (item level, weapon damage and
speed, stats, attack power or spell damage against a creature type). `apply(items)` writes them over WoWSims'
db.json entries; `forever_sim.run_sim` then sims any patched item under a stand-in id carried in the request's own
item database, because the sim keeps its built-in copy of an id it already knows.

Build the file from a Wowhead "items changed" news post, saved as HTML by a real browser (Wowhead refuses plain
fetches, and the per-boss lists sit in hidden tabs, so save the page's HTML rather than its visible text):

    python3 item_patches.py parse saved.html --source "<url>" [--date 2026-12-14]

Each parse adds to the file; a later change to the same item replaces the earlier one. Once a WoWSims release has
the new numbers the patch is a no-op (the values match), and `check` says which patches can be dropped.
"""
from __future__ import annotations

import argparse
import html
import json
import re
import sys
from pathlib import Path

PATCH_FILE = Path(__file__).resolve().with_name("item_patches.json")

# Wowhead's change labels -> WoWSims Stat enum (proto/common.proto). A label mapped to several stats sets each.
STAT = {
    "Strength": [0], "Agility": [1], "Stamina": [2], "Intellect": [3],
    "Healingspell": [4], "Damagespell": [5], "Spellpower": [4, 5],
    "Arcanespell": [6], "Firespell": [7], "Frostspell": [8], "Holyspell": [9], "Naturespell": [10],
    "Shadowspell": [11], "Spellpenetration": [12], "Spirit": [13],
    "Attackpower": [14, 15], "Attack Power": [14, 15], "Rangedattackpower": [15],
    "Hitrating": [17], "Criticalstrikerating": [18], "Hasterating": [19], "Armorpenetration": [20],
    "Expertiserating": [21], "Defenserating": [22], "Shieldblockrating": [23], "Blockvalue": [24],
    "Dodgerating": [25], "Parryrating": [26], "Armor": [27], "Manaregeneration": [31],
    "Arcaneresistance": [32], "Fireresistance": [33], "Frostresistance": [34], "Natureresistance": [35],
    "Shadowresistance": [36], "Healthregeneration": [39],
}
MOB = {"Beasts": 1, "Demons": 2, "Dragonkin": 3, "Elementals": 4, "Giants": 5, "Humanoids": 6,
       "Mechanicals": 7, "Undead": 8}
MOB_STAT = {"Attack Power": [14, 15], "Spell Damage": [5]}
IGNORED = {"Sell Price", "DPS", "Strength Bonus", "Damage proc"}  # DPS follows from damage and speed; procs live in the sim code


def _num(s: str) -> float:
    v = float(s)
    return int(v) if v == int(v) else v


def parse_html(text: str) -> tuple[dict, list[str]]:
    """Wowhead change list HTML -> ({id: patch}, labels it could not use)."""
    out, unknown = {}, []
    for li in re.findall(r"<li>\s*<div data-markup-content-target.*?</div>\s*</li>", text, re.S):
        m = re.search(r'href="[^"]*/item=(\d+)[^"]*"[^>]*>.*?<span class="tinyicontxt">(.*?)</span>', li, re.S)
        if not m:
            continue
        iid, name = int(m.group(1)), html.unescape(m.group(2))
        p: dict = {"name": name}
        for line in re.split(r"<br\s*/?>", li)[1:]:
            line = html.unescape(re.sub(r"<[^>]+>", "", line)).strip()
            if ":" not in line or "➞" not in line:
                continue
            label, rest = (x.strip() for x in line.split(":", 1))
            new = rest.split("➞", 1)[1].strip()
            if label in IGNORED:
                continue
            if label == "Item Level":
                p["ilvl"] = int(new)
            elif label == "Damages":
                lo, hi = (int(x) for x in new.split("-"))
                p["weaponDamageMin"], p["weaponDamageMax"] = lo, hi
            elif label == "Weapon Speed":
                p["weaponSpeed"] = float(new)
            elif label in STAT:
                for s in STAT[label]:
                    p.setdefault("stats", {})[str(s)] = _num(new)
            elif (mm := re.fullmatch(r"(Attack Power|Spell Damage) against (\w+)", label)) and mm.group(2) in MOB:
                mob = str(MOB[mm.group(2)])
                for s in MOB_STAT[mm.group(1)]:
                    p.setdefault("mobStats", {}).setdefault(mob, {})[str(s)] = _num(new)
            else:
                unknown.append(f"{iid} {name}: {line}")
        out[iid] = p
    return out, unknown


def load() -> dict[int, dict]:
    if not PATCH_FILE.exists():
        return {}
    return {int(k): v for k, v in json.loads(PATCH_FILE.read_text())["items"].items()}


def row_stats(row: dict) -> dict[int, float]:
    """A mobTypeStats row's stats as {stat index: value}. Until v1.0.104 a row held {"stats": {"5": 33}}; since
    v1.0.109 it holds {"unitStats": {"stats": [0, 0, 0, 0, 0, 33]}}, a list indexed by stat."""
    if "unitStats" in row:
        return {i: v for i, v in enumerate(row["unitStats"].get("stats") or []) if v}
    return {int(k): v for k, v in (row.get("stats") or {}).items() if v}


def set_row_stat(row: dict, k: int, v: float) -> None:
    if "unitStats" in row:
        arr = row["unitStats"].setdefault("stats", [])
        arr.extend([0] * (k + 1 - len(arr)))
        arr[k] = v or 0
    else:
        st = row.setdefault("stats", {})
        if v:
            st[str(k)] = v
        else:
            st.pop(str(k), None)


def patched(it: dict, p: dict) -> dict:
    """A copy of a db.json item with the patch's values written over it."""
    it = json.loads(json.dumps(it))
    so = it.setdefault("scalingOptions", {}).setdefault("0", {})
    for k in ("ilvl", "weaponDamageMin", "weaponDamageMax"):
        if k in p:
            so[k] = p[k]
    if "weaponSpeed" in p:
        it["weaponSpeed"] = p["weaponSpeed"]
    stats = so.setdefault("stats", {})
    for k, v in p.get("stats", {}).items():
        if v:
            stats[k] = v
        else:
            stats.pop(k, None)
    for mob, st in p.get("mobStats", {}).items():
        rows = so.setdefault("mobTypeStats", [])
        row = next((r for r in rows if r.get("mobTypes") == [int(mob)]), None)
        if row is None:
            row = {"mobTypes": [int(mob)], "unitStats": {"stats": []}}  # the v1.0.109+ shape
            rows.append(row)
        for k, v in st.items():
            set_row_stat(row, int(k), v)
        if not row_stats(row):
            rows.remove(row)
    if not so.get("mobTypeStats"):
        so.pop("mobTypeStats", None)
    if it.get("weaponSpeed") and "weaponDamageMin" in so:
        so["unroundedDps"] = (so["weaponDamageMin"] + so["weaponDamageMax"]) / 2 / it["weaponSpeed"]
    return it


def apply(items: dict[int, dict]) -> set[int]:
    """Patch db.json items in place; returns the ids whose numbers actually changed."""
    changed = set()
    for iid, p in load().items():
        if iid in items:
            new = patched(items[iid], p)
            if new != items[iid]:
                items[iid] = new
                changed.add(iid)
    return changed


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("parse", help="add a saved Wowhead change list to item_patches.json")
    p.add_argument("html")
    p.add_argument("--source", required=True)
    p.add_argument("--date", default="")
    c = sub.add_parser("check", help="which patches the current WoWSims db.json still lacks")
    c.add_argument("--db", help="db.json (default: the current WoWSims release)")
    a = ap.parse_args()
    if a.cmd == "parse":
        new, unknown = parse_html(Path(a.html).read_text())
        doc = json.loads(PATCH_FILE.read_text()) if PATCH_FILE.exists() else {"sources": [], "items": {}}
        doc["sources"].append({"url": a.source, "date": a.date, "items": len(new)})
        doc["items"].update({str(k): v for k, v in new.items()})
        doc["items"] = dict(sorted(doc["items"].items(), key=lambda kv: int(kv[0])))
        PATCH_FILE.write_text(json.dumps(doc, indent=1, ensure_ascii=False) + "\n")
        print(f"{len(new)} items from {a.source} -> {PATCH_FILE} ({len(doc['items'])} in all)")
        for u in unknown:
            print("  not used:", u, file=sys.stderr)
    else:
        db_path = Path(a.db) if a.db else Path.home() / ".cache/forever-sim/current/db.json"
        items = {it["id"]: it for it in json.loads(db_path.read_text())["items"]}
        pending = apply(items)
        missing = [i for i in load() if i not in items]
        print(f"{len(pending)} of {len(load())} patches still change WoWSims {db_path.parent.resolve().name}; "
              f"{len(missing)} items are not in its database")


if __name__ == "__main__":
    main()
