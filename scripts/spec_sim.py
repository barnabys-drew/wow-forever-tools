#!/usr/bin/env python3
"""Sim ceilings for any raider whose spec WoWSims Forever can sim: their real Armory gear, the spec's preset talents,
rotation, consumables and raid buffs, against a level 63 raid boss for a given fight length.

    spec_sim.py "First Last" Retribution 255      DPS ceiling of that raider as Ret for a 255 s fight

Rogues go through forever_sim.py (their own builds and weapons); this covers the other specs the sim has:
Retribution and Protection paladin, Elemental and Enhancement shaman, Arcane mage, Fury, Arms and Protection warrior,
Balance and Feral (cat) druid, Shadow priest, every hunter build and every warlock spec (added 2026-12-16). Healers
and bear tanks have no sim: the sim has no model of how much healing a raid needed, and its bear is untested here.

A spec's own setup (ui/specs/<class>/<spec>/defaults.siml upstream) is flattened into its sections, its gear is
dropped, and the raider's gear and the fight length are written in. SIML has no overrides (a section twice is an
error), hence the flattening. Specs with no defaults.siml (mage, warrior, feral) borrow their sections from a donor
setup; a hunter build file is laid over the hunter defaults.siml; a warlock preset is a setup saved as JSON, printed to
.siml by the sim's own CLI. A setup with no encounter (Prot paladin, and so Prot warrior; the warlock presets) gets
Ret's raid boss, so the fight length is always written in.
"""
from __future__ import annotations

import hashlib
import json
import re
import subprocess
import sys
import threading
import urllib.parse
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import forever_sim as fs  # noqa: E402

SPECS_CACHE = fs.CACHE_DIR / "specs"
SPEC_DIRS = ["paladin/retribution", "paladin/protection", "shaman/elemental", "mage/dps", "warrior/dps",
             "warrior/protection", "druid/balance", "shaman/enhancement", "priest/dps", "hunter/dps",
             "druid/feralcat", "warlock/dps"]

# (class, spec as read from the log) -> how to build it
SPECS = {
    ("Paladin", "Retribution"): {"dir": "paladin/retribution", "base": "defaults.siml"},
    ("Paladin", "Protection"): {"dir": "paladin/protection", "base": "defaults.siml"},
    ("Shaman", "Elemental"): {"dir": "shaman/elemental", "base": "defaults.siml"},
    ("Mage", "Arcane"): {"dir": "mage/dps", "spec": "mage", "apl": "apls/arcane.apl.json",
                         "talents": "050205223101311531-5500003-003", "donor": "shaman/elemental/defaults.siml",
                         "distance": 20},
    # Fire: the preset Fire rotation (deepFire) and Fire talents (presets.ts 'Fire'), first played on 12-16
    ("Mage", "Fire"): {"dir": "mage/dps", "spec": "mage", "apl": "apls/deepFire.apl.json",
                       "talents": "0502052001001-55500001230133031-003", "donor": "shaman/elemental/defaults.siml",
                       "distance": 20},
    ("Warrior", "Fury"): {"dir": "warrior/dps", "spec": "dps_warrior", "apl": "apls/fury.apl.json",
                          "talents": "30303213002-050530045122100231", "donor": "paladin/retribution/defaults.siml",
                          "distance": 5},
    ("Warrior", "Arms"): {"dir": "warrior/dps", "spec": "dps_warrior", "apl": "apls/arms.apl.json",
                          "talents": "30303213132215201-55050000002-2", "donor": "paladin/retribution/defaults.siml",
                          "distance": 5},
    ("Druid", "Balance"): {"dir": "druid/balance", "base": "defaults.siml"},
    ("Shaman", "Enhancement"): {"dir": "shaman/enhancement", "base": "defaults.siml"},
    ("Priest", "Shadow"): {"dir": "priest/dps", "base": "defaults.siml"},
    # a hunter build file holds talents, rotation, pet and consumables, and the sim refuses it alone: it is laid over
    # the spec's defaults.siml, which carries the raid buffs and encounter
    ("Hunter", "Marksmanship"): {"dir": "hunter/dps", "base": "defaults.siml", "overlay": "builds/mm.siml"},
    ("Hunter", "Beast Mastery"): {"dir": "hunter/dps", "base": "defaults.siml", "overlay": "builds/bm.siml"},
    ("Hunter", "Survival"): {"dir": "hunter/dps", "base": "defaults.siml", "overlay": "builds/sv.siml"},
    ("Druid", "Feral"): {"dir": "druid/feralcat", "spec": "feral_cat_druid", "apl": "apls/adaptive.apl.siml",
                          "talents": "050021-53200032123012125001-055", "donor": "paladin/retribution/defaults.siml",
                          "distance": 5},
    # warlock presets are whole setups saved from the site as JSON: printed to .siml once, then used as a base
    ("Warlock", "Affliction"): {"dir": "warlock/dps", "base": "builds/aff_wrack.build.json"},
    ("Warlock", "Demonology"): {"dir": "warlock/dps", "base": "builds/demo_fire_brand.build.json"},
    ("Warlock", "Destruction"): {"dir": "warlock/dps", "base": "builds/destro.build.json"},
    ("Warrior", "Protection"): {"dir": "warrior/protection", "spec": "protection_warrior",
                                "apl": "apls/default.apl.json", "talents": "05-05050005-150531120300001351",
                                "donor": "paladin/protection/defaults.siml", "distance": 5},
}
# sections that belong to the spec or class, not the raid, are never borrowed from a donor
DONOR_SECTIONS = ("consumables", "buffs", "party_buffs", "raid_buffs", "debuffs", "encounter", "sim")
CLASS_ONLY_CONSUMABLES = re.compile(r"^\s*(mh_imbue|oh_imbue|mh_weapon_imbue|oh_weapon_imbue)\b.*$", re.M)


def spec_dir() -> Path:
    tag = fs.tools_dir().name
    d = SPECS_CACHE / tag
    if not all((d / s).is_dir() for s in SPEC_DIRS):
        tree = json.loads(fs.http(f"https://api.github.com/repos/{fs.REPO}/git/trees/{tag}?recursive=1"))
        for t in tree["tree"]:
            p = t["path"]
            if t["type"] == "blob" and any(p.startswith(f"ui/specs/{s}/") for s in SPEC_DIRS) \
                    and p.endswith((".siml", ".json")):
                out = d / p[len("ui/specs/"):]
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_bytes(fs.http(f"https://raw.githubusercontent.com/{fs.REPO}/{tag}/{urllib.parse.quote(p)}"))
    return d


HEADER = re.compile(r"^([a-z_]+|group \"[^\"]*\")\s*:(.*)$")


def base_siml(data: fs.Data, path: Path) -> Path:
    """A preset's .siml: the file itself, or for a setup saved as JSON (x.build.json) its printed x.build.siml."""
    if path.suffix != ".json":
        return path
    out = path.with_suffix(".siml")
    if not out.exists():
        r = subprocess.run([str(data.cli), "siml", "print", "-kind", "siml", str(path)], capture_output=True, text=True)
        if r.returncode != 0:
            raise RuntimeError(f"could not convert {path.name}: {r.stderr.strip()[-300:]}")
        out.write_text(r.stdout)
    return out


def flatten(path: Path, out: dict | None = None) -> dict:
    """{"spec", "talents", "uses" (rotation files, absolute), "sections" {name: text}} of a setup and what it uses,
    with every gear file and gear section left out."""
    out = out or {"spec": None, "talents": None, "uses": [], "sections": {}}
    cur = None
    for line in path.read_text().splitlines():
        if line.startswith("siml ") or not line.strip() and cur is None:
            continue
        if line.startswith("spec "):
            out["spec"] = out["spec"] or line.split()[1]
            cur = None
            continue
        if line.startswith("talents "):
            out["talents"] = out["talents"] or line.split('"')[1]
            cur = None
            continue
        if line.startswith("use "):
            rel = line.split('"')[1]
            target = (path.parent / rel).resolve()
            if rel.endswith(".gear.siml"):
                pass
            elif rel.endswith(".apl.siml"):
                out["uses"].append(line.replace(f'"{rel}"', f'"{target}"'))
            else:
                flatten(target, out)
            cur = None
            continue
        m = HEADER.match(line) if not line.startswith((" ", "\t", "//")) else None
        if m:
            cur = m.group(1)
            if cur in ("gear", "item_swap") or cur in out["sections"]:
                cur = "__skip__"
                continue
            out["sections"][cur] = line + "\n"
            continue
        if cur and cur != "__skip__":
            out["sections"][cur] += line + "\n"
    return out


def gear_block(data: fs.Data, ch: dict) -> str:
    rows = {fs.SLOTS[i["slot"]]: (i["id"], i.get("enchant")) for i in ch["items"] if i["slot"] in fs.SLOTS}
    return "gear:\n" + "\n".join("  " + data.gear_row(s, *rows[s]) for s in fs.SLOT_ORDER if s in rows) + "\n"


def set_length(sections: dict, seconds: float, iterations: int) -> None:
    if "encounter" not in sections:
        raise ValueError("setup has no encounter: the fight length cannot be set")
    enc = sections["encounter"]
    enc = re.sub(r"(?m)^(\s*)duration\s+\S+", rf"\g<1>duration {max(20, round(seconds))}", enc)
    enc = re.sub(r"(?m)^(\s*)duration_variation\s+\S+", r"\g<1>duration_variation 0", enc)
    sections["encounter"] = enc
    sections["sim"] = f"sim: iterations {iterations}\n"


def build(data: fs.Data, ch: dict, cls: str, spec: str, seconds: float, iterations: int = 2000,
          talents: str | None = None) -> str:
    cfg = SPECS.get((cls, spec))
    if not cfg:
        raise KeyError(f"no sim for {spec} {cls}")
    d = spec_dir() / cfg["dir"]
    if "base" in cfg:
        f = flatten(base_siml(data, d / cfg["base"]))
        if "donor" in cfg:  # only the sections the base lacks
            donor = flatten(spec_dir() / cfg["donor"])
            for sec in DONOR_SECTIONS:
                if sec not in f["sections"] and sec in donor["sections"]:
                    f["sections"][sec] = donor["sections"][sec]
        if "overlay" in cfg:
            o = flatten(d / cfg["overlay"])
            f["talents"] = o["talents"] or f["talents"]
            f["uses"] = o["uses"] or f["uses"]
            for sec, text in o["sections"].items():
                if sec != "settings" or sec not in f["sections"]:
                    f["sections"][sec] = text
                    continue
                # settings merge line by line: the build's pet and rotation lines over the defaults' race etc.
                rows = {}
                for line in (f["sections"][sec] + text).splitlines()[1:]:
                    if line.strip() and not line.startswith("settings"):
                        rows[line.split()[0]] = line
                f["sections"][sec] = "settings:\n" + "\n".join(rows.values()) + "\n"
    else:
        donor = flatten(spec_dir() / cfg["donor"])
        f = {"spec": cfg["spec"], "talents": cfg["talents"], "uses": [], "sections": {}}
        apl = d / cfg["apl"].replace(".apl.json", ".apl.siml")
        if not apl.exists():
            r = subprocess.run([str(data.cli), "siml", "print", "-kind", "apl", "-spec", cfg["spec"],
                                str(d / cfg["apl"])], capture_output=True, text=True)
            if r.returncode != 0:
                raise RuntimeError(f"could not convert {cfg['apl']}: {r.stderr.strip()[-300:]}")
            apl.write_text(r.stdout)
        f["uses"].append(f'use "{apl}"')
        f["sections"]["settings"] = (f"settings:\n  race {fs.race_word(ch.get('race'))}\n  reaction_time 150ms 350ms\n"
                                     f"  distance_from_target {cfg['distance']}\n")
        if cfg["spec"] == "mage":
            f["sections"]["settings"] += "  default_mage_armor mage_armor\n"
        if cfg["spec"] == "protection_warrior":
            f["sections"]["settings"] += "  in_front_of_target\n  tanks player1\n"
        for s in DONOR_SECTIONS:
            if s in donor["sections"]:
                f["sections"][s] = donor["sections"][s]
        f["sections"]["consumables"] = CLASS_ONLY_CONSUMABLES.sub("", f["sections"].get("consumables", ""))
    if "simple" in f["sections"] and (d / "apls/default.apl.siml").exists():
        # the command-line sim does no damage with a "simple:" rotation (Ret's own defaults sim 0 DPS): use the
        # spec's full rotation file instead
        del f["sections"]["simple"]
        if not any(".apl.siml" in u for u in f["uses"]):
            f["uses"].append(f'use "{d / "apls/default.apl.siml"}"')
    if "settings" in f["sections"] and ch.get("race"):
        f["sections"]["settings"] = re.sub(r"(?m)^(\s*)race\s+\S+", rf"\g<1>race {fs.race_word(ch['race'])}",
                                           f["sections"]["settings"])
    if "encounter" not in f["sections"]:
        # Prot paladin's defaults (and so Prot warrior, which borrows them) and the warlock setups carry no
        # encounter: without one the fight length was never set (fixed 2026-12-16). Ret's raid boss stands in.
        f["sections"]["encounter"] = flatten(spec_dir() / "paladin/retribution/defaults.siml")["sections"]["encounter"]
    if talents:
        f["talents"] = talents
    set_length(f["sections"], seconds, iterations)
    head = f"siml 1\nspec {f['spec']}\n" + (f'talents "{f["talents"]}"\n' if f["talents"] else "") \
        + "".join(u + "\n" for u in f["uses"])
    return head + "\n" + "\n".join(f["sections"].values()) + "\n" + gear_block(data, ch)


def rogue_siml(data: fs.Data, ch: dict, spec: str, seconds: float, iterations: int, talents: str | None = None) -> str:
    """A rogue on the preset build of the spec the log shows ("Subtlety Death Mark", "Asn Muti", ...), with the
    weapons the Armory shows."""
    presets = {b["name"]: b for b in data.presets()}
    want = {"Subtlety Death Mark": "Subtlety Death Mark", "Assassination": "Asn Muti", "Mutilate": "Asn Muti",
            "Combat": "Combat SS/BS"}.get(spec, spec)
    eq = {i["slot"]: i for i in ch["items"]}
    if want == "Combat SS/BS" and want not in presets:
        # since v1.0.5x Combat is two presets: Backstab with a dagger in the main hand, Sinister Strike otherwise
        dagger = (data.items.get(eq["MAIN_HAND"]["id"]) or {}).get("weaponType") == 2
        want = "Combat BS" if dagger else "Combat SS"
    if want not in presets:
        raise KeyError(f"no rogue preset for {spec}")
    mh = fs.Weapon(data, eq["MAIN_HAND"]["id"], eq["MAIN_HAND"].get("enchant"), "")
    oh = fs.Weapon(data, eq["OFF_HAND"]["id"], eq["OFF_HAND"].get("enchant"), "")
    s = fs.build_siml(data, ch, talents or presets[want]["talents"], presets[want]["backstab"][0], mh, oh, iterations)
    return s.replace("  duration 180\n", f"  duration {max(20, round(seconds))}\n") \
            .replace("  duration_variation 5\n", "  duration_variation 0\n")


def simmable(cls: str, spec: str) -> bool:
    return cls == "Rogue" or (cls, spec) in SPECS


_ARMORY: dict = {}
_DATA: dict = {}
_LOCK = threading.RLock()

# ---------------------------------------------------------------- talents

# For a rogue the spec comes from the casts in the log, not the Armory (which can show a PvP spec), so its Armory
# talents are used only when they hold the spec's signature talent.
SIGNATURE = {("Rogue", "Subtlety Death Mark"): "Death Mark", ("Rogue", "Assassination"): "Mutilate",
             ("Rogue", "Mutilate"): "Mutilate"}


def class_trees(cls: str) -> list:
    """The class's three talent trees as the sim has them (ui/sim/talents/trees/<class>.json), cached."""
    tag = fs.tools_dir().name
    f = SPECS_CACHE / tag / "trees" / f"{cls.lower()}.json"
    with _LOCK:  # two raiders of a class are simmed at once: one download, written whole
        if not f.exists():
            raw = fs.http(f"https://raw.githubusercontent.com/{fs.REPO}/{tag}/ui/sim/talents/trees/{cls.lower()}.json")
            json.loads(raw)
            f.parent.mkdir(parents=True, exist_ok=True)
            tmp = f.with_suffix(".part")
            tmp.write_bytes(raw)
            tmp.replace(f)
        t = json.loads(f.read_text())
    return t.get("trees", t) if isinstance(t, dict) else t


def tree_spent(trees: list, talents: list[dict]) -> list[int]:
    ranks = {t["talentId"]: t["rank"] for t in talents}
    return [sum(min(ranks.get(t.get("definitionId"), 0), t["maxPoints"]) for t in tr["talents"]) for tr in trees]


def talent_string(trees: list, talents: list[dict]) -> str:
    ranks = {t["talentId"]: t["rank"] for t in talents}
    parts = ["".join(str(min(ranks.get(t.get("definitionId"), 0), t["maxPoints"])) for t in tr["talents"]).rstrip("0")
             for tr in trees]
    while parts and not parts[-1]:
        parts.pop()
    return "-".join(parts)


def pick_talents(ch: dict, cls: str, spec: str, preset: str | None) -> tuple[str | None, dict]:
    """(talent string to sim or None for the spec's preset, what was used and why). The raider's own Armory talents
    when the tree with most points is the spec played (and, for a rogue, the spec's signature talent is in), else
    the preset."""
    info = {"source": "preset", "why": ""}
    talents = ch.get("talents") or []
    trees = class_trees(cls)
    spent = tree_spent(trees, talents)
    pts = "/".join(map(str, spent))
    if not any(spent):
        info["why"] = "no talents on the Armory"
        return None, info
    names = [tr["name"] for tr in trees]
    want = next((n for n in names if spec.startswith(n)), None) or ("Assassination" if spec == "Mutilate" else None)
    main = names[spent.index(max(spent))]
    info["armory"] = pts
    if want is None:
        info["why"] = f"could not tell which tree {spec} is (Armory shows {pts})"
        return None, info
    if main != want:
        info["why"] = f"the Armory spec ({pts}) is mostly {main}, not {want}"
        return None, info
    sig = SIGNATURE.get((cls, spec))
    if sig:
        ranks = {t["talentId"]: t["rank"] for t in talents}
        if not any(ranks.get(t.get("definitionId"), 0) >= 1 and t["fancyName"] == sig for tr in trees for t in tr["talents"]):
            info["why"] = f"the Armory spec ({pts}) has no {sig}, so it is not the {spec} build played"
            return None, info
    string = talent_string(trees, talents)
    if string == preset:
        info.update(source="own", why="their Armory talents, the same as the preset", points=pts)
    else:
        info.update(source="own", why="their Armory talents", points=pts)
    return string, info


# ---------------------------------------------------------------- consumables and buffs from the log

# Well Fed auras have no item behind them in the sim's database, so each stands for a food with the same kind of
# effect (Well Fed healing and stamina have none that matters to damage, so they sim as no food).
FOOD_LIKE = {1248420: "swiftstrike_steak", 1249519: "mightfish_steak", 1248422: "smoked_desert_dumplings",
             1249520: "baked_salmon"}
# raid_buffs / buffs / party_buffs flags by the buff column the raid report tracks
RAID_FLAGS = {"Fortitude": "power_word_fortitude", "Mark": "mark_of_the_wild", "Intellect": "arcane_intellect",
              "Spirit": "prayer_of_spirit"}
BLESS_FLAGS = {"Kings": "greater_blessing_of_kings", "Might": "greater_blessing_of_might",
               "Wisdom": "greater_blessing_of_wisdom"}
HEADMASTERS = 18264


def _data() -> fs.Data:
    d = fs.tools_dir()
    with _LOCK:
        return _data_locked(d)


def _data_locked(d: Path) -> fs.Data:
    if d not in _DATA:
        data = fs.Data(d)
        db = json.loads((d / "db.json").read_text())
        data.by_buff, data.by_name = {}, {}
        for c in db["consumables"]:
            data.by_name.setdefault(c["name"].lower(), c)
            for e in c.get("itemEffects", []):
                data.by_buff.setdefault(e.get("buffId"), []).append(c)
        _DATA[d] = data
    return _DATA[d]


def sim_consumable(data: fs.Data, aid: int, display: str) -> tuple[str | None, str]:
    """(SIML name, why not) for a consumable aura id from the log: through the item whose use gives that buff."""
    cands = data.by_buff.get(aid, [])
    pick = next((c for c in cands if c["name"].lower() == display.lower()), None) or data.by_name.get(display.lower()) \
        or (cands[0] if cands else None)
    if not pick:
        return None, "not in the sim's database"
    if pick.get("type") == 1:
        return None, "a potion"
    name = data.item_name.get(pick["id"])
    return (name, "") if name else (None, "no SIML name")


def _entries(body: str) -> list[str]:
    return [t.strip() for t in re.split(r"[,\n]", body) if t.strip()]


def adjust(siml: str, setup: dict) -> tuple[str, dict]:
    """The sim text with the raider's consumables and buffs in place of the preset's. Only what the log can show is
    touched: flask, elixirs, food and the consumables that leave an aura; class buffs the raider did not have at the
    pull are taken out. Everything else (potions, imbues, totems, shouts, boss debuffs, items the log cannot see
    such as juju) stays as the preset has it. Returns (text, what was assumed)."""
    data = _data()
    said = {"flask": None, "elixir": [], "food": None, "extra": [], "missing": [], "headmasters": False, "skipped": [], "boss_debuffs": []}
    got = {"flask": [], "elixir": [], "extra": []}
    for slot in got:
        for aid, display in setup.get(slot, []):
            if aid == HEADMASTERS:
                said["headmasters"] = True
                continue
            nm, why = sim_consumable(data, aid, display)
            if nm:
                got[slot].append(nm)
            else:
                said["skipped"].append(f"{display} ({why})")
    for aid, display in setup.get("food", []):
        if aid in FOOD_LIKE:
            said["food"] = FOOD_LIKE[aid]
        else:
            said["skipped"].append(f"{display} (no damage effect)")
    buffs = setup.get("buffs", {})
    out, cur = [], None
    for line in siml.split("\n"):
        m = re.match(r'^([a-z_]+):(.*)$', line)
        if m and not line.startswith(" "):
            cur = m.group(1)
            out.append([cur, [line]])
        elif cur is None:
            out.append([None, [line]])
        else:
            out[-1][1].append(line)
    blocks = {n: "\n".join(ls) for n, ls in out if n}
    rebuilt = []
    for name, ls in out:
        text = "\n".join(ls)
        if name == "consumables":
            keys, order = {}, []
            for ln in ls[1:]:
                if ln.startswith("  ") and not ln.startswith("    "):
                    k, _, v = ln.strip().partition(" ")
                    keys[k] = _entries(v)
                    order.append(k)
                elif ln.strip() and order:
                    keys[order[-1]] += _entries(ln)
            if "flask" in setup:
                keys.pop("flask", None)
                if got["flask"]:
                    keys["flask"] = got["flask"][:1]
                said["flask"] = keys.get("flask", [None])[0]
            if "food" in setup:
                keys.pop("food", None)
                if said["food"]:
                    keys["food"] = [said["food"]]
            if "elixir" in setup:
                keys.pop("elixir", None)
                if got["elixir"]:
                    keys["elixir"] = got["elixir"]
                said["elixir"] = got["elixir"]
            if got["extra"]:
                keys["extra"] = list(dict.fromkeys(keys.get("extra", []) + got["extra"]))
                said["extra"] = got["extra"]
            order = [k for k in order if k in keys] + [k for k in keys if k not in order]
            text = "consumables:\n" + "\n".join(f"  {k} {', '.join(keys[k])}" for k in order)
        elif name == "debuffs" and setup.get("boss_debuffs"):
            toks = _entries(ls[0].split(":", 1)[1] + "\n" + "\n".join(ls[1:]))
            add = [d for d in setup["boss_debuffs"] if d not in toks]
            said["boss_debuffs"] = add
            text = "debuffs:\n" + "\n".join("  " + t for t in toks + add)
        elif name in ("buffs", "raid_buffs", "party_buffs"):
            toks = _entries(ls[0].split(":", 1)[1] + "\n" + "\n".join(ls[1:]))
            flags = {"buffs": BLESS_FLAGS, "raid_buffs": RAID_FLAGS}.get(name, {})
            keep = []
            for t in toks:
                col = next((c for c, f in flags.items() if t.split()[0] == f), None)
                if col and col in buffs and not buffs[col]:
                    said["missing"].append(col)
                    continue
                keep.append(t)
            if name == "party_buffs" and said["headmasters"] and "headmasters_charge" not in keep:
                keep.append("headmasters_charge")
            text = f"{name}:\n" + "\n".join("  " + t for t in keep) if keep else None
        if text is not None:
            rebuilt.append(text)
    if setup.get("boss_debuffs") and "debuffs" not in blocks:
        said["boss_debuffs"] = list(setup["boss_debuffs"])
        rebuilt.append("debuffs:\n" + "\n".join("  " + t for t in setup["boss_debuffs"]))
    if said["headmasters"] and "party_buffs" not in blocks:
        rebuilt.append("party_buffs:\n  headmasters_charge")
    return "\n".join(rebuilt), said




def ceiling_detail(name: str, cls: str, spec: str, seconds: float, iterations: int = 2000, region: str = "us",
                   setup: dict | None = None, swap: dict | None = None, ch: dict | None = None) -> dict:
    """{"dps", "assumed"}: the raider's DPS ceiling as that spec for a fight of that length, with their own Armory
    talents when they are plausibly the spec played, and with `setup` (consumables and class buffs they had, from
    the log) in place of the preset's. `assumed` says what was used. `swap` ({Armory slot: item id}, e.g.
    {"TRINKET_2": 13968}) sims the raider with those items in place of their own; a weapon keeps the raider's enchant
    on that slot, so the number is the item's alone (raid report gear suggestions)."""
    data = _data()
    slug = "-".join(name.replace("-", " ").split()[:2]).lower()
    if ch is None:   # `ch` given: gear from elsewhere (a Warcraft Logs ranking, boss_factor.py), not the Armory
        if slug not in _ARMORY:
            _ARMORY[slug] = fs.fetch_armory_page(region, slug)
        ch = _ARMORY[slug]
    if not ch:
        raise RuntimeError(f"no Armory data for {name}")
    if swap:
        own = {i["slot"]: i for i in ch["items"]}
        items = [i for i in ch["items"] if i["slot"] not in swap]
        for slot, iid in swap.items():
            ench = own.get(slot, {}).get("enchant") if slot in ("MAIN_HAND", "OFF_HAND", "RANGED") else None
            items.append({"slot": slot, "id": int(iid), **({"enchant": ench} if ench else {})})
        ch = {**ch, "items": items}
    preset = None
    if cls == "Rogue":
        want = {"Subtlety Death Mark": "Subtlety Death Mark", "Assassination": "Asn Muti", "Mutilate": "Asn Muti",
                "Combat": "Combat SS/BS"}.get(spec, spec)
        preset = next((b["talents"] for b in data.presets() if b["name"] == want), None)
    else:
        cfg = SPECS[(cls, spec)]
        preset = cfg.get("talents") or flatten(base_siml(data, spec_dir() / cfg["dir"]
                                                         / cfg.get("overlay", cfg["base"])))["talents"]
    talents, tinfo = pick_talents(ch, cls, spec, preset)
    siml = rogue_siml(data, ch, spec, seconds, iterations, talents) if cls == "Rogue" else \
        build(data, ch, cls, spec, seconds, iterations, talents)
    assumed = {"talents": {**tinfo, "string": talents or preset}}
    if setup:
        siml, said = adjust(siml, setup)
        assumed.update(said)
    wd = fs.CACHE_DIR / "runs" / "spec"
    wd.mkdir(parents=True, exist_ok=True)
    tag = f"{slug}-{spec.lower().replace(' ', '')}-{round(seconds)}-{hashlib.sha1(json.dumps([setup, swap], sort_keys=True).encode()).hexdigest()[:6]}"
    return {"dps": fs.run_sim(data, siml, wd, tag), "assumed": assumed}


def ceiling(name: str, cls: str, spec: str, seconds: float, iterations: int = 2000, region: str = "us",
            setup: dict | None = None) -> float:
    return ceiling_detail(name, cls, spec, seconds, iterations, region, setup)["dps"]


if __name__ == "__main__":
    if len(sys.argv) != 4:
        print(__doc__)
        sys.exit(2)
    who, spec_name, secs = sys.argv[1], sys.argv[2], float(sys.argv[3])
    # "Paladin Protection" or "Protection" (the class is then guessed: give it when two classes share the spec)
    first, _, rest = spec_name.partition(" ")
    cls, spec_name = (first, rest) if first in {"Rogue", "Paladin", "Shaman", "Mage", "Warrior", "Druid", "Priest", "Hunter", "Warlock"} and rest \
        else ("", spec_name)
    cls = cls or next((c for c, s in SPECS if s == spec_name), "Rogue")
    print(f"{who} as {spec_name} {cls}, {secs:.0f}s: {ceiling(who, cls, spec_name, secs, 1000):.0f} DPS ceiling")
