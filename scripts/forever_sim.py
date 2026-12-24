#!/usr/bin/env python3
"""Pull a WoW Forever rogue from the Blizzard Armory and sim every WoWSims preset build on that gear.

Commands:
  setup     download the newest wowsimcli release (checksum-verified) and the matching rogue presets
  fetch     pull the character's equipped gear and active talents from the Armory into character.json
  analyze   sim every preset build (plus your current talents) on every legal weapon pair you own,
            rank them, and price +1% hit / +1% crit / +20 AP for the best setup and for yours

Config lives in ~/.config/forever-sim/:
  config.toml      region, character ("First Last"), bag_weapons (weapons in your bags, which the
                   Armory cannot see), e.g. "Ebon Hilt of Marduk + Fiery Weapon"
  battlenet.env    BLIZZARD_CLIENT_ID=... / BLIZZARD_CLIENT_SECRET=... (chmod 600), from
                   https://develop.battle.net/access/clients
Cache (tools, character, results) lives in ~/.cache/forever-sim/.

Standard library only. The sim itself is wowsims/forever's own wowsimcli; this script only builds its input.
"""

from __future__ import annotations

import argparse
import base64
import datetime as dt
import hashlib
import io
import itertools
import json
import os
import re
import subprocess
import sys
import tomllib
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import item_patches  # noqa: E402

REPO = "wowsims/forever"
CONF_DIR = Path(os.environ.get("FOREVER_SIM_CONFIG", Path.home() / ".config/forever-sim"))
CACHE_DIR = Path(os.environ.get("FOREVER_SIM_CACHE", Path.home() / ".cache/forever-sim"))
UA = "forever-sim/1.0"

# Files read from the wowsims repo at the release tag, so the presets match the binary.
SOURCE_FILES = {
    "presets.ts": "ui/specs/rogue/dps/presets.ts",
    "default.apl.json": "ui/specs/rogue/dps/apls/default.apl.json",
    "rogue_talents.json": "ui/sim/talents/trees/rogue.json",
    "names.json": "sim/siml/names.json",
    "db.json": "assets/database/db.json",
}

SLOTS = {
    "HEAD": "head", "NECK": "neck", "SHOULDER": "shoulder", "BACK": "back", "CHEST": "chest",
    "WRIST": "wrist", "HANDS": "hands", "WAIST": "waist", "LEGS": "legs", "FEET": "feet",
    "FINGER_1": "finger1", "FINGER_2": "finger2", "TRINKET_1": "trinket1", "TRINKET_2": "trinket2",
    "MAIN_HAND": "main_hand", "OFF_HAND": "off_hand", "RANGED": "ranged",
}
SLOT_ORDER = list(SLOTS.values())

HAND_MAIN, HAND_ONE, HAND_OFF = 1, 2, 3
WEAPON_TYPES = {1: "Axe", 2: "Dagger", 3: "Fist", 4: "Mace", 9: "Sword"}

# What the sim's rogue page sets by default (ui/specs/rogue/dps/spec.ts and presets.ts), against the
# raid target the other Forever specs' defaults.siml use.
SETUP_BODY = """
consumables:
  food swiftstrike_steak
  conjured thistle_tea
  mh_imbue dense_weightstone
  oh_imbue dense_sharpening_stone
  mh_weapon_imbue instant_poison_vi
  oh_weapon_imbue deadly_poison_iv
  extra juju_might, ground_scorpok_assay, dragonbreath_chili
  elixir elixir_of_the_mongoose, elixir_of_greater_fortitude, elixir_of_greater_strength
  offensive_pot major_frenzy_potion

buffs:
  greater_blessing_of_kings
  greater_blessing_of_might 1

raid_buffs:
  mark_of_the_wild, power_word_fortitude, windfury_totem, leader_of_the_pack
  strength_of_earth_totem 1
  grace_of_air_totem 1
  battle_shout 1

debuffs:
  curse_of_recklessness, gift_of_arthas, sunder_armor, curse_of_elements

encounter:
  duration 180
  duration_variation 5
  execute_proportion_20 0.2
  execute_proportion_35 0.35
  targets(id=31146,
      name="Raid Target",
      level=63,
      mob_type=dragonkin,
      stats(attack_power=320, block_value=54, armor=3731, health=1428900),
      min_base_damage=2601,
      damage_spread=0.5,
      swing_speed=2,
      parry_haste,
      can_crush)
"""

STAT_PROBES = [  # label, siml stats(...) body
    ("+1% hit", "hit_rating=10"),
    ("+1% crit", "crit_rating=14"),
    ("+20 attack power", "attack_power=20"),
]


def die(msg: str) -> None:
    print(f"error: {msg}", file=sys.stderr)
    sys.exit(1)


def http(url: str, *, data: bytes | None = None, headers: dict | None = None) -> bytes:
    req = urllib.request.Request(url, data=data, headers={"User-Agent": UA, **(headers or {})})
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.read()


# ---------------------------------------------------------------- tools


def tools_dir() -> Path:
    cur = CACHE_DIR / "current"
    if not cur.exists():
        die("the sim is not set up yet: run `forever_sim.py setup`")
    return cur.resolve()


def cmd_setup(args) -> None:
    rel = json.loads(http(f"https://api.github.com/repos/{REPO}/releases/latest"))
    tag = rel["tagName"] if "tagName" in rel else rel["tag_name"]
    dest = CACHE_DIR / tag
    if (dest / "wowsimcli").exists() and (dest / "default.apl.siml").exists() and not args.force:
        print(f"wowsimcli {tag} already set up at {dest}")
    else:
        dest.mkdir(parents=True, exist_ok=True)
        assets = {a["name"]: a["browser_download_url"] for a in rel["assets"]}
        zname = "wowsimcli_linux_amd64.zip"
        sums = http(assets["checksums.txt"]).decode()
        want = next((line.split()[0] for line in sums.splitlines() if line.endswith(zname)), None)
        if not want:
            die(f"{zname} is not in the release checksums")
        blob = http(assets[zname])
        if hashlib.sha256(blob).hexdigest() != want:
            die(f"{zname} failed its sha256 check")
        with zipfile.ZipFile(io.BytesIO(blob)) as z:
            (dest / "wowsimcli").write_bytes(z.read("wowsimcli"))
        (dest / "wowsimcli").chmod(0o755)
        for local, path in SOURCE_FILES.items():
            (dest / local).write_bytes(http(f"https://raw.githubusercontent.com/{REPO}/{tag}/{path}"))
        apl = subprocess.run(
            [str(dest / "wowsimcli"), "siml", "print", "-kind", "apl", "-spec", "rogue", str(dest / "default.apl.json")],
            capture_output=True, text=True, check=True,
        ).stdout
        (dest / "default.apl.siml").write_text(apl)
        print(f"set up wowsimcli {tag} in {dest}")
    cur = CACHE_DIR / "current"
    if cur.is_symlink() or cur.exists():
        cur.unlink()
    cur.symlink_to(tag)


# ---------------------------------------------------------------- config + armory


def load_config() -> dict:
    p = CONF_DIR / "config.toml"
    return tomllib.loads(p.read_text()) if p.exists() else {}


def load_creds() -> tuple[str, str]:
    env = dict(os.environ)
    p = CONF_DIR / "battlenet.env"
    if p.exists():
        for line in p.read_text().splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.split("=", 1)
                env.setdefault(k.strip(), v.strip().strip('"').strip("'"))
    cid, sec = env.get("BLIZZARD_CLIENT_ID"), env.get("BLIZZARD_CLIENT_SECRET")
    if not cid or not sec:
        die(f"no Battle.net API credentials: put BLIZZARD_CLIENT_ID and BLIZZARD_CLIENT_SECRET in {p}")
    return cid, sec


def armory_get(token: str, region: str, path: str) -> dict | None:
    q = urllib.parse.urlencode({"namespace": f"profile-forever-{region}", "locale": "en_US"})
    try:
        return json.loads(http(f"https://{region}.api.blizzard.com{path}?{q}", headers={"Authorization": f"Bearer {token}"}))
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise


def trim_character(summary: dict, equipment: dict, specs: dict) -> dict:
    """The same trim as wowsims' armory worker (workers/armory/src/character.ts)."""
    items = []
    for it in equipment.get("equipped_items") or []:
        ench = next(
            (e["enchantment_id"] for e in it.get("enchantments") or []
             if (e.get("enchantment_slot") or {}).get("id", 0) == 0),
            None,
        )
        row = {"slot": it["slot"]["type"], "id": it["item"]["id"]}
        if ench:
            row["enchant"] = ench
        items.append(row)
    groups = specs.get("specialization_groups") or []
    active = next((g for g in groups if g.get("is_active")), groups[0] if groups else {})
    talents = [
        {"talentId": (t.get("talent") or {}).get("id", 0), "rank": t.get("talent_rank", 1)}
        for s in active.get("specializations") or [] for t in s.get("talents") or []
    ]
    return {
        "name": f"{summary.get('name', '')} {summary.get('surname', '')}".strip(),
        "level": summary.get("level"),
        "class": (summary.get("character_class") or {}).get("name") or (summary.get("character_class") or {}).get("id"),
        "race": (summary.get("race") or {}).get("name", ""),
        "items": items,
        "talents": talents,
        "fetched": "Armory, pulled " + dt.datetime.now().isoformat(sep=" ", timespec="minutes"),
    }


ARMORY_PAGE = "https://worldofwarcraft.blizzard.com/en-{lang}/forever/{region}/armory/character/{slug}"
PAGE_SLOTS = {"head": "HEAD", "neck": "NECK", "shoulder": "SHOULDER", "back": "BACK", "chest": "CHEST",
              "wrist": "WRIST", "hand": "HANDS", "waist": "WAIST", "leg": "LEGS", "foot": "FEET",
              "leftFinger": "FINGER_1", "rightFinger": "FINGER_2", "leftTrinket": "TRINKET_1",
              "rightTrinket": "TRINKET_2", "weapon": "MAIN_HAND", "offhand": "OFF_HAND", "ranged": "RANGED"}


def fetch_armory_page(region: str, slug: str) -> dict | None:
    """The public Armory page, no API keys: it embeds the profile as `var characterProfileInitialState = {...}`."""
    lang = "gb" if region == "eu" else "us"
    url = ARMORY_PAGE.format(lang=lang, region=region, slug=urllib.parse.quote(slug))
    html = http(url, headers={"User-Agent": "Mozilla/5.0 (forever-sim)"}).decode("utf-8", "replace")
    marker = "var characterProfileInitialState = "
    at = html.find(marker)
    if at < 0:
        return None
    state, _ = json.JSONDecoder().raw_decode(html[at + len(marker):])
    c = state.get("character") or {}
    if not c.get("gear"):
        return None
    items = []
    for key, slot in PAGE_SLOTS.items():
        it = (c["gear"] or {}).get(key)
        if not it:
            continue
        row = {"slot": slot, "id": it["id"]}
        # The permanent enchant is the one that is not a temporary weapon coating (poison, oil, stone).
        perm = [e for e in it.get("enchantments") or []
                if (e.get("enchantment_slot") or {}).get("id", 0) == 0]
        if perm and perm[0].get("enchantment_id"):
            row["enchant"] = perm[0]["enchantment_id"]
        items.append(row)
    talents = [{"talentId": t["id"], "rank": t.get("rank", 1)} for s in c.get("specs") or [] for t in s.get("talents") or []]
    stamp = (c.get("lastUpdatedTimestamp") or {}).get("iso8601", "")
    return {
        "name": f"{c.get('name', '')} {c.get('surname', '')}".strip(),
        "level": c.get("level"),
        "class": (c.get("class") or {}).get("name"),
        "race": (c.get("race") or {}).get("name", ""),
        "items": items,
        "talents": talents,
        "fetched": f"Armory page {url}, snapshot {stamp}, pulled " + dt.datetime.now().isoformat(sep=" ", timespec="minutes"),
    }


def cmd_fetch(args) -> dict:
    cfg = load_config()
    region = (args.region or cfg.get("region") or "us").lower()
    name = args.character or cfg.get("character")
    if not name:
        die(f"no character: pass --character 'First Last' or set character in {CONF_DIR / 'config.toml'}")
    parts = [p for p in re.split(r"[\s-]+", name) if p]
    if len(parts) != 2:
        die("a WoW Forever character is a first and a last name, e.g. 'First Last'")
    slug = "-".join(parts).lower()
    have_keys = (CONF_DIR / "battlenet.env").exists() or os.environ.get("BLIZZARD_CLIENT_ID")
    if not have_keys or getattr(args, "page", False):
        ch = fetch_armory_page(region, slug)
        if ch is None:
            die(f"the Armory page for '{name}' ({region}) has no character data: it appears after the character "
                "logs out (level 10+), and may need Account Settings -> Privacy -> Community Sites and Apps on.")
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        (CACHE_DIR / "character.json").write_text(json.dumps(ch, indent=1))
        print(f"fetched {ch['name']} (level {ch['level']} {ch['race']}) from the Armory page: {len(ch['items'])} items, "
              f"{len(ch['talents'])} talents -> {CACHE_DIR / 'character.json'}")
        return ch
    cid, sec = load_creds()
    tok = json.loads(http(
        "https://oauth.battle.net/token", data=b"grant_type=client_credentials",
        headers={"Authorization": "Basic " + base64.b64encode(f"{cid}:{sec}".encode()).decode(),
                 "Content-Type": "application/x-www-form-urlencoded"},
    ))["access_token"]
    base = f"/profile/wow/character/{urllib.parse.quote(slug)}"
    summary = armory_get(tok, region, base)
    if summary is None:
        die(f"the Armory has no character '{name}' in {region}. It appears after the character logs out "
            "(level 10+), and may need Account Settings -> Privacy -> Community Sites and Apps turned on.")
    equipment = armory_get(tok, region, base + "/equipment") or {}
    specs = armory_get(tok, region, base + "/specializations") or {}
    ch = trim_character(summary, equipment, specs)
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    (CACHE_DIR / "character.json").write_text(json.dumps(ch, indent=1))
    print(f"fetched {ch['name']} (level {ch['level']} {ch['race']}): {len(ch['items'])} items, "
          f"{len(ch['talents'])} talents -> {CACHE_DIR / 'character.json'}")
    return ch


# ---------------------------------------------------------------- sim data


class Data:
    def __init__(self, d: Path):
        self.dir = d
        self.cli = d / "wowsimcli"
        names = json.loads((d / "names.json").read_text())
        self.item_name = {v: k for k, v in names["items"].items()}
        self.enchants = names["enchants"]  # name -> {effectId, slots}
        db = json.loads((d / "db.json").read_text())
        self.items = {it["id"]: it for it in db["items"]}
        # Blizzard's item changes WoWSims does not have yet (item_patches.json): self.items carries the new numbers,
        # self.orig_items WoWSims' own, and run_sim sims the difference.
        self.orig_items = dict(self.items)
        self.patched = item_patches.apply(self.items)
        self.items_by_name = {it["name"].lower(): it for it in self.items.values()}
        self.trees = json.loads((d / "rogue_talents.json").read_text())
        if isinstance(self.trees, dict):
            self.trees = self.trees.get("trees", self.trees)
        self.version = d.name

    def enchant_for(self, effect_id: int, slot: str) -> str | None:
        fits = [n for n, e in self.enchants.items() if e["effectId"] == effect_id and slot in e.get("slots", [])]
        return sorted(fits)[0] if fits else None

    def enchant_by_name(self, text: str) -> int:
        snake = re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")
        for cand in (snake, f"weapon_{snake}"):
            if cand in self.enchants:
                return self.enchants[cand]["effectId"]
        if text.strip().isdigit():
            return int(text)
        die(f"unknown enchant '{text}'")

    def item_by_ref(self, ref: str | int) -> dict:
        if isinstance(ref, int) or str(ref).strip().isdigit():
            it = self.items.get(int(ref))
        else:
            it = self.items_by_name.get(str(ref).strip().lower())
        if not it:
            die(f"unknown item '{ref}'")
        return it

    def gear_row(self, slot: str, item_id: int, enchant: int | None) -> str:
        name = self.item_name.get(item_id)
        ench = self.enchant_for(enchant, slot) if enchant else None
        if name and (ench or not enchant):
            return f"{slot:<10} {name}" + (f" + {ench}" if ench else "")
        raw = {"id": item_id, **({"enchant": enchant} if enchant else {})}
        return f"{slot:<10} `{json.dumps(raw, separators=(',', ':'))}`"

    def talent_string(self, talents: list[dict]) -> str:
        ranks = {t["talentId"]: t["rank"] for t in talents}
        parts = []
        for tree in self.trees:
            digits = "".join(str(min(ranks.get(t.get("definitionId"), 0), t["maxPoints"])) for t in tree["talents"])
            parts.append(digits.rstrip("0"))
        while parts and not parts[-1]:
            parts.pop()
        return "-".join(parts)

    def tree_points(self, s: str) -> str:
        return "/".join(str(sum(int(c) for c in p)) for p in (s.split("-") + ["", "", ""])[:3])

    def presets(self) -> list[dict]:
        src = (self.dir / "presets.ts").read_text()
        talents = {
            m.group(1): m.group(3)
            for m in re.finditer(r"export const (TALENTS_\w+) = \{\s*name: '([^']*)',\s*data: SavedTalents\.create\(\{\s*talentsString: '([^']*)'", src)
        }
        builds = []
        # Until v1.0.104 a build was makePresetBuild('Subtlety Death Mark', {talents, rotation, gear}); since v1.0.109
        # it is makePresetBuild('Pre-raid' or 'BiS', {group: 'Subtlety Death Mark', talents, ...}), one of each per
        # group, and some groups were renamed. The pre-raid one of each group keeps the old build name.
        renamed = {"Mutilate": "Asn Muti", "Combat Sinister Strike": "Combat SS", "Combat Backstab": "Combat BS"}
        seen = set()
        for m in re.finditer(r"makePresetBuild\('([^']+)', \{\s*(?:group: '([^']+)',\s*)?talents: (\w+),\s*"
                             r"rotation: (\w+),\s*gear: (\w+)", src):
            label, group, tal, rot, gear = m.groups()
            name = renamed.get(group, group) if group else label
            if name in seen:
                continue
            seen.add(name)
            builds.append({
                "name": name,
                "talents": talents[tal],
                "backstab": [rot == "SIMPLE_BACKSTAB_BUILD_ROTATION"],
                "preset_gear": gear,
            })
        if not builds:
            die("found no preset builds in presets.ts; the sim's preset format may have changed")
        return builds


# ---------------------------------------------------------------- weapons


class Weapon:
    def __init__(self, data: Data, item_id: int, enchant: int | None, source: str):
        it = data.items.get(item_id) or {}
        self.id, self.enchant, self.source = item_id, enchant, source
        self.name = it.get("name", str(item_id))
        self.hand = it.get("handType", 0)
        self.kind = WEAPON_TYPES.get(it.get("weaponType", 0), "?")
        self.speed = it.get("weaponSpeed", 0)
        self.unique = bool(it.get("unique"))

    def label(self) -> str:
        return f"{self.name} ({self.kind} {self.speed:.1f})"


def weapon_pairs(weapons: list[Weapon]) -> list[tuple[Weapon, Weapon]]:
    pairs = []
    for i, mh in enumerate(weapons):
        if mh.hand not in (HAND_MAIN, HAND_ONE):
            continue
        for j, oh in enumerate(weapons):
            if i == j or oh.hand not in (HAND_ONE, HAND_OFF) or oh.kind == "?":
                continue
            if mh.id == oh.id and mh.unique:
                continue
            pairs.append((mh, oh))
    return pairs


def parse_bag_weapon(data: Data, entry) -> Weapon:
    if isinstance(entry, dict):
        it = data.item_by_ref(entry["item"])
        ench = entry.get("enchant")
        ench = data.enchant_by_name(str(ench)) if ench is not None else None
    else:
        item, _, ench = str(entry).partition("+")
        it = data.item_by_ref(item.strip())
        ench = data.enchant_by_name(ench.strip()) if ench.strip() else None
    return Weapon(data, it["id"], ench, "bag")


# ---------------------------------------------------------------- simming


def race_word(race: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", (race or "human").lower()).strip("_") or "human"


def build_siml(data: Data, ch: dict, talents: str, backstab: bool, mh: Weapon, oh: Weapon,
               iterations: int, bonus: str | None = None) -> str:
    rows = {SLOTS[i["slot"]]: (i["id"], i.get("enchant")) for i in ch["items"] if i["slot"] in SLOTS}
    rows["main_hand"] = (mh.id, mh.enchant)
    rows["off_hand"] = (oh.id, oh.enchant)
    gear = "\n".join("  " + data.gear_row(s, *rows[s]) for s in SLOT_ORDER if s in rows)
    if bonus:
        gear += f"\n  bonus_stats(stats({bonus}))"
    apl = data.dir / "default.apl.siml"
    return (
        f"siml 1\nspec rogue\ntalents \"{talents}\"\n"
        f"use \"{apl}\" with ${{Use Backstab}} = {'true' if backstab else 'false'}\n\n"
        f"settings:\n  race {race_word(ch.get('race'))}\n  distance_from_target 5\n\n"
        f"gear:\n{gear}\n"
        f"{SETUP_BODY}\nsim: iterations {iterations}\n"
    )


ALIAS_BASE = 900_000_000  # stand-in ids for patched weapons, far above any real item id
MOB_TYPES = {"MobTypeBeast": 1, "MobTypeDemon": 2, "MobTypeDragonkin": 3, "MobTypeElemental": 4,
             "MobTypeGiant": 5, "MobTypeHumanoid": 6, "MobTypeMechanical": 7, "MobTypeUndead": 8}


def _item_stats(it: dict, mob: int) -> dict[int, float]:
    """An item's flat stats plus those it has against the target's creature type."""
    so = it.get("scalingOptions", {}).get("0", {})
    out = {int(k): v for k, v in (so.get("stats") or {}).items()}
    for row in so.get("mobTypeStats") or []:
        if mob in row.get("mobTypes", []):
            for k, v in item_patches.row_stats(row).items():
                out[k] = out.get(k, 0) + v
    return out


def _weapon_changed(a: dict, b: dict) -> bool:
    sa, sb = a.get("scalingOptions", {}).get("0", {}), b.get("scalingOptions", {}).get("0", {})
    return (a.get("weaponSpeed") != b.get("weaponSpeed")
            or (sa.get("weaponDamageMin"), sa.get("weaponDamageMax")) != (sb.get("weaponDamageMin"), sb.get("weaponDamageMax")))


def _patched_requests(data: Data, siml_file: Path) -> tuple[dict, list[tuple[dict, dict]]] | None:
    """Sim requests that wear Blizzard's changed items (item_patches) instead of WoWSims' copies.

    The sim keeps its built-in copy of an item id even when the request's own database has another, so:
    a changed armor piece stays itself and the stat difference goes on as bonus stats (exact: one target, so stats
    against its creature type count too); a weapon whose damage or speed changed is worn as a stand-in id carrying
    the new numbers. A stand-in loses the procs and use effects the sim ties to the real id, so for a weapon with
    any, the pairs returned (real id, stand-in, both on the old numbers) measure what to add back.
    None when the gear has no changed item."""
    if not data.patched:
        return None
    r = subprocess.run([str(data.cli), "siml", "parse", "-json", str(siml_file)], capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"siml parse failed for {siml_file}: {(r.stderr or r.stdout).strip()[-600:]}")
    s = json.loads(r.stdout)
    gear = s["player"]["equipment"]["items"]
    if not any(g.get("id") in data.patched for g in gear):
        return None
    targets = s["encounter"].get("targets") or [{}]
    mob = MOB_TYPES.get(targets[0].get("mobType", ""), 0)

    def request(player: dict) -> dict:
        return {"raid": {"parties": [{"players": [player]}], "buffs": s.get("raidBuffs", {}),
                         "debuffs": s.get("debuffs", {})},
                "encounter": s["encounter"], "simOptions": {"iterations": s["settings"].get("iterations", 1000)}}

    player = json.loads(json.dumps(s["player"]))
    bonus = list(player.get("bonusStats", {}).get("stats", [])) or [0.0] * 40
    bonus += [0.0] * (40 - len(bonus))
    extra, fixes = [], []
    for slot, g in enumerate(gear):
        iid = g.get("id")
        if iid not in data.patched:
            continue
        old, new = data.orig_items[iid], data.items[iid]
        if _weapon_changed(old, new):
            alias = ALIAS_BASE + iid
            extra.append({**new, "id": alias})
            player["equipment"]["items"][slot] = {**g, "id": alias}
            if old.get("itemEffects") or old.get("procRate"):
                real = json.loads(json.dumps(s["player"]))
                stand = json.loads(json.dumps(s["player"]))
                stand["equipment"]["items"][slot] = {**g, "id": alias}
                stand["database"] = {"items": [{**old, "id": alias}]}
                fixes.append((request(real), request(stand)))
        else:
            a, b = _item_stats(old, mob), _item_stats(new, mob)
            for k in set(a) | set(b):
                if k < len(bonus):
                    bonus[k] += b.get(k, 0) - a.get(k, 0)
    if any(bonus):
        player["bonusStats"] = {**player.get("bonusStats", {}), "stats": bonus}
    if extra:
        player["database"] = {"items": extra}
    return request(player), fixes


def _sim_file(data: Data, infile: Path, out: Path) -> dict:
    r = subprocess.run([str(data.cli), "sim", "--infile", str(infile), "--outfile", str(out)], capture_output=True, text=True)
    if r.returncode != 0 or not out.exists():
        raise RuntimeError(f"sim failed for {infile.name}: {(r.stderr or r.stdout).strip()[-600:]}")
    d = json.loads(out.read_text())
    if d.get("error"):
        raise RuntimeError(f"sim error for {infile.name}: {d['error']}")
    out.unlink()
    return d


def run_sim(data: Data, siml: str, workdir: Path, tag: str, full: bool = False):
    f = workdir / f"{tag}.siml"
    out = workdir / f"{tag}.out.json"
    f.write_text(siml)
    patched = _patched_requests(data, f)
    if patched:
        # Same seed for the proc pairs, so their difference is the procs and not sim noise.
        req, fixes = patched
        jf = workdir / f"{tag}.patched.json"
        jf.write_text(json.dumps(req))
        d = _sim_file(data, jf, out)
        pl = d["raidMetrics"]["parties"][0]["players"][0]
        for i, (real, stand) in enumerate(fixes):
            got = []
            for name, rq in (("real", real), ("stand", stand)):
                rq["simOptions"]["randomSeed"] = "1"
                p = workdir / f"{tag}.proc{i}{name}.json"
                p.write_text(json.dumps(rq))
                got.append(_sim_file(data, p, out)["raidMetrics"]["parties"][0]["players"][0]["dps"]["avg"])
                p.unlink()
            pl["dps"]["avg"] += got[0] - got[1]
        return d if full else pl["dps"]["avg"]
    r = subprocess.run([str(data.cli), "sim", "--infile", str(f), "--outfile", str(out)], capture_output=True, text=True)
    if r.returncode != 0 or not out.exists():
        raise RuntimeError(f"sim failed for {tag}: {(r.stderr or r.stdout).strip()[-600:]}")
    d = json.loads(out.read_text())
    if d.get("error"):
        raise RuntimeError(f"sim error for {tag}: {d['error']}")
    out.unlink()  # combat logs make these large; the .siml is kept to re-run by hand
    return d if full else d["raidMetrics"]["parties"][0]["players"][0]["dps"]["avg"]


def cmd_analyze(args) -> None:
    data = Data(tools_dir())
    cfg = load_config()
    if args.character_file:
        ch = json.loads(Path(args.character_file).read_text())
    elif args.offline:
        p = CACHE_DIR / "character.json"
        if not p.exists():
            die("no cached character: run `fetch` first")
        ch = json.loads(p.read_text())
    else:
        ch = cmd_fetch(args)

    if str(ch.get("class", "Rogue")).lower() not in ("rogue", "4"):
        die(f"{ch.get('name')} is a {ch.get('class')}; this tool sims rogues only")
    eq = {i["slot"]: i for i in ch["items"]}
    if "MAIN_HAND" not in eq or "OFF_HAND" not in eq:
        die("the character has no main hand and off hand equipped")
    weapons = [Weapon(data, eq["MAIN_HAND"]["id"], eq["MAIN_HAND"].get("enchant"), "equipped MH"),
               Weapon(data, eq["OFF_HAND"]["id"], eq["OFF_HAND"].get("enchant"), "equipped OH")]
    for entry in list(cfg.get("bag_weapons", [])) + list(args.weapon or []):
        weapons.append(parse_bag_weapon(data, entry))
    pairs = weapon_pairs(weapons)
    cur_pair = (weapons[0], weapons[1])

    builds = data.presets()
    cur_talents = data.talent_string(ch.get("talents") or [])
    if ch.get("talents") and cur_talents:
        builds.insert(0, {"name": "Your current talents", "talents": cur_talents, "backstab": [False, True], "current": True})

    run_dir = CACHE_DIR / "runs" / dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    run_dir.mkdir(parents=True, exist_ok=True)
    total = sum(len(b["backstab"]) for b in builds) * len(pairs)
    print(f"wowsimcli {data.version}: {len(builds)} builds x {len(pairs)} weapon pairs = {total} sims "
          f"at {args.iterations} iterations ({run_dir})", file=sys.stderr)

    results = []
    n = 0
    for bi, b in enumerate(builds):
        for pi, (mh, oh) in enumerate(pairs):
            for bs in b["backstab"]:
                n += 1
                tag = f"b{bi}-p{pi}-bs{int(bs)}"
                dps = run_sim(data, build_siml(data, ch, b["talents"], bs, mh, oh, args.iterations), run_dir, tag)
                results.append({"build": b["name"], "talents": b["talents"], "backstab": bs, "mh": mh, "oh": oh,
                                "dps": dps, "current": b.get("current", False), "tag": tag})
                print(f"  [{n}/{total}] {b['name']:<22} {mh.name} / {oh.name}{' (backstab)' if bs else ''}: {dps:.0f}",
                      file=sys.stderr)

    # Best per build, then re-sim the leaders (and your current setup) at more iterations.
    best: dict[str, dict] = {}
    for r in results:
        if r["build"] not in best or r["dps"] > best[r["build"]]["dps"]:
            best[r["build"]] = r
    ranked = sorted(best.values(), key=lambda r: -r["dps"])
    cur_rows = [r for r in results if r["current"] and r["mh"] is cur_pair[0] and r["oh"] is cur_pair[1]]
    current = max(cur_rows, key=lambda r: r["dps"]) if cur_rows else None
    finals = ranked[: args.top] + ([current] if current and current not in ranked[: args.top] else [])
    print(f"re-simming {len(finals)} leaders at {args.final_iterations} iterations", file=sys.stderr)
    for r in finals:
        r["dps"] = run_sim(data, build_siml(data, ch, r["talents"], r["backstab"], r["mh"], r["oh"], args.final_iterations),
                           run_dir, r["tag"] + "-final")
        r["final"] = True
    ranked = sorted(best.values(), key=lambda r: (not r.get("final"), -r["dps"]))

    probes = {}
    for who in [ranked[0]] + ([current] if current and current is not ranked[0] else []):
        base = who["dps"]
        vals = []
        for label, stats in STAT_PROBES:
            d = run_sim(data, build_siml(data, ch, who["talents"], who["backstab"], who["mh"], who["oh"],
                                         args.final_iterations, bonus=stats), run_dir, who["tag"] + "-" + label.split()[0].strip("+%"))
            vals.append((label, d - base))
        probes[who["build"]] = vals

    report = render(data, ch, ranked, results, current, probes, weapons, args)
    (run_dir / "report.md").write_text(report)
    (CACHE_DIR / "last_report.md").write_text(report)
    print(report)


def render(data, ch, ranked, results, current, probes, weapons, args) -> str:
    base = current["dps"] if current else None
    L = [f"# Rogue sim: {ch.get('name') or 'character'}", ""]
    L.append(f"Gear: {ch.get('fetched', 'saved file')}. wowsimcli {data.version}, "
             f"level 63 raid target, standard raid buffs and consumables, {args.final_iterations} iterations for the ranked rows.")
    if current:
        L.append(f"Your current setup: {data.tree_points(current['talents'])} talents, "
                 f"{current['mh'].name} / {current['oh'].name}: **{current['dps']:.0f} DPS**.")
    L += ["", "## Best weapon pair for each build", "",
          "| # | Build | Talents | Main hand | Off hand | DPS | vs current |", "|---|---|---|---|---|---|---|"]
    for i, r in enumerate(ranked, 1):
        delta = f"{(r['dps'] - base):+.0f} ({(r['dps'] / base - 1) * 100:+.1f}%)" if base else ""
        note = " ¹" if not r.get("final") else ""
        L.append(f"| {i} | {r['build']}{' (backstab)' if r['backstab'] and r['build'] != 'Combat BS' else ''} | "
                 f"{data.tree_points(r['talents'])} | {r['mh'].label()} | {r['oh'].label()} | {r['dps']:.0f}{note} | {delta} |")
    if any(not r.get("final") for r in ranked):
        L.append(f"\n¹ screening run at {args.iterations} iterations (±1-2%).")

    top = ranked[0]["build"]
    rows = sorted((r for r in results if r["build"] == top), key=lambda r: -r["dps"])
    seen = set()
    L += ["", f"## Weapon pairs for {top}", "", "| Main hand | Off hand | DPS |", "|---|---|---|"]
    for r in rows:
        k = (r["mh"].id, r["oh"].id)
        if k in seen:
            continue
        seen.add(k)
        L.append(f"| {r['mh'].label()} | {r['oh'].label()} | {r['dps']:.0f} |")

    L += ["", "## What a little more of each stat is worth", ""]
    for build, vals in probes.items():
        L.append(f"- **{build}**: " + ", ".join(f"{label} = {d:+.1f} DPS" for label, d in vals))
    L.append("- Melee hit has a soft cap at 8% in the sim's stat display; past it hit is worth much less.")

    L += ["", "## Weapons considered", ""]
    for w in weapons:
        L.append(f"- {w.label()}, {w.source}" + (f" + {data.enchant_for(w.enchant, 'main_hand') or w.enchant}" if w.enchant else ""))
    return "\n".join(L) + "\n"


# ---------------------------------------------------------------- your fights vs the sim

DEFAULT_LOG_DIR = "/mnt/d/Battle.net/World of Warcraft/_forever_/Logs"
SIM_IDS = {  # log name -> (sim spell id, on the target?) for uptimes; casts are matched by name
    "Garrote": (11290, True), "Rupture": (11275, True), "Hemorrhage": (16511, True),
    "Death Mark": (1325758, True), "Slice and Dice": (6774, False),
}


def dungeon_siml(siml: str) -> str:
    """No raid buffs or debuffs, no consumables but poisons and stones, against an elite level 61 target."""
    out, section = [], None
    for line in siml.split("\n"):
        if line.endswith(":") and not line.startswith(" "):
            section = line[:-1]
            if section in ("buffs", "raid_buffs", "debuffs"):
                continue
        elif section in ("buffs", "raid_buffs", "debuffs"):
            continue
        elif section == "consumables" and line.startswith("  ") and "imbue" not in line:
            continue
        out.append(line)
    return "\n".join(out).replace("level=63", "level=61").replace("armor=3731", "armor=3000")


def sim_metrics(d: dict, iterations: int, length: float) -> dict:
    pl = d["raidMetrics"]["parties"][0]["players"][0]
    tg = d["encounterMetrics"]["targets"][0].get("auras", [])
    ups = {}
    for name, (sid, on_target) in SIM_IDS.items():
        auras = tg if on_target else pl["auras"]
        ups[name] = next((a.get("uptimeSecondsAvg", 0) / length for a in auras if a["id"].get("spellId") == sid), 0.0)
    return {"dps": pl["dps"]["avg"], "uptimes": ups}


def cmd_fight(args) -> None:
    import combatlog
    cfg = load_config()
    log_dir = Path(args.log_dir or cfg.get("log_dir") or DEFAULT_LOG_DIR)
    logs = sorted(log_dir.glob("WoWCombatLog*.txt"), key=lambda p: p.stat().st_mtime)
    if not logs:
        die(f"no combat log in {log_dir}: type /combatlog in game before fighting (it turns off at each logout)")
    log = logs[-1]
    who, fights, unknown = combatlog.read_fights(log, cfg.get("character"))
    if not fights:
        die(f"no rogue fights found in {log.name}" + (f" ({unknown} lines not understood)" if unknown else ""))
    fights = [f for f in fights if f.length >= args.min_length]
    if not fights:
        die(f"no fights of {args.min_length:.0f}s or more in {log.name}")
    if args.list:
        for i, f in enumerate(fights[-25:], start=len(fights) - min(25, len(fights)) - len(fights)):
            s = combatlog.summarize(f)
            when = dt.datetime.fromtimestamp(f.start).strftime("%H:%M:%S")
            print(f"{i:>4}  {when}  {s['length']:5.0f}s  {s['dps']:6.0f} DPS  {s['target']}"
                  + (f" (boss: {s['boss']})" if s["boss"] else "") + (f" +{s['targets'] - 1} more" if s["targets"] > 1 else ""))
        return
    if args.boss:
        want = args.boss.lower()
        hits = [x for x in fights if want in (x.boss or "").lower()
                or any(want in n.lower() for n in x.target_names.values())]
        if not hits:
            die(f"no fight with a boss or target matching '{args.boss}' in {log.name}")
        f = hits[-1]
    else:
        f = fights[args.fight]
    s = combatlog.summarize(f)

    # A sim of the same fight: same length, your gear, with and without raid buffs.
    data = Data(tools_dir())
    cpath = CACHE_DIR / "character.json"
    ch = json.loads(Path(args.character_file).read_text() if args.character_file else
                    cpath.read_text() if cpath.exists() else (CONF_DIR / "manual-character.json").read_text())
    eq = {i["slot"]: i for i in ch["items"]}
    mh = Weapon(data, eq["MAIN_HAND"]["id"], eq["MAIN_HAND"].get("enchant"), "")
    oh = Weapon(data, eq["OFF_HAND"]["id"], eq["OFF_HAND"].get("enchant"), "")
    presets = {b["name"]: b for b in data.presets()}
    # The Armory shows the spec the character was saved in, which can be another spec (a PvP build) than the one
    # in the log. Measured 2026-12-12: a night raided on Death Mark was simmed on the Armory's Sub PvP talents. So the
    # log's own signature casts pick the preset, unless --build names one.
    build = args.build or ("Subtlety Death Mark" if s["casts"].get("Death Mark") else
                           "Asn Muti" if s["casts"].get("Mutilate") else None)
    if build and build not in presets:
        die(f"no preset build {build!r}: one of {', '.join(sorted(presets))}")
    talents = (presets[build]["talents"] if build else
               data.talent_string(ch.get("talents") or []) or presets["Subtlety Death Mark"]["talents"])
    ch = {**ch, "talent_source": f"the {build} preset" + ("" if args.build else ", from the abilities in your log")
          if build else "the Armory"}
    length = max(10, round(s["length"]))
    base = build_siml(data, ch, talents, False, mh, oh, args.iterations)
    base = base.replace("  duration 180\n", f"  duration {length}\n").replace("  duration_variation 5\n", "  duration_variation 2\n")
    wd = CACHE_DIR / "runs" / "fights"
    wd.mkdir(parents=True, exist_ok=True)
    raid = sim_metrics(run_sim(data, base, wd, "raid", full=True), args.iterations, length)
    dung = sim_metrics(run_sim(data, dungeon_siml(base), wd, "dungeon", full=True), args.iterations, length)
    # Dungeon bosses have no raid buffs either: the raid-buffed column is the reference only when asked for.
    print(render_fight(who, log, f, s, raid, dung, bool(args.raid), ch, talents, data))


def render_fight(who, log, f, s, raid, dung, raid_ref, ch, talents, data) -> str:
    when = dt.datetime.fromtimestamp(f.start).strftime("%Y-%m-%d %H:%M")
    ref = raid if raid_ref else dung
    L = [f"# Fight review: {who}", "",
         f"{when}, {s['length']:.0f}s against {s['target']}" + (f" (boss {s['boss']})" if s["boss"] else "")
         + (f", {s['targets']} targets hit" if s["targets"] > 1 else "") + f". Log: {log.name}.", "",
         "| | You | Sim, no raid buffs | Sim, raid buffs |", "|---|---|---|---|",
         f"| DPS | **{s['dps']:.0f}** | {dung['dps']:.0f} | {raid['dps']:.0f} |"]
    for name in SIM_IDS:
        L.append(f"| {name} uptime | {s['uptimes'][name] * 100:.0f}% | {dung['uptimes'][name] * 100:.0f}% | {raid['uptimes'][name] * 100:.0f}% |")
    L.append("")
    gd = f"{s['ghostly_delay']:.1f}s" if s["ghostly_delay"] is not None else "n/a"
    L.append(f"- Ghostly Strike {s['ghostly']}x, followed by Garrote within 8s {s['ghostly_followed']}x (average gap {gd}).")
    if s.get("immune"):
        L.append("- **The target was immune to: " + ", ".join(f"{k} ({v}x)" for k, v in s["immune"].items())
                 + ".** The sim columns assume it was not, so they overstate what was possible.")
    L.append(f"- Time with nothing cast (beyond a 1.5s allowance per press): {s['idle']:.1f}s of {s['length']:.0f}s.")
    L += ["", "| Ability | Casts | Per minute | Damage share |", "|---|---|---|---|"]
    names = sorted(set(s["damage"]) | set(s["casts"]), key=lambda n: -s["damage"].get(n, 0))
    tot = max(1, sum(s["damage"].values()))
    for n in names[:14]:
        L.append(f"| {n} | {s['casts'].get(n, 0)} | {s['casts'].get(n, 0) / s['length'] * 60:.1f} | {s['damage'].get(n, 0) / tot * 100:.0f}% |")
    L += ["", f"Sim assumptions: same length, gear from {ch.get('fetched', 'the saved file')}, talents {data.tree_points(talents)} ({ch.get('talent_source', 'the Armory')}); "
          f"the {'raid-buffed' if raid_ref else 'no-raid-buff'} column is the fair comparison for this fight."]
    return "\n".join(L) + "\n"


# ---------------------------------------------------------------- Gear Gauge weights

DEFAULT_ADDON_DIR = "/mnt/d/Battle.net/World of Warcraft/_forever_/Interface/AddOns/ForeverDpsCompare"
SPEC_OF_BUILD = {"Subtlety Death Mark": "Subtlety", "Hemo Seal Fate": "Subtlety", "Asn Muti": "Assassination",
                 "Combat SS": "Combat", "Combat BS": "Combat", "Combat Venom": "Combat"}
# Probe sizes: big enough to stand out of the sim's noise, small enough to stay linear.
WEIGHT_PROBES = [("ap", "attack_power=60", 60), ("agi", "agility=40", 40), ("str", "strength=40", 40),
               ("crit", "crit_rating=28", 2), ("hit", "hit_rating=20", 2)]
STRIKING = 1897  # Superior Striking: +5 weapon damage


def cmd_weights(args) -> None:
    """DPS per point of each stat for one build on the character's gear, written as Gear Gauge's SimWeights.lua."""
    data = Data(tools_dir())
    cfg = load_config()
    cpath = CACHE_DIR / "character.json"
    ch = json.loads(Path(args.character_file).read_text() if args.character_file else
                    cpath.read_text() if cpath.exists() else (CONF_DIR / "manual-character.json").read_text())
    builds = {b["name"]: b for b in data.presets()}
    if args.build not in builds:
        die(f"no preset build '{args.build}'. Choices: {', '.join(builds)}")
    talents = builds[args.build]["talents"]
    backstab = "BS" in args.build
    eq = {i["slot"]: i for i in ch["items"]}
    mh = parse_bag_weapon(data, args.mh) if args.mh else Weapon(data, eq["MAIN_HAND"]["id"], eq["MAIN_HAND"].get("enchant"), "MH")
    oh = parse_bag_weapon(data, args.oh) if args.oh else Weapon(data, eq["OFF_HAND"]["id"], eq["OFF_HAND"].get("enchant"), "OH")
    wd = CACHE_DIR / "runs" / "weights"
    wd.mkdir(parents=True, exist_ok=True)
    n = args.iterations

    def sim(m, o, bonus=None, tag="x"):
        text = build_siml(data, ch, talents, backstab, m, o, n, bonus=bonus)
        text = text.replace("  duration 180\n", f"  duration {args.duration}\n")
        return run_sim(data, text, wd, tag)

    base = sim(mh, oh, tag="base")
    print(f"{args.build}, {mh.label()} / {oh.label()}, {args.duration}s: {base:.1f} DPS", file=sys.stderr)
    dps = {}
    for key, bonus, size in WEIGHT_PROBES:
        dps[key] = (sim(mh, oh, bonus, key) - base) / size
        print(f"  {key:<5} {dps[key]:+.3f} DPS per {'1%' if key in ('crit', 'hit') else 'point'}", file=sys.stderr)
    # Weapon DPS: the same weapon with and without +5 damage, so its own enchant does not muddy it.
    for key, hand in (("mhDps", "mh"), ("ohDps", "oh")):
        w = mh if hand == "mh" else oh
        plain, striking = Weapon(data, w.id, None, ""), Weapon(data, w.id, STRIKING, "")
        pair = lambda x: (x, oh) if hand == "mh" else (mh, x)
        speed = data.items[w.id].get("weaponSpeed") or 2.0
        delta = sim(*pair(striking), tag=key + "+") - sim(*pair(plain), tag=key)
        dps[key] = delta / (5 / speed)
        print(f"  {key:<5} {dps[key]:+.3f} DPS per weapon DPS", file=sys.stderr)

    spec = SPEC_OF_BUILD.get(args.build, args.build)
    tag = (data.dir.resolve().name)
    source = f"WoWSims {tag}, {args.build}, {args.duration}s fight, {dt.date.today().isoformat()}"
    lua = ["-- Generated by the wow-forever-tools tool (forever_sim.py weights). Do not edit by hand: re-run it.",
           "-- DPS gained per point of each stat (crit and hit: per 1%; mhDps/ohDps: per point of weapon DPS),",
           "-- measured by simming this character's own gear with each stat raised.",
           "local ADDON, ns = ...",
           "ns.SIM_WEIGHTS = {",
           "  ROGUE = {",
           f"    {spec} = {{",
           f"      source = {json.dumps(source)},",
           f"      baseDps = {base:.1f},",
           "      dps = { " + ", ".join(f"{k} = {v:.4f}" for k, v in dps.items()) + " },",
           "    },",
           "  },",
           "}",
           ""]
    out = Path(args.out or cfg.get("gear_gauge_dir") or DEFAULT_ADDON_DIR) / "SimWeights.lua"
    if not out.parent.is_dir():
        die(f"{out.parent} does not exist: is Gear Gauge installed? (--out sets the folder)")
    out.write_text("\n".join(lua))
    print(f"wrote {out}\n/reload in game to use it.")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("setup")
    s.add_argument("--force", action="store_true")
    for name in ("fetch", "analyze"):
        p = sub.add_parser(name)
        p.add_argument("--character", help="'First Last' (default: config.toml)")
        p.add_argument("--region", help="us, eu, kr or tw (default: config.toml, else us)")
        p.add_argument("--page", action="store_true", help="read the public Armory page even if API keys are set")
        if name == "analyze":
            p.add_argument("--offline", action="store_true", help="use the cached character.json, no Armory call")
            p.add_argument("--character-file", help="a character.json to use instead of the Armory")
            p.add_argument("--weapon", action="append", help="an extra weapon, e.g. 'Thrash Blade + Fiery Weapon'")
            p.add_argument("--iterations", type=int, default=2000, help="screening iterations per sim")
            p.add_argument("--final-iterations", type=int, default=10000, help="iterations for the leaders")
            p.add_argument("--top", type=int, default=4, help="how many leaders to re-sim")
    p = sub.add_parser("fight", help="review a fight from your combat log against a sim of the same fight")
    p.add_argument("--list", action="store_true", help="list recent fights with their index")
    p.add_argument("--fight", type=int, default=-1, help="which fight: -1 the last (default), -2 the one before, ...")
    p.add_argument("--boss", help="the last fight whose boss or a target's name contains this, e.g. 'Rend'")
    p.add_argument("--min-length", type=float, default=8, help="ignore fights shorter than this many seconds")
    p.add_argument("--raid", action="store_true", help="compare against the raid-buffed sim")
    p.add_argument("--log-dir", help=f"default: config log_dir, else {'{'}DEFAULT_LOG_DIR{'}'}")
    p.add_argument("--character-file")
    p.add_argument("--build", help="sim this preset build's talents (default: picked from the log's abilities, "
                                   "else the Armory's)")
    p.add_argument("--iterations", type=int, default=3000)
    p = sub.add_parser("weights", help="sim stat weights on your gear and write them into Gear Gauge")
    p.add_argument("--build", default="Subtlety Death Mark", help="preset build name")
    p.add_argument("--mh", help="main hand instead of the equipped one, e.g. \"Dal'Rend's Sacred Charge + Crusader\"")
    p.add_argument("--oh", help="off hand instead of the equipped one")
    p.add_argument("--duration", type=int, default=180)
    p.add_argument("--iterations", type=int, default=20000)
    p.add_argument("--character-file")
    p.add_argument("--out", help="Gear Gauge's folder (default: config gear_gauge_dir, else the game's AddOns)")
    args = ap.parse_args()
    {"setup": cmd_setup, "fetch": cmd_fetch, "analyze": cmd_analyze, "fight": cmd_fight,
     "weights": cmd_weights}[args.cmd](args)


if __name__ == "__main__":
    main()
