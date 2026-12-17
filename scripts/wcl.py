#!/usr/bin/env python3
"""Warcraft Logs (forever.warcraftlogs.com) world percentiles for a raid report.

    wcl.py save id         copy the API Client ID first; reads it from the Windows clipboard into the creds file
    wcl.py save secret     same for the Client Secret
    wcl.py save both       both at once, from a copied block that labels them "Client ID ..." and "Client Secret ..."
    wcl.py check           get a token and run a tiny query: proves the credentials work
    wcl.py report CODE     print each kill's world percentiles from an uploaded report (CODE or the report URL)

Credentials live in ~/.config/forever-sim/warcraftlogs.env (chmod 600), made at https://www.warcraftlogs.com/api/clients/.
Nothing here ever prints a credential: `save` shows only the first and last 4 characters and the length.

Warcraft Logs ranks kills only, so wipes have no world percentile. A report has to be uploaded to the site first
(their uploader app); the API reads uploaded reports, it does not take log files.
"""
from __future__ import annotations

import base64
import json
import os
import re
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

CREDS = Path.home() / ".config" / "forever-sim" / "warcraftlogs.env"
TOKEN_CACHE = Path.home() / ".cache" / "forever-sim" / "wcl-token.json"
TOKEN_URL = "https://www.warcraftlogs.com/oauth/token"
# Forever has its own subdomain; the shared www endpoint is the fallback.
API_URLS = ["https://forever.warcraftlogs.com/api/v2/client", "https://www.warcraftlogs.com/api/v2/client"]
UA = "raid-report (personal use)"
KEYS = {"id": "WCL_CLIENT_ID", "secret": "WCL_CLIENT_SECRET"}

# Warcraft Logs parse colours, by percentile.
COLOURS = [(100, "#e5cc80", "Gold"), (99, "#e268a8", "Pink"), (95, "#ff8000", "Orange"), (75, "#a335ee", "Purple"),
           (50, "#0070ff", "Blue"), (25, "#1eff00", "Green"), (0, "#9d9d9d", "Grey")]


class WclError(Exception):
    pass


def colour(pct: float) -> tuple[str, str]:
    for cut, hex_, name in COLOURS:
        if pct >= cut:
            return hex_, name
    return COLOURS[-1][1], COLOURS[-1][2]


def mask(v: str) -> str:
    return f"{v[:4]}…{v[-4:]} ({len(v)} chars)" if len(v) > 10 else f"({len(v)} chars)"


def read_creds() -> dict:
    out = {}
    if CREDS.exists():
        for line in CREDS.read_text().splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                k, v = line.split("=", 1)
                out[k.strip()] = v.strip()
    return out


def write_creds(vals: dict) -> None:
    CREDS.parent.mkdir(parents=True, exist_ok=True)
    body = ("# Warcraft Logs API client (https://www.warcraftlogs.com/api/clients/). Never paste these into chat.\n"
            + "".join(f"{KEYS[k]}={vals.get(KEYS[k], '')}\n" for k in ("id", "secret")))
    fd = os.open(CREDS, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        fh.write(body)
    os.chmod(CREDS, 0o600)


def clipboard() -> str:
    try:
        r = subprocess.run(["powershell.exe", "-NoProfile", "-Command", "Get-Clipboard -Raw"], capture_output=True,
                           text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise WclError(f"could not read the Windows clipboard: {type(e).__name__}")
    return (r.stdout or "").strip()


def split_block(text: str) -> dict:
    """Both credentials from a copied block like 'Client ID <id> ... Client Secret <secret>': each long token is
    taken as whatever label ("id" or "secret") came last before it."""
    out, label = {}, None
    for tok in re.split(r"[\s:=]+", text):
        low = tok.lower().strip(".,()")
        if low in ("id", "identifier"):
            label = "id"
        elif low in ("secret",):
            label = "secret"
        elif len(tok) >= 16 and re.fullmatch(r"[A-Za-z0-9-]+", tok) and label and label not in out:
            out[label] = tok
            label = None
    return out


def cmd_save(which: str) -> None:
    if which == "both":
        found = split_block(clipboard())
        if set(found) != {"id", "secret"} or found["id"] == found["secret"]:
            raise WclError(f"couldn't find both a client id and a client secret on the clipboard (found: "
                           f"{', '.join(sorted(found)) or 'neither'}): copy them one at a time with `save id`/`save secret`")
        vals = read_creds()
        vals[KEYS["id"]], vals[KEYS["secret"]] = found["id"], found["secret"]
        write_creds(vals)
        TOKEN_CACHE.unlink(missing_ok=True)
        print(f"saved client id: {mask(found['id'])} and client secret: {mask(found['secret'])} -> {CREDS} "
              "(only you can read it). Next: wcl.py check")
        return
    if which not in KEYS:
        raise WclError("say `save id`, `save secret` or `save both`")
    v = clipboard()
    if not v or any(c.isspace() for c in v) or len(v) < 16 or len(v) > 200:
        raise WclError(f"the clipboard doesn't look like a client {which} ({len(v)} chars): "
                       "copy just the value and run this again")
    vals = read_creds()
    other = vals.get(KEYS["secret" if which == "id" else "id"], "")
    if other and other == v:
        raise WclError(f"that is the same value as the saved {'secret' if which == 'id' else 'id'}: copy the {which}")
    vals[KEYS[which]] = v
    write_creds(vals)
    TOKEN_CACHE.unlink(missing_ok=True)
    print(f"saved client {which}: {mask(v)} -> {CREDS} (only you can read it)")
    if all(vals.get(KEYS[k]) for k in KEYS):
        print("both saved. Next: wcl.py check")
    else:
        print(f"next: copy the client {'secret' if which == 'id' else 'id'} and run `wcl.py save "
              f"{'secret' if which == 'id' else 'id'}`")


def token() -> str:
    if TOKEN_CACHE.exists():
        t = json.loads(TOKEN_CACHE.read_text())
        if t.get("expires", 0) > time.time() + 300:
            return t["access_token"]
    c = read_creds()
    cid, sec = c.get(KEYS["id"]), c.get(KEYS["secret"])
    if not (cid and sec):
        raise WclError(f"no Warcraft Logs credentials yet: copy the client id and run `wcl.py save id`, "
                       f"then the same for the secret")
    req = urllib.request.Request(TOKEN_URL, data=b"grant_type=client_credentials", method="POST", headers={
        "Authorization": "Basic " + base64.b64encode(f"{cid}:{sec}".encode()).decode(),
        "Content-Type": "application/x-www-form-urlencoded", "User-Agent": UA})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            t = json.load(r)
    except urllib.error.HTTPError as e:
        raise WclError(f"token request refused (HTTP {e.code}): the client id or secret is wrong, "
                       "or the client was deleted")
    TOKEN_CACHE.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(TOKEN_CACHE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        json.dump({"access_token": t["access_token"], "expires": time.time() + int(t.get("expires_in", 3600))}, fh)
    return t["access_token"]


def query(q: str, variables: dict | None = None, strict: bool = False) -> dict:
    """The query's data. With strict, any error the API reports (some come with partial data, such as "no database
    points remaining" on rankings) raises instead of returning what was filled in."""
    tok, last = token(), None
    for url in API_URLS:
        req = urllib.request.Request(url, data=json.dumps({"query": q, "variables": variables or {}}).encode(),
                                     method="POST", headers={"Authorization": f"Bearer {tok}", "User-Agent": UA,
                                                             "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                out = json.load(r)
        except urllib.error.HTTPError as e:
            if e.code == 429:
                # an IP-wide cooldown: more requests (to either address) can extend it, so stop here
                wait = int(e.headers.get("retry-after") or 0)
                raise WclError(f"Warcraft Logs is rate-limiting this connection: try again in about "
                               f"{max(1, round(wait / 60))} minutes. Asking sooner can make it longer.")
            last = f"HTTP {e.code} from {url}"
            continue
        if out.get("errors"):
            last = "; ".join(x.get("message", "?") for x in out["errors"])
            if strict:
                raise WclError(f"Warcraft Logs refused part of the query: {last}")
            if out.get("data"):
                return out["data"]
            continue
        return out["data"]
    raise WclError(f"the Warcraft Logs API refused the query: {last}")


def report_code(s: str) -> str:
    m = re.search(r"reports/([A-Za-z0-9]{8,})", s)
    code = m.group(1) if m else s.strip()
    if not re.fullmatch(r"[A-Za-z0-9]{8,}", code):
        raise WclError(f"not a report code or link: {s!r}")
    return code


ZONE_BARROW_DEEPS = 3003     # forever.warcraftlogs.com zone ids: 3003 Barrow Deeps, 3002 Hyjal Summit
FIND_PAGES = 2               # zone-wide search without a user id: at most this many pages of 100 (API points)


def _key(name: str) -> str:
    return re.sub(r"[^a-z]", "", "".join(re.split(r"[\s-]+", name)[:2]).lower())


def find_report(start_ms: int, end_ms: int, raiders: list[str], boss_names: list[str], user_id: int | None = None,
                zone: int = ZONE_BARROW_DEEPS) -> dict | None:
    """The uploaded report for a raid night: the one in the window with the most of our raiders (at least 3) and,
    as a tie-break, the most of our bosses. With a user id that user's uploads are listed first (cheap); without one,
    or when none of them is the night (someone else uploaded it), the zone's reports in the window are searched, at
    most FIND_PAGES pages."""
    want = {_key(n) for n in raiders}
    bosses = {b.lower() for b in boss_names}
    q = """query($s: Float, $e: Float, $p: Int, $u: Int, $z: Int) { reportData {
      reports(userID: $u, zoneID: $z, startTime: $s, endTime: $e, limit: %d, page: $p) {
        has_more_pages data { code title startTime endTime owner { name }
          masterData { actors(type: "Player") { name } } fights(killType: Encounters) { name } } } } }"""
    best, pages, hits = None, (10 if user_id else FIND_PAGES), []
    for page in range(1, pages + 1):
        v = {"s": start_ms, "e": end_ms, "p": page}
        if user_id:
            v["u"] = int(user_id)     # any zone: a new raid has its own zone id
        elif zone:
            v["z"] = zone
        R = query(q % (25 if user_id else 100), v, strict=True)["reportData"]["reports"]
        for r in R["data"]:
            have = {_key(a["name"]) for a in ((r.get("masterData") or {}).get("actors") or [])}
            n = len(want & have)
            nb = len({f["name"].lower() for f in (r.get("fights") or [])} & bosses)
            if n >= 3:
                hit = {"code": r["code"], "title": r["title"], "owner": (r.get("owner") or {}).get("name"),
                       "start": r["startTime"], "raiders": n, "bosses": nb,
                       "url": f"https://forever.warcraftlogs.com/reports/{r['code']}"}
                hits.append(hit)
                if best is None or (n, nb) > (best["raiders"], best["bosses"]):
                    best = hit
        if not R.get("has_more_pages"):
            break
    if best is None and user_id:
        # someone else in the raid may have uploaded it: search the zone for our raiders instead
        return find_report(start_ms, end_ms, raiders, boss_names, None, zone)
    if best:
        # a live log stopped and started again splits the night: take every report of the same uploader, in order
        same = sorted((h for h in hits if h["owner"] == best["owner"]), key=lambda h: h["start"])
        best["codes"] = [h["code"] for h in same]
    return best


REPORT_Q = """query($code: String!) {
  reportData { report(code: $code) {
    title startTime zone { name }
    fights(killType: Kills) { id encounterID name kill startTime endTime }
    dps: rankings(playerMetric: dps)
    hps: rankings(playerMetric: hps)
  } }
}"""


RANK_CACHE = Path.home() / ".cache" / "forever-sim" / "wcl"
RANK_TTL = 6 * 3600     # percentiles shift a little as more people log a boss; six hours is fresh enough


def world_rankings(code) -> dict:
    """One report code or link, or several (a list, or comma-separated): their kills merged in time order."""
    codes = code if isinstance(code, (list, tuple)) else str(code).split(",")
    codes = [c for c in codes if str(c).strip()]
    if len(codes) > 1:
        parts = [world_rankings(c) for c in codes]
        kills = sorted((k for p in parts for k in p["kills"]), key=lambda k: k["start_ms"])
        return {"title": " + ".join(p["title"] or "?" for p in parts), "zone": parts[0]["zone"], "kills": kills}
    code = report_code(codes[0])
    f = RANK_CACHE / f"{code}.json"
    if f.exists() and time.time() - f.stat().st_mtime < RANK_TTL:
        return json.loads(f.read_text())
    out = _world_rankings(code)
    RANK_CACHE.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps(out))
    return out


def _world_rankings(code: str) -> dict:
    """Per kill, in order: {"name", "start_ms", "len", "ranks": {"First Last": {"pct", "metric", "amount", ...}}}.

    Healers take their hps percentile; everyone else dps. Character names on the site are the in-game name
    ("Jane Doe"); they are matched to the log's "Jane-Doe-PvP-US" by norm() in the report.
    """
    rep = query(REPORT_Q, {"code": report_code(code)})["reportData"]["report"]
    if rep is None:
        raise WclError("no such report, or it is private")
    fights = {f["id"]: f for f in rep["fights"]}
    by_fight: dict[int, dict] = {}
    for metric in ("dps", "hps"):
        for entry in (rep.get(metric) or {}).get("data", []):
            fid = entry.get("fightID")
            for role, block in (entry.get("roles") or {}).items():
                if metric == "hps" and role != "healers":
                    continue
                if metric == "dps" and role == "healers":
                    continue
                for ch in block.get("characters", []):
                    if ch.get("rankPercent") is None:
                        continue
                    by_fight.setdefault(fid, {})[ch["name"]] = {
                        "pct": round(ch["rankPercent"], 1), "metric": metric, "amount": round(ch.get("amount", 0)),
                        "spec": ch.get("spec"), "role": role, "bracket_pct": ch.get("bracketPercent")}
    out = []
    for fid, f in sorted(fights.items(), key=lambda kv: kv[1]["startTime"]):
        out.append({"name": f["name"], "encounter": f["encounterID"], "start_ms": rep["startTime"] + f["startTime"],
                    "len": round((f["endTime"] - f["startTime"]) / 1000), "ranks": by_fight.get(fid, {})})
    return {"title": rep.get("title"), "zone": (rep.get("zone") or {}).get("name"), "kills": out}


def main(argv: list[str]) -> int:
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__)
        return 0
    try:
        if argv[0] == "save" and len(argv) == 2:
            cmd_save(argv[1])
        elif argv[0] == "check":
            d = query("{ rateLimitData { limitPerHour pointsSpentThisHour } }")
            r = d["rateLimitData"]
            print(f"credentials work: {r['pointsSpentThisHour']:.0f} of {r['limitPerHour']} API points used this hour")
        elif argv[0] == "find" and len(argv) >= 2:
            import datetime as dt
            day = dt.datetime.strptime(argv[1], "%Y-%m-%d")
            uid = int(argv[2]) if len(argv) > 2 else None
            names = [x.strip() for x in (argv[3].split(",") if len(argv) > 3 else []) if x.strip()]
            r = find_report(int((day - dt.timedelta(hours=12)).timestamp() * 1000),
                            int((day + dt.timedelta(hours=36)).timestamp() * 1000), names or ["Jane Doe"] * 3, [], uid)
            print(r or "no report found")
        elif argv[0] == "report" and len(argv) == 2:
            w = world_rankings(argv[1])
            print(f"{w['title']} ({w['zone']}): {len(w['kills'])} kills")
            for k in w["kills"]:
                print(f"  {k['name']} ({k['len']}s)")
                for nm, r in sorted(k["ranks"].items(), key=lambda kv: -kv[1]["pct"]):
                    print(f"    {r['pct']:5.1f}  {colour(r['pct'])[1]:6}  {nm} ({r['metric']} {r['amount']})")
        else:
            print(__doc__)
            return 2
    except WclError as e:
        print(f"wcl: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
