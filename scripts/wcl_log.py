#!/usr/bin/env python3
"""Rebuild a WoW combat log from a Warcraft Logs report, for nights someone else recorded.

    wcl_log.py CODE|URL [--out PATH]      write the log; prints its path
    wcl_log.py CODE --check LOG           compare with a real log of the same night (damage, healing, casts per raider)

The raid report, the fight review and the fight history all read WoWCombatLog*.txt files. When a raid member
uploaded the night to forever.warcraftlogs.com, this asks the API for the report's full event stream (read-only
credentials, the same ones wcl.py uses) and writes it back out in the Forever client's own line format, Advanced
Combat Logging included, so every reader works on it unchanged.

What carries over exactly: damage and healing amounts (with crits, glancing, crushing, blocks, resists, absorbs,
overheal, overkill), misses, casts with the caster's power and cost, buffs and debuffs with stacks, dispels,
interrupts, deaths, battle resurrections, summons, energizes, encounters, and each raider's auras at the pull.
What does not: failed casts ("Out of range", "Not enough energy"), absorb-shield events, positions (Warcraft Logs
stores them in its own units), realm ids inside GUIDs, and anything outside the uploaded fights. Raid membership
comes from each fight's friendly players. Times are local, like the game writes them.

The events are cached in ~/.cache/forever-sim/wcl-logs/<code>.events.json.gz; the API costs about 6 points per
10,000 events (1,000 points an hour).
"""
from __future__ import annotations

import argparse
import datetime as dt
import gzip
import json
import os
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import wcl  # noqa: E402

OUT_DIR = Path(os.environ.get("FOREVER_SIM_CACHE", Path.home() / ".cache/forever-sim")) / "wcl-logs"
NONE = "0000000000000000,nil,0x80000000,0x80000000"
MISS = {0: "MISS", 3: "ABSORB", 7: "DODGE", 8: "PARRY", 9: "DEFLECT", 10: "IMMUNE", 11: "MISFIRE", 12: "REFLECT",
        13: "EVADE", 14: "RESIST"}
CRIT = {2, 5, 17}           # crit, crit block, crit partial resist
AURA = {"applybuff": ("SPELL_AURA_APPLIED", "BUFF"), "applydebuff": ("SPELL_AURA_APPLIED", "DEBUFF"),
        "removebuff": ("SPELL_AURA_REMOVED", "BUFF"), "removedebuff": ("SPELL_AURA_REMOVED", "DEBUFF"),
        "refreshbuff": ("SPELL_AURA_REFRESH", "BUFF"), "refreshdebuff": ("SPELL_AURA_REFRESH", "DEBUFF"),
        "applybuffstack": ("SPELL_AURA_APPLIED_DOSE", "BUFF"), "applydebuffstack": ("SPELL_AURA_APPLIED_DOSE", "DEBUFF"),
        "removebuffstack": ("SPELL_AURA_REMOVED_DOSE", "BUFF"),
        "removedebuffstack": ("SPELL_AURA_REMOVED_DOSE", "DEBUFF")}
# reactive damage the game logs as DAMAGE_SHIELD; Warcraft Logs records it as ordinary damage
DAMAGE_SHIELDS = {"Thorns", "Retribution Aura", "Lightning Shield", "Fire Shield", "Blade Barrier", "Molten Armor"}
# damage shared out by a spell, which the game logs as DAMAGE_SPLIT (not damage dealt)
DAMAGE_SPLITS = {"Blessing of Sacrifice", "Soul Link"}
SKIP = {"absorbed", "healabsorbed", "begincast_fail", "drain", "leech", "removebuffstack_fail"}

META = """query($c:String){reportData{report(code:$c){code title startTime endTime zone{name}
 fights{id encounterID name kill startTime endTime difficulty size friendlyPlayers}
 masterData{actors{id gameID name type subType server petOwner} abilities{gameID name type}}}}}"""
EVENTS = """query($c:String,$s:Float,$e:Float){reportData{report(code:$c){
 events(startTime:$s,endTime:$e,includeResources:true,limit:10000){data nextPageTimestamp}}}}"""


def fetch(code: str, refresh: bool = False) -> tuple[dict, list]:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    cache = OUT_DIR / f"{code}.events.json.gz"
    if cache.exists() and not refresh:
        d = json.loads(gzip.decompress(cache.read_bytes()))
        return d["meta"], d["events"]
    meta = wcl.query(META, {"c": code})["reportData"]["report"]
    if not meta:
        raise wcl.WclError(f"no report {code} (private, deleted, or a typo)")
    events, s, end = [], 0.0, float(meta["endTime"] - meta["startTime"])
    while s is not None:
        page = wcl.query(EVENTS, {"c": code, "s": s, "e": end})["reportData"]["report"]["events"]
        events += page["data"]
        s = page["nextPageTimestamp"]
        print(f"  {len(events)} events", file=sys.stderr, flush=True)
    cache.write_bytes(gzip.compress(json.dumps({"meta": meta, "events": events}).encode()))
    return meta, events


class Units:
    """GUIDs, quoted names and flags for Warcraft Logs actor ids."""

    def __init__(self, meta: dict, region: str):
        self.actors = {a["id"]: a for a in meta["masterData"]["actors"]}
        self.raid = {p for f in meta["fights"] if f["encounterID"] for p in (f.get("friendlyPlayers") or [])}
        self.region = region

    def guid(self, aid, inst=None) -> str:
        a = self.actors.get(aid)
        if a is None or aid == -1:
            return "0000000000000000"
        if a["type"] == "Player":
            return f"Player-0-{a['gameID']:08X}"
        return f"Creature-0-0-0-0-{a['gameID']}-{(inst or 0):010X}"

    def owner(self, aid) -> str:
        a = self.actors.get(aid)
        return self.guid(a["petOwner"]) if a and a.get("petOwner") else "0000000000000000"

    def unit(self, aid, inst=None) -> str:
        a = self.actors.get(aid)
        if a is None or aid == -1:
            return NONE
        if a["type"] == "Player":
            name = f'{a["name"].replace(" ", "-")}-{a.get("server") or "PvP"}-{self.region}'
            fl = 0x514 if aid in self.raid else 0x510
        else:
            name = a["name"]
            o = a.get("petOwner")
            fl = (0x2114 if o in self.raid else 0x2110) if o else 0xa48
        return f'{self.guid(aid, inst)},"{name}",0x{fl:x},0x80000000'


def shared_buffs(meta: dict, events: list) -> list[tuple[int, int, int, int]]:
    """(on ms, off ms, target, spell), for that one pull: buffs most of the raid had at a boss pull, for raiders the upload never shows that buff on
    at all. A raider who left the group early (a swap after the first boss) keeps buffs the uploader's game never
    sees come off, so nothing else can tell they were up; group buffs (Gift of the Wild, Greater Blessings, Prayer of
    Fortitude) land on everyone."""
    seen = defaultdict(list)                     # (target, spell) -> [(ms, event)] for buffs on players
    players = {a["id"] for a in meta["masterData"]["actors"] if a["type"] == "Player"}
    for e in events:
        if e["type"] in AURA and AURA[e["type"]][1] == "BUFF" and e.get("targetID") in players:
            seen[(e["targetID"], e.get("abilityGameID"))].append((e["timestamp"], AURA[e["type"]][0]))

    def up(evs, t):
        before = [ev for ms, ev in evs if ms <= t]
        if before:
            return before[-1] != "SPELL_AURA_REMOVED"
        after = [ev for ms, ev in evs if ms > t]
        return bool(after) and after[0] != "SPELL_AURA_APPLIED"

    spells = {sid for _, sid in seen}
    # only raiders who left before the last boss pull: on 12-12, where nobody left, applying it to everyone made 9
    # pull-start buffs wrong and fixed none
    bosses = [f for f in meta["fights"] if f["encounterID"]]
    left = {p for f in bosses for p in (f.get("friendlyPlayers") or [])} - set(bosses[-1].get("friendlyPlayers") or []) \
        if bosses else set()
    out = []
    for f in meta["fights"]:
        raid = f.get("friendlyPlayers") or []
        if not f["encounterID"] or len(raid) < 3:
            continue
        for sid in spells:
            # measured against the raiders who get this buff at all tonight: Blessing of Might only goes to melee
            holders = [p for p in raid if (p, sid) in seen]
            have = [p for p in holders if up(seen[(p, sid)], f["startTime"])]
            if len(holders) < 3 or len(have) < 0.6 * len(holders):
                continue
            out += [(f["startTime"] - 1, f["endTime"] + 1, p, sid) for p in raid if p in left and (p, sid) not in seen]
    return out


def convert(meta: dict, events: list, region: str = "US") -> tuple[list[str], Counter]:
    u = Units(meta, region)
    abil = {a["gameID"]: (a["name"], int(a["type"]) if str(a["type"]).isdigit() else 1)
            for a in meta["masterData"]["abilities"]}
    t0 = meta["startTime"]
    skipped = Counter()

    def spell(sid):
        n, sch = abil.get(sid, (f"Spell {sid}", 1))
        return f'{sid},"{n}",0x{sch:x}'

    def adv(e):
        """The Advanced Combat Logging block for the unit Warcraft Logs recorded it on (1 source, 2 target)."""
        if "resourceActor" not in e:
            return None
        aid, inst = (e["sourceID"], e.get("sourceInstance")) if e["resourceActor"] == 1 else \
            (e["targetID"], e.get("targetInstance"))
        r = (e.get("classResources") or [{}])[0]
        return ",".join(str(x) for x in (
            u.guid(aid, inst), u.owner(aid), e.get("hitPoints", 0), e.get("maxHitPoints", 0), e.get("attackPower", 0),
            e.get("spellPower", 0), e.get("armor", 0), e.get("absorb", 0), 0, 0, r.get("type", 0), r.get("amount", 0),
            r.get("max", 0), r.get("cost", 0), f"{e.get('x', 0) / 100:.2f}", f"{e.get('y', 0) / 100:.2f}",
            e.get("mapID", 0), f"{e.get('facing', 0) / 100:.4f}", e.get("itemLevel", 0)))

    lines = []                      # (ms, order, text): repaired buff lines are slotted in earlier, then sorted
    fights = sorted((f["startTime"], f["endTime"]) for f in meta["fights"])
    up, last = {}, {}               # buff (target, spell) -> up?; -> ms of its last event
    repaired = 0

    def after_fight(ms):
        """The first moment after ms outside any fight: Warcraft Logs keeps no events there."""
        for a, b in fights:
            if a <= ms <= b:
                return b + 1
        return ms + 1

    def stamp_of(ms):
        ts = dt.datetime.fromtimestamp((t0 + ms) / 1000)
        return f"{ts.month}/{ts.day}/{ts.year} {ts:%H:%M:%S}.{ts.microsecond // 1000:03d}{off}  "

    tz = dt.datetime.fromtimestamp(t0 / 1000).astimezone().utcoffset()
    off = f"{int(tz.total_seconds() // 3600):+d}".replace("+", "") if tz else "0"
    for on, off_ms, p, sid in shared_buffs(meta, events):
        lines.append((on, -1, stamp_of(on) + f"SPELL_AURA_APPLIED,{u.unit(p)},{u.unit(p)},{spell(sid)},BUFF"))
        lines.append((off_ms, -1, stamp_of(off_ms) + f"SPELL_AURA_REMOVED,{u.unit(p)},{u.unit(p)},{spell(sid)},BUFF"))
    shared = len(lines)
    for e in events:
        ty = e["type"]
        ms = e["timestamp"]
        src = u.unit(e.get("sourceID", -1), e.get("sourceInstance"))
        dst = u.unit(e.get("targetID", -1), e.get("targetInstance"))
        sid = e.get("abilityGameID", 0)
        out = None
        if ty == "encounterstart":
            out = f'ENCOUNTER_START,{e["encounterID"]},"{e["name"]}",{e.get("difficulty", 0)},{e.get("size", 0)},0'
        elif ty == "encounterend":
            f = next((f for f in meta["fights"] if f["id"] == e.get("fight")), None)
            dur = (f["endTime"] - f["startTime"]) if f else 0
            out = (f'ENCOUNTER_END,{e["encounterID"]},"{e["name"]}",{e.get("difficulty", 0)},{e.get("size", 0)},'
                   f'{1 if e.get("kill") else 0},{dur}')
        elif ty == "combatantinfo":
            g = u.guid(e["sourceID"])
            stats = [e.get(k, 0) for k in ("strength", "agility", "stamina", "intellect", "spirit")]
            gear = ",".join(f'({it.get("id", 0)},{it.get("itemLevel", 0)},(),(),())' for it in e.get("gear") or [])
            auras = ",".join(f'{u.guid(a.get("source", -1))},{a.get("ability", 0)},{a.get("stacks", 1)}'
                             for a in e.get("auras") or [])
            out = (f'COMBATANT_INFO,{g},{e.get("faction", 0)},' + ",".join(map(str, stats)) + ",0" * 17
                   + f",[],(0,0,0,0),[{gear}],[{auras}],0,0,0,0")
        elif ty == "damage":
            ht, swing = e.get("hitType", 1), sid == 1
            shield = not swing and abil.get(sid, ("",))[0] in DAMAGE_SHIELDS
            split = not swing and abil.get(sid, ("",))[0] in DAMAGE_SPLITS
            pre = ("SWING" if swing else "RANGE" if sid == 75 else "DAMAGE_SHIELD" if shield else "DAMAGE_SPLIT" if split else
                   "SPELL_PERIODIC" if e.get("tick") else "SPELL")
            head = f"{src},{dst}" + ("" if swing else f",{spell(sid)}")
            if ht in MISS and not e.get("amount"):
                extra = f",{e['absorbed']}" if ht == 3 and e.get("absorbed") else ",0" if ht == 14 and not swing else ""
                out = f"{pre}_MISSED,{head},{MISS[ht]},nil{extra}" + ("" if swing else ",AOE" if e.get("isAoE") else ",ST")
            else:
                a = adv(e)
                # the game's amount includes overkill; Warcraft Logs' stops at the target's last hit point
                amt = e.get("amount", 0) + e.get("overkill", 0)
                tail = (f'{amt},{e.get("unmitigatedAmount", amt)},{e.get("overkill", -1)},'
                        f'{abil.get(sid, ("", 1))[1]},{e.get("resisted", 0)},{e.get("blocked", 0)},{e.get("absorbed", 0)},'
                        f'{"1" if ht in CRIT else "nil"},{"1" if ht == 6 else "nil"},{"1" if ht == 15 else "nil"}')
                out = (f"{pre}," if shield or split else f"{pre}_DAMAGE,") + f"{head}," + (f"{a}," if a else "") + tail + ("" if swing else ",AOE" if e.get("isAoE") else ",ST")
        elif ty == "heal":
            a, amt, over = adv(e), e.get("amount", 0), e.get("overheal", 0)
            out = (f'{"SPELL_PERIODIC_HEAL" if e.get("tick") else "SPELL_HEAL"},{src},{dst},{spell(sid)},'
                   + (f"{a}," if a else "") + f'{amt + over},{amt + over},{over},{e.get("absorbed", 0)},'
                   + ("1" if e.get("hitType") in CRIT else "nil"))
        elif ty == "cast":
            if e.get("melee"):
                skipped["melee swing (Warcraft Logs' own)"] += 1
                continue
            a = adv(e)
            out = f"SPELL_CAST_SUCCESS,{src},{dst},{spell(sid)}" + (f",{a}" if a else "")
        elif ty == "begincast":
            out = f"SPELL_CAST_START,{src},{dst},{spell(sid)}"
        elif ty in AURA:
            ev, kind = AURA[ty]
            if kind == "BUFF":
                k = (e.get("targetID"), e.get("targetInstance"), sid)
                if ev != "SPELL_AURA_APPLIED" and not up.get(k):
                    # a buff coming off (or refreshed) that never went on: it was cast between fights, where Warcraft
                    # Logs keeps nothing. Put it on at the first quiet moment after its last event.
                    # (checked on 12-12 against the real log: this matches 93% of pull-start buffs; putting it just
                    # before the fight it comes off in matched 82%)
                    at = min(ms - 1, after_fight(last[k])) if k in last else min(ms - 1, after_fight(fights[0][0] - 2)
                                                                                    if fights else ms - 1)
                    at = max(at, last.get(k, -1) + 1)
                    lines.append((at, -1, stamp_of(at) + f"SPELL_AURA_APPLIED,{src},{dst},{spell(sid)},BUFF"))
                    repaired += 1
                up[k] = ev != "SPELL_AURA_REMOVED"
                last[k] = ms
            out = f"{ev},{src},{dst},{spell(sid)},{kind}" + (f",{e.get('stack', 1)}" if ev.endswith("DOSE") else "")
        elif ty == "resourcechange":
            a = adv(e)
            out = (f"{'SPELL_PERIODIC_ENERGIZE' if e.get('tick') else 'SPELL_ENERGIZE'},{src},{dst},{spell(sid)},"
                   + (f"{a}," if a else "") + f'{e.get("resourceChange", 0)}.0000,{e.get("waste", 0)}.0000,'
                   f'{e.get("resourceChangeType", 0)},{e.get("maxResourceAmount", 0)}')
        elif ty in ("dispel", "interrupt"):
            ev = "SPELL_INTERRUPT" if ty == "interrupt" else "SPELL_DISPEL"
            out = f"{ev},{src},{dst},{spell(sid)},{spell(e.get('extraAbilityGameID', 0))}" + (
                "" if ty == "interrupt" else ",BUFF" if e.get("isBuff") else ",DEBUFF")
        elif ty == "death":
            out = f"UNIT_DIED,{NONE},{dst},0"
        elif ty == "summon":
            out = f"SPELL_SUMMON,{src},{dst},{spell(sid)}"
        elif ty == "resurrect":
            out = f"SPELL_RESURRECT,{src},{dst},{spell(sid)}"
        elif ty == "extraattacks":
            out = f"SPELL_EXTRA_ATTACKS,{src},{dst},{spell(sid)},{e.get('extraAttacks', 1)}"
        if out is None:
            skipped[ty] += 1
            continue
        lines.append((ms, len(lines), stamp_of(ms) + out))
    if repaired:
        skipped["(added) buffs cast between fights"] = repaired
    if shared:
        skipped["(added) raid buffs on raiders the upload never shows them on"] = shared
    return [x[2] for x in sorted(lines)], skipped


def write(code: str, out: Path | None = None, refresh: bool = False) -> Path:
    import forever_sim as fs
    meta, events = fetch(code, refresh)
    region = str(fs.load_config().get("region") or "us").upper()
    lines, skipped = convert(meta, events, region)
    start = dt.datetime.fromtimestamp(meta["startTime"] / 1000)
    out = out or OUT_DIR / f"WoWCombatLog-{start:%m%d%y_%H%M%S}-wcl-{code}.txt"
    head = (f"{start.month}/{start.day}/{start.year} {start:%H:%M:%S}.000  "
            f"COMBAT_LOG_VERSION,22,ADVANCED_LOG_ENABLED,1,BUILD_VERSION,1.60.1,PROJECT_ID,18")
    out.write_text(head + "\n" + "\n".join(lines) + "\n", encoding="utf-8")
    end = (meta["endTime"]) / 1000
    os.utime(out, (end, end))
    print(f"{meta['title']} ({meta['zone']['name'] if meta.get('zone') else '?'}): {len(lines)} lines -> {out}"
          + (f"; skipped {dict(skipped)}" if skipped else ""), file=sys.stderr)
    return out


def check(path: Path, real: Path) -> None:
    """Per raider, boss pulls only: damage, healing and casts in the rebuilt log against a real one."""
    import combatlog as cl

    def tally(p: Path):
        c, cur = Counter(), False
        year = dt.date.fromtimestamp(p.stat().st_mtime).year
        for line in open(p, encoding="utf-8", errors="replace"):
            r = cl.parse_line(line, year)
            if not r:
                continue
            f = r[1]
            if f[0] == "ENCOUNTER_START":
                cur = True
            elif f[0] == "ENCOUNTER_END":
                cur = False
            if not cur or len(f) < 9 or not f[1].startswith("Player-"):
                continue
            n = cl.norm(f[2])
            if f[0] in cl.DAMAGE and not cl.friendly(f[7]):
                c[(n, "damage")] += cl.damage_amount(f[0], f) or 0
            elif f[0] in ("SPELL_HEAL", "SPELL_PERIODIC_HEAL"):
                import raid_report as rr
                h = rr.heal_amount(f)
                c[(n, "healing")] += h[0] if h else 0
            elif f[0] == "SPELL_CAST_SUCCESS":
                c[(n, "casts")] += 1
            elif f[0] == "UNIT_DIED":
                pass
        return c

    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "raidreport"))
    a, b = tally(path), tally(real)
    names = sorted({k[0] for k in a} | {k[0] for k in b})
    print(f"{'raider':22} {'what':8} {'rebuilt':>10} {'real':>10}  diff")
    for n in names:
        for w in ("damage", "healing", "casts"):
            x, y = a.get((n, w), 0), b.get((n, w), 0)
            if x or y:
                print(f"{n:22} {w:8} {x:>10} {y:>10}  {(x - y) / y * 100 if y else 0:+.1f}%")


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("report", help="report code or forever.warcraftlogs.com link")
    ap.add_argument("--out")
    ap.add_argument("--refresh", action="store_true", help="fetch the events again instead of using the cache")
    ap.add_argument("--check", metavar="LOG", help="compare with a real combat log of the same night")
    a = ap.parse_args(argv)
    try:
        path = write(wcl.report_code(a.report), Path(a.out) if a.out else None, a.refresh)
    except wcl.WclError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    print(path)
    if a.check:
        check(path, Path(a.check))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
