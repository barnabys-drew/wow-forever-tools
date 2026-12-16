#!/usr/bin/env python3
"""Fight history: every boss pull and every PvP fight in the combat logs, kept so trends show across nights.

    fight_history.py            read new or grown logs, then print the trend report
    fight_history.py --report   print the report from what is stored
    fight_history.py --rebuild  forget everything and read every log again

PvE: one record per boss pull (ENCOUNTER_START..END), the player's damage merged over the whole pull, compared with
a sim of the same length (raid buffs for raid groups, none for 5-player dungeons) on the build the log's casts show.
PvP: one record per engagement with enemy players (hostile player flag 0x548), grouped by battleground match.
Stored in ~/.cache/forever-sim/fights/history.json; the report goes to report.md next to it.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import statistics
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import combatlog as cl  # noqa: E402
import forever_sim as fs  # noqa: E402

OUT = fs.CACHE_DIR / "fights"
HIST = OUT / "history.json"
SCHEMA = 1
SIM_ITER = 1000
SIM_BUCKET = 15            # sim lengths rounded to this many seconds, so similar pulls share one sim
PVP_GAP = 12.0             # seconds without any exchange with enemy players that end a PvP engagement
KILL_CREDIT = 15.0         # an enemy player who dies within this long of your damage counts as your kill
HOSTILE_PLAYER = 0x40      # COMBATLOG_OBJECT_REACTION_HOSTILE; with a Player- guid
BATTLEGROUNDS = {"Warsong Gulch", "Alterac Valley", "Arathi Basin"}
OPENERS = ("Cheap Shot", "Ambush", "Garrote", "Sap")
CC = ("Cheap Shot", "Kidney Shot", "Gouge", "Blind", "Sap", "Kick")
DEFENSIVE = ("Evasion", "Vanish", "Sprint", "Preparation")
COOLDOWNS = DEFENSIVE + ("Cold Blood",)


def hostile_player(guid: str, flags: str) -> bool:
    try:
        return guid.startswith("Player-") and bool(int(flags, 16) & HOSTILE_PLAYER)
    except ValueError:
        return False


def detect_build(casts: Counter) -> str | None:
    if casts.get("Death Mark"):
        return "Subtlety Death Mark"
    if casts.get("Mutilate"):
        return "Asn Muti"
    return None


# ---------------------------------------------------------------- reading one log

def scan_events(path: Path, guid_name: str):
    """One pass for what read_fights does not keep: encounters, deaths, zones and the PvP exchanges."""
    year = dt.date.fromtimestamp(path.stat().st_mtime).year
    want = cl.norm(guid_name)
    me = None
    encounters, cur = [], None
    zone, zones = None, []          # (t, zone name)
    deaths = []                     # times you died
    pvp = []                        # raw PvP events in order
    with open(path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            p = cl.parse_line(line, year)
            if not p:
                continue
            t, f = p
            ev = f[0]
            if ev == "ENCOUNTER_START" and len(f) > 4:
                cur = {"start": t, "id": f[1], "boss": f[2], "difficulty": f[3], "group": int(f[4] or 0)}
            elif ev == "ENCOUNTER_END" and cur and len(f) > 5:
                cur.update(end=t, kill=f[5] == "1")
                encounters.append(cur)
                cur = None
            elif ev == "ZONE_CHANGE" and len(f) > 2:
                zones.append((t, f[2]))
                zone = f[2]
            if len(f) < 9:
                continue
            src, sname, sflags, dst, dname, dflags = f[1], f[2], f[3], f[5], f[6], f[7]
            if me is None:
                if src.startswith("Player-") and cl.norm(sname) == want:
                    me = src
                elif dst.startswith("Player-") and cl.norm(dname) == want:
                    me = dst
            if me is None:
                continue
            if ev == "UNIT_DIED" and dst == me:
                deaths.append(t)
            mine_out = src == me and hostile_player(dst, dflags)
            mine_in = dst == me and hostile_player(src, sflags)
            if mine_out or mine_in:
                pvp.append((t, ev, f, zone, "out" if mine_out else "in"))
            elif ev in ("UNIT_DIED", "PARTY_KILL") and hostile_player(dst, dflags):
                pvp.append((t, ev, f, zone, "death"))
            elif src == me and ev == "SPELL_CAST_SUCCESS" and len(f) > 10 and f[10] in COOLDOWNS + ("Stealth",):
                pvp.append((t, ev, f, zone, "self"))
    return me, encounters, zones, deaths, pvp


def merge(fights: list, start: float, end: float, boss: str) -> cl.Fight | None:
    fs_ = [x for x in fights if x.start is not None and start - 5 <= x.start <= end]
    if not fs_:
        return None
    m = cl.Fight()
    m.start, m.end, m.boss = min(x.start for x in fs_), max(x.end for x in fs_), boss
    for x in fs_:
        m.damage.update(x.damage)
        m.casts.update(x.casts)
        m.target_damage.update(x.target_damage)
        m.target_names.update(x.target_names)
        m.immune.update(x.immune)
        for k, v in x.cast_times.items():
            m.cast_times[k] += v
        for k, v in x.auras.items():
            m.auras[k] += v
    for k in m.auras:
        m.auras[k].sort()
    return m


def pve_records(path: Path, character: str, encounters, deaths) -> list[dict]:
    if not encounters:
        return []
    _, fights, _ = cl.read_fights(path, character, tail_bytes=1 << 40)
    out = []
    for e in encounters:
        m = merge(fights, e["start"], e["end"], e["boss"])
        pull = e["end"] - e["start"]
        rec = {"log": path.name, "start": e["start"], "boss": e["boss"], "encounter": e["id"],
               "group": e["group"], "kill": e["kill"], "pull": round(pull, 1)}
        died = next((d for d in deaths if e["start"] <= d <= e["end"] + 1), None)
        rec["died_at"] = round(died - e["start"], 1) if died else None
        if m is None or m.total == 0:
            out.append({**rec, "engaged": False})
            continue
        s = cl.summarize(m)
        u = s["uptimes"]
        rec.update(engaged=True, build=detect_build(m.casts), active=round(s["length"], 1), dps=round(s["dps"], 1),
                   idle=round(s["idle"] / s["length"], 3), targets=s["targets"],
                   uptimes={k: round(v, 3) for k, v in u.items()},
                   casts={k: m.casts.get(k, 0) for k in ("Death Mark", "Ghostly Strike", "Garrote", "Rupture",
                                                         "Slice and Dice", "Vanish", "Preparation", "Mutilate",
                                                         "Eviscerate", "Hemorrhage")},
                   top=[[k, v] for k, v in Counter(s["damage"]).most_common(4)],
                   immune=dict(s["immune"]))
        out.append(rec)
    return out


def pvp_records(path: Path, me: str, zones, deaths, pvp) -> list[dict]:
    """Group the PvP exchanges into engagements, and engagements into battleground matches."""
    def zone_at(t):
        z = None
        for zt, name in zones:
            if zt > t:
                break
            z = name
        return z

    # A match: from entering a battleground zone until leaving it.
    matches, inside = [], None
    for zt, name in zones:
        if name in BATTLEGROUNDS and (inside is None or inside["zone"] != name):
            inside = {"zone": name, "start": zt, "end": None}
            matches.append(inside)
        elif name not in BATTLEGROUNDS and inside is not None:
            inside["end"] = zt
            inside = None

    def match_of(t):
        return next((i for i, m in enumerate(matches) if m["start"] <= t <= (m["end"] or float("inf"))), None)

    engagements, cur, last = [], None, None
    recent_hits: dict[str, float] = {}
    for t, ev, f, zone, kind in pvp:
        if kind in ("out", "in"):
            if cur is None or t - last > PVP_GAP:
                cur = {"start": t, "end": t, "out": Counter(), "in": Counter(), "casts": Counter(), "cast_seq": [],
                       "enemies": set(), "kills": 0, "killing_blows": 0, "died": False, "defensive": Counter(),
                       "zone": zone_at(t), "match": match_of(t)}
                engagements.append(cur)
            if ev == "PARTY_KILL":
                cur["killing_blows"] += kind == "out"
                continue
            cur["end"] = last = t
            other = f[5] if kind == "out" else f[1]
            cur["enemies"].add(f[6] if kind == "out" else f[2])
            if ev in cl.DAMAGE:
                amt = cl.damage_amount(ev, f) or 0
                ability = "Melee" if ev.startswith("SWING") else f[10]
                cur[kind][ability] += amt
                if kind == "out":
                    recent_hits[other] = t
            if kind == "out" and ev == "SPELL_CAST_SUCCESS" and len(f) > 10:
                cur["casts"][f[10]] += 1
                cur["cast_seq"].append((round(t - cur["start"], 1), f[10]))
        elif kind == "self" and cur is not None and t - last <= PVP_GAP:
            cur["defensive"][f[10]] += 1
            if f[10] != "Stealth":
                cur["casts"][f[10]] += 1
        elif kind == "death" and cur is not None and t - last <= PVP_GAP + KILL_CREDIT:
            if ev == "UNIT_DIED" and t - recent_hits.get(f[5], -1e9) <= KILL_CREDIT:
                cur["kills"] += 1
    for d in deaths:
        e = next((e for e in engagements if e["start"] <= d <= e["end"] + 3), None)
        if e:
            e["died"] = True
            e["died_at"] = round(d - e["start"], 1)

    out = []
    for e in engagements:
        dur = max(1.0, e["end"] - e["start"])
        dealt, taken = sum(e["out"].values()), sum(e["in"].values())
        if dealt == 0 and taken < 300:
            continue  # a stray tick or a sap with nothing after it
        first = e["cast_seq"][0][1] if e["cast_seq"] else None
        opener = first if first in OPENERS else None
        m = e["match"]
        out.append({"log": path.name, "start": e["start"], "length": round(dur, 1), "zone": e["zone"],
                    "bg": matches[m]["zone"] if m is not None else None,
                    "match_start": matches[m]["start"] if m is not None else None,
                    "enemies": len(e["enemies"]), "dealt": dealt, "taken": taken,
                    "kills": e["kills"], "killing_blows": e["killing_blows"], "died": e["died"],
                    "died_at": e.get("died_at"), "opener": opener, "first": first,
                    "cc": {k: e["casts"].get(k, 0) for k in CC},
                    "defensive": {k: e["defensive"].get(k, 0) for k in COOLDOWNS},
                    "top": [[k, v] for k, v in e["out"].most_common(4)]})
    return out


# ---------------------------------------------------------------- sim reference for PvE

class SimRef:
    def __init__(self, cache: dict):
        self.cache = cache
        self.data = None

    def get(self, build: str | None, length: float, group: int) -> float | None:
        if build is None:
            return None
        L = max(SIM_BUCKET, round(length / SIM_BUCKET) * SIM_BUCKET)
        mode = "dungeon" if group <= 5 else "raid"
        ch = json.loads((fs.CACHE_DIR / "character.json").read_text())
        key = f"{build}|{L}|{mode}|{ch.get('fetched', '')}|{fs.tools_dir().name}"
        if key in self.cache:
            return self.cache[key]
        if self.data is None:
            self.data = fs.Data(fs.tools_dir())
            self.presets = {b["name"]: b for b in self.data.presets()}
        eq = {i["slot"]: i for i in ch["items"]}
        mh = fs.Weapon(self.data, eq["MAIN_HAND"]["id"], eq["MAIN_HAND"].get("enchant"), "")
        oh = fs.Weapon(self.data, eq["OFF_HAND"]["id"], eq["OFF_HAND"].get("enchant"), "")
        siml = fs.build_siml(self.data, ch, self.presets[build]["talents"], False, mh, oh, SIM_ITER)
        siml = siml.replace("  duration 180\n", f"  duration {L}\n").replace("  duration_variation 5\n",
                                                                             "  duration_variation 2\n")
        if mode == "dungeon":
            siml = fs.dungeon_siml(siml)
        wd = fs.CACHE_DIR / "runs" / "history"
        wd.mkdir(parents=True, exist_ok=True)
        print(f"  sim {build}, {L}s, {mode}", file=sys.stderr, flush=True)
        dps = fs.sim_metrics(fs.run_sim(self.data, siml, wd, mode, full=True), SIM_ITER, L)["dps"]
        self.cache[key] = round(dps, 1)
        return self.cache[key]


# ---------------------------------------------------------------- report

def night(ts: float) -> str:
    """Play nights run past midnight: anything before 06:00 belongs to the day before."""
    d = dt.datetime.fromtimestamp(ts) - dt.timedelta(hours=6)
    return d.strftime("%Y-%m-%d")


def med(xs):
    xs = [x for x in xs if x is not None]
    return statistics.median(xs) if xs else None


def pct(x, digits=0):
    return "–" if x is None else f"{x * 100:.{digits}f}%"


def report(h: dict) -> str:
    L = ["# Fight history", "",
         f"Updated {dt.datetime.now():%Y-%m-%d %H:%M}. {len(h['pve'])} boss pulls and {len(h['pvp'])} PvP fights "
         f"from {len(h['logs'])} combat logs.", ""]
    pve = [r for r in h["pve"] if r.get("engaged")]
    if pve:
        L += ["## Boss pulls by night", "",
              "% of sim compares your DPS with a sim of a pull of the same length on the same build "
              "(raid buffs in raids, none in dungeons); extra targets and fight-specific buffs can push it past 100%.",
              "",
              "| Night | Build | Pulls | Kills | % of sim (median / best) | Idle | Garrote | Rupture | SnD | "
              "Vanish per pull | Died in |", "|---|---|---|---|---|---|---|---|---|---|---|"]
        by = defaultdict(list)
        for r in pve:
            by[(night(r["start"]), r.get("build") or "other")].append(r)
        for (n, b), rs in sorted(by.items()):
            ps = [r["dps"] / r["sim"] for r in rs if r.get("sim")]
            L.append(f"| {n} | {b} | {len(rs)} | {sum(r['kill'] for r in rs)} | "
                     f"{pct(med(ps))} / {pct(max(ps) if ps else None)} | {pct(med([r['idle'] for r in rs]))} | "
                     f"{pct(med([r['uptimes'].get('Garrote') for r in rs]))} | "
                     f"{pct(med([r['uptimes'].get('Rupture') for r in rs]))} | "
                     f"{pct(med([r['uptimes'].get('Slice and Dice') for r in rs]))} | "
                     f"{statistics.mean(r['casts'].get('Vanish', 0) for r in rs):.1f} | "
                     f"{sum(1 for r in rs if r.get('died_at'))}/{len(rs)} |")
        L += ["", "## Every boss pull (newest first)", "",
              "| When | Boss | Result | Build | DPS | Sim | % | Idle | Garrote | Rupture | SnD | DM | Van | Prep | "
              "Died |", "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
        for r in sorted(pve, key=lambda r: -r["start"])[:60]:
            u, c = r["uptimes"], r["casts"]
            L.append(f"| {dt.datetime.fromtimestamp(r['start']):%m-%d %H:%M} | {r['boss']} | "
                     f"{'kill' if r['kill'] else 'wipe'} | {r.get('build') or 'other'} | {r['dps']:.0f} | "
                     f"{r['sim']:.0f} | {pct(r['dps'] / r['sim'])} | " if r.get("sim") else
                     f"| {dt.datetime.fromtimestamp(r['start']):%m-%d %H:%M} | {r['boss']} | "
                     f"{'kill' if r['kill'] else 'wipe'} | {r.get('build') or 'other'} | {r['dps']:.0f} | – | – | ")
            L[-1] += (f"{pct(r['idle'])} | {pct(u.get('Garrote'))} | {pct(u.get('Rupture'))} | "
                      f"{pct(u.get('Slice and Dice'))} | {c.get('Death Mark', 0)} | {c.get('Vanish', 0)} | "
                      f"{c.get('Preparation', 0)} | {'%.0fs' % r['died_at'] if r.get('died_at') else ''} |")
        best = {}
        for r in pve:
            if r.get("sim") and (r["boss"] not in best or r["dps"] > best[r["boss"]]["dps"]):
                best[r["boss"]] = r
        L += ["", "## Best pull per boss", "", "| Boss | DPS | % of sim | When | Result |", "|---|---|---|---|---|"]
        for b, r in sorted(best.items()):
            L.append(f"| {b} | {r['dps']:.0f} | {pct(r['dps'] / r['sim'])} | "
                     f"{dt.datetime.fromtimestamp(r['start']):%m-%d %H:%M} | {'kill' if r['kill'] else 'wipe'} |")

    pvp = h["pvp"]
    if pvp:
        L += ["", "## PvP by night", "",
              "A fight is one exchange with enemy players, ending after 12 s with none. Kills: an enemy player who "
              "died within 15 s of your damage (killing blows in brackets). Opened = fights whose first ability of yours "
              "was a stealth opener (Cheap Shot, Ambush, Garrote or Sap). Defensive = Evasion, Vanish, Sprint or "
              "Preparation.", "",
              "| Night | Where | Fights | Kills (KB) | Deaths | Damage done / taken | Opened | Cheap Shot | "
              "Kidney | Kick | Blind | Gouge | Defensive used when you died |", "|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
        by = defaultdict(list)
        for r in pvp:
            by[(night(r["start"]), r["bg"] or "world")].append(r)
        for (n, w), rs in sorted(by.items()):
            dead = [r for r in rs if r["died"]]
            used = sum(1 for r in dead if any(v for k, v in r["defensive"].items() if k != "Cold Blood"))
            dealt, taken = sum(r["dealt"] for r in rs), sum(r["taken"] for r in rs)
            L.append(f"| {n} | {w} | {len(rs)} | {sum(r['kills'] for r in rs)} ({sum(r['killing_blows'] for r in rs)})"
                     f" | {len(dead)} | {dealt / 1000:.0f}k / {taken / 1000:.0f}k | "
                     f"{sum(1 for r in rs if r['opener'])}/{len(rs)} | {sum(r['cc']['Cheap Shot'] for r in rs)} | "
                     f"{sum(r['cc']['Kidney Shot'] for r in rs)} | {sum(r['cc']['Kick'] for r in rs)} | "
                     f"{sum(r['cc']['Blind'] for r in rs)} | {sum(r['cc']['Gouge'] for r in rs)} | "
                     f"{used}/{len(dead)} |")
        L += ["", "## Recent PvP fights (newest first)", "",
              "| When | Where | Length | Enemies | Opener | Dealt | Taken | Kills | Died | Cooldowns |",
              "|---|---|---|---|---|---|---|---|---|---|"]
        for r in sorted(pvp, key=lambda r: -r["start"])[:40]:
            d = ", ".join(f"{k} {v}" for k, v in r["defensive"].items() if v) or "none"
            L.append(f"| {dt.datetime.fromtimestamp(r['start']):%m-%d %H:%M} | {r['bg'] or r['zone'] or 'world'} | "
                     f"{r['length']:.0f}s | {r['enemies']} | {r['opener'] or '–'} | {r['dealt']:,} | {r['taken']:,} | "
                     f"{r['kills']} | {'%.0fs' % r['died_at'] if r['died'] and r.get('died_at') is not None else ''} | "
                     f"{d} |")
    return "\n".join(L) + "\n"


# ---------------------------------------------------------------- main

def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--report", action="store_true", help="print the stored report without reading logs")
    ap.add_argument("--rebuild", action="store_true", help="forget stored fights and read every log again")
    ap.add_argument("--no-sim", action="store_true", help="skip the sim comparison (fast)")
    ap.add_argument("--log-dir")
    a = ap.parse_args()
    cfg = fs.load_config()
    character = cfg.get("character")
    if not character:
        fs.die("set character in ~/.config/forever-sim/config.toml")
    OUT.mkdir(parents=True, exist_ok=True)
    h = json.loads(HIST.read_text()) if HIST.exists() else {}
    if a.rebuild or h.get("schema") != SCHEMA:
        h = {"schema": SCHEMA, "logs": {}, "pve": [], "pvp": [], "sims": h.get("sims", {})}  # sims stay valid

    if not a.report:
        log_dir = Path(a.log_dir or cfg.get("log_dir") or fs.DEFAULT_LOG_DIR)
        sims = SimRef(h["sims"])
        for path in sorted(log_dir.glob("WoWCombatLog*.txt"), key=lambda p: p.stat().st_mtime):
            st = path.stat()
            seen = h["logs"].get(path.name)
            if seen and seen["size"] == st.st_size:
                continue
            print(f"reading {path.name} ({st.st_size >> 20} MB)", file=sys.stderr, flush=True)
            me, encounters, zones, deaths, pvp = scan_events(path, character)
            h["pve"] = [r for r in h["pve"] if r["log"] != path.name]
            h["pvp"] = [r for r in h["pvp"] if r["log"] != path.name]
            if me:
                h["pve"] += pve_records(path, character, encounters, deaths)
                h["pvp"] += pvp_records(path, me, zones, deaths, pvp)
            h["logs"][path.name] = {"size": st.st_size, "read": dt.datetime.now().isoformat(timespec="seconds")}
            HIST.write_text(json.dumps(h))
        if not a.no_sim:
            for r in h["pve"]:
                if r.get("engaged") and r.get("sim") is None and r.get("build"):
                    r["sim"] = sims.get(r["build"], r["active"], r["group"])
                    HIST.write_text(json.dumps(h))
        h["pve"].sort(key=lambda r: r["start"])
        h["pvp"].sort(key=lambda r: r["start"])
        HIST.write_text(json.dumps(h))
    text = report(h)
    (OUT / "report.md").write_text(text)
    print(text)


if __name__ == "__main__":
    main()
