"""Players like you": each raider's kill against Warcraft Logs' ranked kills of the same boss by the same spec, at a
similar item level and fight length (design decision, 2026-12-16: the sim never fights a mechanic, so the grade's parse
blends it half and half with this).

Where the numbers come from (checked 2026-12-16 on Well of Sorrow, Balance):
- worldData.encounter.characterRankings pages (100 entries, about 1 point each) carry every ranked kill's DPS over the
  whole fight, its length and the player's average item level (bracketData). Item level barely predicts DPS in
  Forever (r 0.16; nearly everyone is 60 to 62); fight length predicts more (r -0.35), so peers match on both.
- The list stops at 2,000 entries, sorted best first, and has no item-level filter. The ranked kills below it are
  counted from totalParses, which any report's rankings give for a spec on a boss (3,019 there): they are all below
  the list's slowest, and are taken to have the list's share of peers. A Balance druid's 587 DPS came out at 40 against
  Warcraft Logs' own 41.
- The raider's figure is damage over the whole pull (Warcraft Logs' measure), not per second alive.

Kills only (the site ranks nothing else); damage dealers and tanks; a pull a damage dealer spent healing is left out.
Rankings are cached a week per boss and spec in ~/.cache/forever-sim/wcl/peers/. Rankings pages also draw on a
separate "database points" allowance besides the hourly 1000 points: asking each entry's gear (includeCombatantInfo)
used it up after about 30 boss and spec lists on 2026-12-16, so gear is not asked for here.
"""
from __future__ import annotations

import gzip
import json
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "scripts"))
import forever_sim as fs  # noqa: E402
import wcl  # noqa: E402

CACHE = fs.CACHE_DIR / "wcl" / "peers"
TTL = 7 * 24 * 3600
ILVL = 1.0           # item levels either side that count as "like you"
LENGTH = 0.25        # fight length within this share either side
MIN_PEERS = 20       # fewer and the raider gets no peer figure (the sim stands alone)
BUDGET = 850         # stop fetching once this many of the hour's 1000 points are spent
MAX_PAGES = 25
SKIP_SLOTS = (3, 18)  # shirt, tabard
# our spec names -> the site's
SPEC_WCL = {"Subtlety Death Mark": "Subtlety", "Mutilate": "Assassination"}

RANK_Q = """query($e: Int!, $c: String!, $s: String!, $p: Int!) { worldData { encounter(id: $e) {
  characterRankings(className: $c, specName: $s, metric: dps, page: $p) } } }"""
TOTAL_Q = """query($code: String!, $f: [Int]) { reportData { report(code: $code) {
  rankings(playerMetric: dps, fightIDs: $f) } } }"""
RATE_Q = "{ rateLimitData { pointsSpentThisHour } }"


def avg_ilvl(gear: list) -> float | None:
    """Average item level of a COMBATANT_INFO gear list (trinkets.gear), empty slots, shirt and tabard left out."""
    v = [it[2] for k, it in enumerate(gear) if k not in SKIP_SLOTS and it[0] and len(it) > 2]
    return sum(v) / len(v) if v else None


def _spent() -> float:
    return wcl.query(RATE_Q)["rateLimitData"]["pointsSpentThisHour"]


_REFUSED: list[str] = []   # once the site refuses, ask nothing more this run (cached lists still count)


def rankings(eid: int, cls: str, spec: str, floor: float = 0.0) -> dict | None:
    """{"entries": [[amount, item level, seconds]] best first, "total": ranked kills, "complete", "at"} for one boss and
    spec, read only as far down as `floor` (the slowest of our kills to place): every kill below it is counted from
    the total, so a full list is never needed. Rankings pages draw on Warcraft Logs' "database points" too, about 200
    pages an hour (2026-12-16), so this saves most of them. Cached a week, and extended when a later night needs to
    read deeper. None when the site has no kills for the spec."""
    spec = SPEC_WCL.get(spec, spec)
    f = CACHE / f"{eid}-{cls}-{spec}.json.gz".replace(" ", "_")
    d = None
    if f.exists():
        d = json.loads(gzip.decompress(f.read_bytes()))
        if time.time() - d["at"] >= TTL:
            d = None
        elif d.get("complete") or (d["entries"] and d["entries"][-1][0] < floor):
            return d if d["entries"] else None   # a spec the site has no kills for is cached as empty
    if _REFUSED:
        raise wcl.WclError(_REFUSED[0])
    if _spent() > BUDGET:
        raise wcl.WclError(f"Warcraft Logs points for this hour nearly spent: peers for {spec} {cls} skipped")
    entries = d["entries"] if d else []
    first = d.get("first") if d else None
    complete = False
    p = len(entries) // 100
    while p < MAX_PAGES:
        p += 1
        # strict: a refused page ("no database points remaining") must not pass for the end of the list
        r = wcl.query(RANK_Q, {"e": eid, "c": cls, "s": spec, "p": p}, strict=True)["worldData"]["encounter"]
        cr = (r or {}).get("characterRankings") or {}
        for x in cr.get("rankings") or []:
            first = first or x.get("report")
            entries.append([x["amount"], x.get("bracketData") or 0, x["duration"] / 1000])
        if not cr.get("hasMorePages"):
            complete = True
            break
        if entries and entries[-1][0] < floor:
            break
    total = d["total"] if d else len(entries)
    if first and not (complete and len(entries) < 2000) and total <= len(entries):
        # the list goes on (or is cut at 2,000): any report's rankings say how many ranked kills there are in all
        rep = wcl.query(TOTAL_Q, {"code": first["code"], "f": [first["fightID"]]}, strict=True)["reportData"]["report"]
        for dd in (rep.get("rankings") or {}).get("data") or []:
            for b in (dd.get("roles") or {}).values():
                for ch in b.get("characters") or []:
                    if ch.get("class") == cls and ch.get("spec") == spec and ch.get("totalParses"):
                        total = max(total, int(ch["totalParses"]))
    complete = complete and len(entries) < 2000
    out = {"entries": entries, "total": max(total, len(entries)), "complete": complete, "first": first,
           "at": d["at"] if d else time.time()}
    CACHE.mkdir(parents=True, exist_ok=True)
    f.write_bytes(gzip.compress(json.dumps(out).encode()))
    return out if entries else None


def percentile(data: dict, amount: float, ilvl: float, seconds: float, world: float | None = None) -> dict | None:
    """{"pct", "n"}: the share of ranked kills by players like this one (item level within ILVL, fight length within
    LENGTH) that this kill beat. Kills the list was not read down to (below the 2,000 cut-off, or below our slowest
    kill) are all slower: they are counted from the total, with the share of peers among the slower kills read."""
    es = data["entries"]
    if es and amount < es[-1][0] and data["total"] > len(es):
        # below the last kill Warcraft Logs lists (its 2,000 cut-off): the list cannot place this kill. Warcraft
        # Logs' own percentile can't either: the peers' share among the unlisted kills is unknown (lower item levels
        # sit there), and assuming the listed share just returns that percentile. So no fair figure ("cut").
        return {"cut": True}
    like = [abs(e[1] - ilvl) <= ILVL and abs(e[2] - seconds) <= LENGTH * seconds for e in es]
    unread = max(0, data["total"] - len(es))
    slower = [k for e, k in zip(es, like) if e[0] < amount]
    share = (sum(slower) / len(slower)) if len(slower) >= 100 else (sum(like) / len(es))
    above = sum(1 for e, k in zip(es, like) if k and e[0] >= amount)
    below = sum(slower) + unread * share
    if above + below < MIN_PEERS:
        return None
    return {"pct": round(100 * below / (above + below), 1), "n": round(above + below)}


def annotate(people: list[dict], real: list[dict]) -> list[str]:
    """Put u["peer"] on each kill pull of each damage dealer and tank, and o["peer"] = {"pct", "kills", "n"} (kills
    weighted by length). Returns warnings."""
    warn = []

    def kills(o):
        for u in o["pulls"]:
            e = real[u["i"]]
            if not e["kill"] or not e.get("eid") or not u["len"] or (o["role"] == "Damage" and u["heal"] > u["dmg"]):
                continue
            gear = (e.get("gear") or {}).get(o["guid"])
            il = avg_ilvl(gear) if gear else None
            if il is not None:
                yield u, e, il

    # how far down each boss and spec list must be read: our slowest kill on it, less a margin
    floor = {}
    for o in people:
        if o["role"] != "Healer":
            for u, e, _ in kills(o):
                k = (e["eid"], o["cls"], o["spec"])
                floor[k] = min(floor.get(k, 1e18), 0.9 * u["dmg"] / u["len"])
    for o in people:
        if o["role"] == "Healer":
            continue
        got, cut = [], False
        for u, e, il in kills(o):
            try:
                data = rankings(e["eid"], o["cls"], o["spec"], floor[(e["eid"], o["cls"], o["spec"])])
            except wcl.WclError as x:
                if not _REFUSED:
                    _REFUSED.append(f"no more Warcraft Logs rankings this run ({x}): the rest of the parses are the "
                                    "sim alone")
                if _REFUSED[0] not in warn:
                    warn.append(_REFUSED[0])
                continue
            if not data:
                continue
            wp = (u.get("world") or {}).get("pct") if (u.get("world") or {}).get("metric", "dps") == "dps" else None
            p = percentile(data, u["dmg"] / u["len"], il, u["len"], wp)
            if p and p.get("cut"):
                cut = True      # a kill the list can't place: averaging the rest would flatter, so no figure
                continue
            if p:
                u["peer"] = {**p, "ilvl": round(il, 1), "amount": round(u["dmg"] / u["len"])}
                got.append((p["pct"], u["len"], p["n"]))
        if got and not cut:
            w = sum(L for _, L, _ in got)
            o["peer"] = {"pct": round(sum(p * L for p, L, _ in got) / w, 1), "kills": len(got),
                         "n": round(sum(n for _, _, n in got) / len(got))}
    return warn
