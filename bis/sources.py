"""Where Forever's raid items drop: raid and boss for every item in AtlasLootClassic's Forever loot tables, tier pieces
through the token that buys them. WoWSims' db.json has no source for most Forever-made items ("source not in the
data yet"), and AtlasLoot, installed in the game, does.

    from sources import load; src = load()   # {item id: {"raid", "boss", "token"?}}

Parsed once from the AddOns folder and cached in ~/.cache/forever-sim/bis/sources.json, so pages build without the
game installed. AtlasLoot is a third-party addon: its files are read in place, never copied into this repo.
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

ADDONS = Path(os.environ.get("FOREVER_ADDONS",
                             "/mnt/d/Battle.net/World of Warcraft/_forever_/Interface/AddOns"))
CACHE = Path.home() / ".cache/forever-sim/bis/sources.json"
# the raids live now, AtlasLoot's key -> the name the raid report uses
RAIDS = {"MountHyjal": "Hyjal Summit", "BarrowDeepsRaid": "Barrow Deeps", "OnyxiasLairNew": "Onyxia's Lair"}


def parse() -> dict[int, dict]:
    data = (ADDONS / "AtlasLootClassic_DungeonsAndRaids/data.lua").read_text(errors="replace")
    tokens = (ADDONS / "AtlasLootClassic/Data/Token.lua").read_text(errors="replace")
    out: dict[int, dict] = {}
    token_src: dict[int, dict] = {}
    raid = boss = None
    for line in data.splitlines():
        m = re.match(r'^data\["([^"]+)"\]', line)
        if m:
            raid, boss = RAIDS.get(m.group(1)), None
            continue
        if not raid:
            continue
        m = re.match(r'^\t\t\tname = (?:AL\[)?"([^"]+)"', line)
        if m:
            boss = m.group(1)
            continue
        if boss and re.match(r'^\t\t\tspecialType = "rare"', line):
            boss += " (rare spawn)"
            continue
        m = re.match(r"^\s*\{ \d+, (\d+) \},\s*--\s*(.*)$", line)
        if m and boss:
            iid, note = int(m.group(1)), m.group(2)
            row = {"raid": raid, "boss": boss}
            if "(token)" in note:
                token_src[iid] = {**row, "token": note.replace("(token)", "").strip()}
            out.setdefault(iid, row)
    for m in re.finditer(r"^\s*\[(\d+)\] = \{([^}]*)\}", tokens, re.M):
        tid = int(m.group(1))
        if tid not in token_src:
            continue
        for piece in re.findall(r"\b(\d{5,})\b", m.group(2)):
            out.setdefault(int(piece), token_src[tid])
    return out


def load() -> dict[int, dict]:
    try:
        src = parse()
        CACHE.parent.mkdir(parents=True, exist_ok=True)
        CACHE.write_text(json.dumps(src))
        return src
    except OSError:
        if CACHE.exists():
            return {int(k): v for k, v in json.loads(CACHE.read_text()).items()}
        return {}


if __name__ == "__main__":
    s = load()
    print(len(s), "items;", sum(1 for v in s.values() if "token" in v), "through tokens")
    for k in (278946, 280455, 278981, 278218):
        print(k, s.get(k))
