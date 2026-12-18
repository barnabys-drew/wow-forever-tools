"""Gear tips from the top of Warcraft Logs, priced by the sim (design decision, 2026-12-16): which trinkets the best players of a
spec wear on the night's bosses, when they press them, and for melee which weapons they bring to each boss.

- Gear: the first page of characterRankings with includeCombatantInfo (the top 100 kills, each with its gear in the
  game's slot order: 12 and 13 trinkets, 15 to 17 weapons). One page per boss and spec, cached a week: asking gear on
  every page used up Warcraft Logs' "database points" after about 30 lists, so only the top is read.
- Timing: the casts of their on-use trinkets in the top 5 kills' own reports (one small events query each, cached),
  as seconds from the pull.
- Price: a trinket or weapon the top players favour and the raider does not wear is simmed in the raider's own gear
  (spec_sim swap, the raider's own enchant kept on a weapon) at the night's typical kill length. A tip shows only when
  the sim gains at least MIN_GAIN; the raider may not own the item, so it reads as something worth getting.
Rows go in the raider's checks table as information (ok None), with a card bullet when the sim gains. Grades never
move.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import statistics as st
import sys
import time
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "scripts"))
import forever_sim as fs  # noqa: E402
import spec_sim  # noqa: E402
import wcl  # noqa: E402
import peers  # noqa: E402
import trinkets  # noqa: E402

CACHE = fs.CACHE_DIR / "wcl" / "topgear"
SIMS = fs.CACHE_DIR / "raids" / "gear-sims.json"
TTL = 7 * 24 * 3600
TIMING_N = 5          # top kills whose reports are read for trinket timing
POPULAR = 0.20        # share of the top 100 wearing an item before it is a candidate
MAX_TRINKETS = 2      # candidates simmed per raider
MIN_GAIN = 0.01       # sim gain (share of their DPS) before a tip is shown
SIM_ITER = 2000
# specs that swap melee weapons per boss
MELEE = {("Rogue", None), ("Warrior", "Fury"), ("Warrior", "Arms"), ("Paladin", "Retribution"),
         ("Shaman", "Enhancement"), ("Druid", "Feral")}
SLOT_ARMORY = {12: "TRINKET_1", 13: "TRINKET_2", 15: "MAIN_HAND", 16: "OFF_HAND"}

GEAR_Q = """query($e: Int!, $c: String!, $s: String!) { worldData { encounter(id: $e) {
  characterRankings(className: $c, specName: $s, metric: dps, page: 1, includeCombatantInfo: true) } } }"""
CAST_Q = """query($code: String!, $f: [Int]!, $x: String!) { reportData { report(code: $code) {
  fights(fightIDs: $f) { startTime }
  events(fightIDs: $f, dataType: Casts, filterExpression: $x, limit: 200) { data } } } }"""


def _load(f: Path):
    if f.exists():
        d = json.loads(gzip.decompress(f.read_bytes()))
        if time.time() - d["at"] < TTL:
            return d
    return None


def _save(f: Path, d: dict) -> None:
    CACHE.mkdir(parents=True, exist_ok=True)
    f.write_bytes(gzip.compress(json.dumps({**d, "at": time.time()}).encode()))


def top_gear(eid: int, cls: str, spec: str) -> list[dict]:
    """The top 100 kills of a spec on a boss: [{"name", "amount", "seconds", "code", "fight", "gear": {slot: id}}]."""
    wspec = peers.SPEC_WCL.get(spec, spec)
    f = CACHE / f"{eid}-{cls}-{wspec}.json.gz".replace(" ", "_")
    d = _load(f)
    if d is not None and "full" not in d:
        d = None      # cached before full gear was kept (boss_factor sims the top players in it)
    if d is None:
        if peers._REFUSED:
            raise wcl.WclError(peers._REFUSED[0])
        r = wcl.query(GEAR_Q, {"e": eid, "c": cls, "s": wspec}, strict=True)["worldData"]["encounter"]
        out = []
        for x in ((r or {}).get("characterRankings") or {}).get("rankings") or []:
            g = {k: int(it["id"]) for k, it in enumerate(x.get("gear") or []) if k in (12, 13, 15, 16, 17)
                 and it.get("id")}
            out.append({"name": x["name"], "amount": x["amount"], "seconds": x["duration"] / 1000,
                        "code": (x.get("report") or {}).get("code"), "fight": (x.get("report") or {}).get("fightID"),
                        "gear": g,
                        # every slot, [item id, permanent enchant], in the game's slot order (boss_factor.py)
                        "all": {k: [int(it["id"]), int(it.get("permanentEnchant") or 0)]
                                for k, it in enumerate(x.get("gear") or []) if it.get("id")}})
        d = {"top": out, "full": True}
        _save(f, d)
    # JSON keeps the slot numbers as text
    return [{**t, "gear": {int(k): v for k, v in t["gear"].items()},
             "all": {int(k): v for k, v in (t.get("all") or {}).items()}} for t in d["top"]]


def press_times(e: dict, spell_ids: list[int]) -> dict[int, list[float]]:
    """{spell id: [seconds from the pull]} of one top kill's on-use trinket casts, from its report."""
    key = hashlib.sha1(json.dumps([e["code"], e["fight"], e["name"], sorted(spell_ids)]).encode()).hexdigest()[:16]
    f = CACHE / f"casts-{key}.json.gz"
    d = _load(f)
    if d is None:
        if peers._REFUSED:
            raise wcl.WclError(peers._REFUSED[0])
        x = f'source.name = "{e["name"]}" and ability.id in ({", ".join(str(i) for i in spell_ids)})'
        r = wcl.query(CAST_Q, {"code": e["code"], "f": [e["fight"]], "x": x}, strict=True)["reportData"]["report"]
        t0 = (r.get("fights") or [{}])[0].get("startTime", 0)
        out: dict[str, list[float]] = {}
        for ev in (r.get("events") or {}).get("data") or []:
            if ev.get("type") == "cast":
                out.setdefault(str(ev["abilityGameID"]), []).append(round((ev["timestamp"] - t0) / 1000, 1))
        d = {"times": out}
        _save(f, d)
    return {int(k): v for k, v in d["times"].items()}


def _spell_id(item_id: int) -> int | None:
    it = trinkets.items().get(item_id)
    for eff in (it or {}).get("itemEffects") or []:
        if eff.get("onUse") and eff.get("buffId"):
            return int(eff["buffId"])
    return None


def _name(item_id: int) -> str:
    return (trinkets.items().get(item_id) or {}).get("name") or f"item {item_id}"


_SIM_CACHE: dict | None = None


def _sim(o: dict, seconds: float, swap: dict | None) -> float | None:
    global _SIM_CACHE
    if _SIM_CACHE is None:
        _SIM_CACHE = json.loads(SIMS.read_text()) if SIMS.exists() else {}
    key = f"{o['full']}|{o['spec']}|{round(seconds)}|{json.dumps(swap, sort_keys=True)}"
    if key not in _SIM_CACHE:
        try:
            _SIM_CACHE[key] = round(spec_sim.ceiling_detail(o["full"], o["cls"], o["spec"], seconds, SIM_ITER,
                                                            swap=swap)["dps"], 1)
        except Exception as x:  # noqa: BLE001 - an item the sim lacks must not sink the report
            print(f"warning: gear sim for {o['full']} {swap} failed ({str(x)[-120:]})", file=sys.stderr)
            _SIM_CACHE[key] = None
        SIMS.parent.mkdir(parents=True, exist_ok=True)
        SIMS.write_text(json.dumps(_SIM_CACHE))
    return _SIM_CACHE[key]


def _worn(o: dict, real: list) -> dict[int, int]:
    """{slot: item id} the raider wore on most of their pulls (from the log)."""
    by = {k: Counter() for k in (12, 13, 15, 16)}
    for e in real:
        g = (e.get("gear") or {}).get(o["guid"])
        if g and len(g) > 16:
            for k in by:
                if g[k][0]:
                    by[k][g[k][0]] += 1
    return {k: c.most_common(1)[0][0] for k, c in by.items() if c}


def _fmt(sec: float) -> str:
    return f"{int(sec // 60)}:{int(sec % 60):02d}"


def rows(o: dict, real: list) -> tuple[list[dict], list[str]]:
    """(checklist rows, warnings) of gear tips for one damage dealer or tank."""
    import checklists as ck
    if o["role"] == "Healer" or not spec_sim.simmable(o["cls"], o["spec"]):
        return [], []
    kills = [(real[u["i"]], u) for u in o["pulls"] if real[u["i"]]["kill"] and real[u["i"]].get("eid")]
    if not kills:
        return [], []
    out, warn = [], []
    tops = {}
    for e, _ in kills:
        if e["eid"] in tops:
            continue
        try:
            tops[e["eid"]] = (e["boss"], top_gear(e["eid"], o["cls"], o["spec"]))
        except wcl.WclError as x:
            if not peers._REFUSED:
                peers._REFUSED.append(f"no more Warcraft Logs rankings this run ({x})")
            warn.append(peers._REFUSED[0])
    tops = {k: v for k, v in tops.items() if v[1]}
    if not tops:
        return [], warn
    mine = _worn(o, real)
    length = st.median(u["len"] for _, u in kills)
    src = "Warcraft Logs top 100 kills of the spec on these bosses; DPS from the sim in their own gear"
    spec_name = f"{peers.SPEC_WCL.get(o['spec'], o['spec'])} {o['cls'].lower()}s"

    # ---- trinkets: what the top wear, and what the sim says one would be worth in the raider's gear
    allt = [t for _, top in tops.values() for t in top]
    share = Counter()
    for t in allt:
        for iid in {t["gear"].get(12), t["gear"].get(13)} - {None}:
            share[iid] += 1
    have = {mine.get(12), mine.get(13)}
    favs = [(iid, c / len(allt)) for iid, c in share.most_common(6)]
    if favs:
        out.append(ck.R("Trinkets the top players wear",
                        ", ".join(f"{_name(i)} {s * 100:.0f}%" for i, s in favs[:4]),
                        "information", None, src))
    base = None
    for iid, s in [(i, s) for i, s in favs if i not in have and s >= POPULAR][:MAX_TRINKETS]:
        base = base if base is not None else _sim(o, length, None)
        best = None
        for slot in (12, 13):
            if slot not in mine:
                continue
            v = _sim(o, length, {SLOT_ARMORY[slot]: iid})
            if v is not None and base and (best is None or v > best[0]):
                best = (v, slot)
        if best and base and best[0] / base - 1 < MIN_GAIN:
            out.append(ck.R(f"Trinket: {_name(iid)}", f"worn by {s * 100:.0f}% of the top {spec_name}, but in your gear "
                            f"the sim gives {best[0] - base:+.0f} DPS over {_name(mine[best[1]])}: not worth chasing",
                            "information", None, src))
        elif best and base:
            gain = best[0] - base
            out.append(ck.R(f"Trinket: {_name(iid)}", f"worn by {s * 100:.0f}% of the top {spec_name}; the sim gives "
                            f"+{gain:.0f} DPS ({100 * gain / base:.0f}%) in place of {_name(mine[best[1]])}",
                            "information", None, src,
                            fix=f"Worth getting: {_name(iid)}, worn by {s * 100:.0f}% of the top {spec_name} on these "
                                f"bosses; in your gear the sim gives +{gain:.0f} DPS over {_name(mine[best[1]])}"))

    # ---- timing: when the top players press the on-use trinkets this raider wears
    for iid in [i for i in have if i and trinkets.on_use(i)]:
        sid = _spell_id(iid)
        users = [t for t in allt if iid in (t["gear"].get(12), t["gear"].get(13)) and t.get("code")][:TIMING_N]
        if not sid or not users:
            continue
        firsts, gaps = [], []
        for t in users:
            try:
                ts = sorted(press_times(t, [sid]).get(sid, []))
            except wcl.WclError as x:
                warn.append(str(x))
                break
            if ts:
                firsts.append(ts[0])
                gaps += [b - a for a, b in zip(ts, ts[1:])]
        if len(firsts) >= 2:
            again = f", again {_fmt(st.median(gaps))} later" if gaps else ""
            out.append(ck.R(f"{_name(iid)}: when the top players press it",
                            f"first at {_fmt(st.median(firsts))} into the pull (median of {len(firsts)}){again}",
                            "information", None, "Warcraft Logs: casts in the top kills' own reports"))

    # ---- weapons, melee: what the top bring to each boss, priced on that boss's length; one row per weapon
    if (o["cls"], o["spec"]) in MELEE or (o["cls"], None) in MELEE:
        found: dict[int, list] = {}
        for eid, (boss, top) in tops.items():
            mh = Counter(t["gear"].get(15) for t in top if t["gear"].get(15))
            if not mh:
                continue
            iid, c = mh.most_common(1)[0]
            if iid == mine.get(15) or c / len(top) < POPULAR:
                continue
            L = st.median(u["len"] for e, u in kills if e["eid"] == eid)
            b, v = _sim(o, L, None), _sim(o, L, {"MAIN_HAND": iid})
            if b and v and v / b - 1 >= MIN_GAIN:
                found.setdefault(iid, []).append((boss, c / len(top), v - b, (v - b) / b))
        for iid, hits in found.items():
            share = sum(h[1] for h in hits) / len(hits)
            gain, rel = sum(h[2] for h in hits) / len(hits), sum(h[3] for h in hits) / len(hits)
            where = hits[0][0] if len(hits) == 1 else f"{len(hits)} of {len(tops)} bosses"
            on = f"on {hits[0][0]}" if len(hits) == 1 else f"on {where}"
            out.append(ck.R(f"Weapon: {_name(iid)}",
                            f"main hand for {share * 100:.0f}% of the top {spec_name} {on}; the sim gives about "
                            f"+{gain:.0f} DPS ({100 * rel:.0f}%) over {_name(mine.get(15, 0))}",
                            "information", None, src,
                            fix=f"Worth getting: {_name(iid)}, the main hand of {share * 100:.0f}% of the top "
                                f"{spec_name} {on}; in your gear the sim gives about +{gain:.0f} DPS over "
                                f"{_name(mine.get(15, 0))}"))
    return out, warn
