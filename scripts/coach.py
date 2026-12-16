#!/usr/bin/env python3
"""Live rogue coach: tails the WoW combat log and shows, in big text, what to do right now.

    python3 scripts/coach.py                       # follow the newest WoWCombatLog*.txt in the configured log dir
    python3 scripts/coach.py --replay LOG --speed 8 [--start 13:03] [--until 13:12] [--flush 5] [--plain]

It only reads the log file the game writes; it never touches the game. Built for the Subtlety "Death Mark" build:

    Death Mark   10s cooldown, 6s debuff on the target, a finisher (the APL casts it at 4+ combo points)
    Rupture      12s + 2s per combo point, Garrote 27s, Slice and Dice 8.7s + 4.35s per combo point

The log is flushed in bursts, so nothing here trusts the wall clock to be the game clock: every aura gets an expiry from
its own event timestamp, "now" is the wall clock minus the smallest delay seen when a batch arrived (which also absorbs
a WSL clock that is off from Windows), and an alert that depends on an event that may not have arrived yet gets a "?".
"""

from __future__ import annotations

import argparse
import collections
import datetime as dt
import json
import math
import os
import re
import shutil
import signal
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import combatlog as cl  # noqa: E402
import forever_sim as fs  # noqa: E402

# Spell facts, from the 12-12 raid log (durations) and the Death Mark APL (thresholds).
DM_COOLDOWN = 10.0
DM_DURATION = 6.0
GARROTE_DURATION = 27.0
RUPTURE_DURATION = {1: 14, 2: 16, 3: 18, 4: 20, 5: 22}
SND_DURATION = {1: 13.1, 2: 17.4, 3: 21.8, 4: 26.1, 5: 30.4}
SIM_UPTIME = {"Slice and Dice": 0.90, "Rupture": 0.85, "Garrote": 0.85, "Death Mark": 0.50}  # what the sim holds
WARN_SECS = 4.0           # "ends in" alerts start this far ahead: a human needs a GCD plus combo points to refresh
DEFAULT_CEILING = 960.0   # raid-length Subtlety Death Mark ceiling is 935-1010 DPS; used until the sim cache exists
IDLE_END = 8.0            # seconds without their damage that end a non-boss fight (matches combatlog.FIGHT_GAP)
MIN_RECAP = 20.0          # shorter fights (trash pulls) get no recap
CAP_MARGIN = 10           # energy this close to the cap is "capping"
LOW_HP = 0.35
GENERATORS = ("Hemorrhage", "Shank", "Ghostly Strike", "Garrote", "Rupture", "Eviscerate", "Death Mark", "Cheap Shot",
              "Kidney Shot", "Backstab", "Mutilate", "Sinister Strike", "Ambush", "Kick", "Gouge")  # casts that name a target
TRACKED = ("Slice and Dice", "Rupture", "Garrote", "Death Mark")
CEILING_CACHE = fs.CACHE_DIR / "coach_ceiling.json"
RED, ORANGE, YELLOW, GREEN, CYAN, GREY = 196, 208, 226, 46, 51, 244


def fmt_clock(secs: float) -> str:
    secs = int(max(0, secs))
    return f"{secs // 60}:{secs % 60:02d}"


# ---------------------------------------------------------------- the state machine

class Aura:
    """One aura on one unit: closed intervals for uptime, plus the expiry of the current one."""
    __slots__ = ("iv", "exp")

    def __init__(self):
        self.iv: list[list[float | None]] = []
        self.exp = 0.0

    def active(self, now: float) -> bool:
        return bool(self.iv) and self.iv[-1][1] is None and self.exp > now

    def apply(self, ts: float, exp: float, refresh: bool):
        if self.iv and self.iv[-1][1] is None:
            if refresh:
                self.exp = exp
                return
            self.iv[-1][1] = min(ts, self.exp)  # a removal went unseen
        self.iv.append([ts, None])
        self.exp = exp

    def remove(self, ts: float):
        if self.iv and self.iv[-1][1] is None:
            self.iv[-1][1] = ts

    def overlap(self, a: float, b: float) -> float:
        tot = 0.0
        for s, e in self.iv:
            e = min(self.exp, b) if e is None else e
            tot += max(0.0, min(e, b) - max(s, a))
        return tot


class Fight:
    def __init__(self, start: float, boss: str | None):
        self.start, self.end, self.boss, self.kill = start, None, boss, None
        self.damage = 0
        self.by_target = collections.Counter()
        self.deaths = 0
        self.dm_casts = 0
        self.names: dict[str, str] = {}
        self.recent: collections.deque = collections.deque()  # (ts, amount) for a short-window DPS


class Alert:
    def __init__(self, prio: int, color: int, text: str, small: str = ""):
        self.prio, self.color, self.text, self.small = prio, color, text, small


class Coach:
    def __init__(self, character: str | None):
        self.char = cl.norm(character) if character else None
        self.me: str | None = None
        self.my_name = character or ""
        self.auras: dict[tuple[str, str], Aura] = {}
        self.last_cp: dict[str, tuple[float, int]] = {}
        self.focus: str | None = None
        self.target_names: dict[str, str] = {}
        self.first_hit: dict[str, float] = {}
        self.dm_ready_at = 0.0
        self.energy: tuple[float, int, int] | None = None   # (ts, estimated energy after the cast, max)
        self.hp: tuple[float, float] | None = None          # (ts, fraction)
        self.last_cast = 0.0
        self.last_activity = 0.0
        self.newest_ts = 0.0
        self.alive = True
        self.fight: Fight | None = None
        self.encounter: tuple[str, float] | None = None
        self.recaps: list[list[str]] = []
        self.ceiling = DEFAULT_CEILING
        self.ceiling_note = "est"
        self.lag_samples: collections.deque = collections.deque()   # (wall, lag) at each batch arrival
        self.batch_times: collections.deque = collections.deque()
        self.events_seen = 0

    # -- clock -------------------------------------------------------------
    def note_batch(self, wall: float):
        """A batch of lines arrived: the newest event's age is the best sample of the delivery delay."""
        if self.newest_ts:
            self.lag_samples.append((wall, wall - self.newest_ts))
            self.batch_times.append(wall)
        while self.lag_samples and wall - self.lag_samples[0][0] > 90:
            self.lag_samples.popleft()
        while self.batch_times and wall - self.batch_times[0] > 60:
            self.batch_times.popleft()

    def baseline(self) -> float:
        return min((l for _, l in self.lag_samples), default=0.0)

    def game_now(self, wall: float) -> float:
        return wall - self.baseline()

    def raw_lag(self, wall: float) -> float:
        return max(0.0, wall - self.newest_ts) if self.newest_ts else 0.0

    def stale(self, wall: float) -> float:
        """How far behind the log is right now beyond its usual delay (an unseen refresh may be in that gap)."""
        return max(0.0, self.raw_lag(wall) - max(0.0, self.baseline()))

    def idle_limit(self) -> float:
        """Silence that ends a fight: bigger when the game flushes rarely, so a quiet batch gap is not a fight end."""
        gaps = [b - a for a, b in zip(self.batch_times, list(self.batch_times)[1:])]
        return IDLE_END + min(20.0, max(gaps, default=0.0))

    # -- helpers -----------------------------------------------------------
    def aura(self, name: str, guid: str) -> Aura:
        return self.auras.setdefault((name, guid), Aura())

    def is_me(self, guid: str, name: str) -> bool:
        if self.me:
            return guid == self.me
        if self.char and guid.startswith("Player-") and cl.norm(name) == self.char:
            self.me = guid
            self.my_name = name
            return True
        return False

    def duration(self, spell: str, ts: float) -> float:
        cp = self.last_cp.get(spell)
        cp = cp[1] if cp and abs(cp[0] - ts) < 0.7 else None
        if spell == "Slice and Dice":
            return SND_DURATION.get(cp or 0, SND_DURATION[1] + 0.0)
        if spell == "Rupture":
            return RUPTURE_DURATION.get(cp or 0, 20.0)
        return GARROTE_DURATION if spell == "Garrote" else DM_DURATION

    # -- events ------------------------------------------------------------
    def feed(self, ts: float, f: list[str]):
        ev = f[0]
        self.newest_ts = max(self.newest_ts, ts)
        self.events_seen += 1
        if ev == "ENCOUNTER_START" and len(f) > 2:
            self.encounter = (f[2], ts)
            self._end_fight(ts, None)  # the trash fight before the pull is over
            self._start_fight(ts, f[2])
            return
        if ev == "ENCOUNTER_END" and len(f) > 5:
            if self.fight:
                self._end_fight(ts, f[5] == "1")
            self.encounter = None
            return
        if len(f) < 10:
            return
        src, sname, dst, dname = f[1], f[2], f[5], f[6]
        if ev == "UNIT_DIED":
            if self.me and dst == self.me:
                self.alive = False
                if self.fight:
                    self.fight.deaths += 1
            else:
                self._target_died(dst)
            return
        if not self.is_me(src, sname) and not (ev.startswith("SPELL_AURA") and self.is_me(dst, dname)):
            return
        if ev.startswith("SPELL_AURA") and len(f) > 10:
            self._aura(ev, ts, f)
        elif ev == "SPELL_CAST_SUCCESS" and src == self.me:
            self._cast(ts, f)
        elif ev in cl.DAMAGE and src == self.me:
            self._damage(ts, f, ev)

    def _aura(self, ev: str, ts: float, f: list[str]):
        spell, src, dst = f[10], f[1], f[5]
        if spell not in TRACKED:
            return
        mine = src == self.me
        if spell == "Slice and Dice":
            if dst != self.me:
                return
            key = "self"
        else:
            if not mine:
                return  # another rogue's Rupture on the same boss
            key = dst
            self.target_names.setdefault(dst, f[6])
        a = self.aura(spell, key)
        if ev == "SPELL_AURA_REMOVED":
            a.remove(ts)
        elif ev in ("SPELL_AURA_APPLIED", "SPELL_AURA_REFRESH"):
            a.apply(ts, ts + self.duration(spell, ts), ev.endswith("REFRESH"))

    def _cast(self, ts: float, f: list[str]):
        spell, dst = f[10], f[5]
        self.alive = True
        self.last_cast = self.last_activity = ts
        try:  # power block: type[|type], current, max, cost (per type) then x, y, map, facing, level
            types = f[-9].split("|")
            if "3" in types:
                i = types.index("3")
                cur, mx, cost = (int(f[k].split("|")[i]) for k in (-8, -7, -6))
                # the logged value is taken before the cost comes off; regen is ~10 per second
                self.energy = (ts, max(0, cur - cost), mx)
            if "4" in types:
                self.last_cp[spell] = (ts, int(f[-8].split("|")[types.index("4")]))
            self.hp = (ts, int(f[-17]) / max(1, int(f[-16])))
        except (ValueError, IndexError):
            pass
        # a cast can land after its aura event in the same millisecond: fix the expiry now that the combo points are known
        if spell in ("Slice and Dice", "Rupture"):
            a = self.auras.get((spell, "self" if spell == "Slice and Dice" else dst))
            if a and a.iv and a.iv[-1][1] is None and abs(a.iv[-1][0] - ts) < 0.7:
                a.exp = a.iv[-1][0] + self.duration(spell, ts)
        if spell == "Death Mark":
            self.dm_ready_at = ts + DM_COOLDOWN
            if self.fight:
                self.fight.dm_casts += 1
        if spell in GENERATORS and dst.startswith(("Creature-", "Player-")) and dst != self.me:
            self._hit(dst, f[6], ts)

    def _hit(self, guid: str, name: str, ts: float):
        self.target_names[guid] = name
        self.first_hit.setdefault(guid, ts)

    def _damage(self, ts: float, f: list[str], ev: str):
        amt = cl.damage_amount(ev, f)
        dst = f[5]
        if amt is None or dst == self.me:
            return
        self.last_activity = ts
        self._hit(dst, f[6], ts)
        if self.fight is None or (not self.encounter and ts - self.fight_last > self.idle_limit()):
            if self.fight:
                self._end_fight(self.fight_last, None)
            self._start_fight(ts, None)
        self.fight_last = ts
        fl = self.fight
        fl.damage += amt
        fl.by_target[dst] += amt
        fl.names[dst] = f[6]
        fl.recent.append((ts, amt))
        while fl.recent and ts - fl.recent[0][0] > 10:
            fl.recent.popleft()
        self.focus = max(fl.by_target, key=fl.by_target.get) if len(fl.by_target) > 1 and self.encounter else dst

    def _target_died(self, guid: str):
        for (name, g), a in self.auras.items():
            if g == guid:
                a.remove(self.newest_ts)
        self.first_hit.pop(guid, None)

    # -- fights ------------------------------------------------------------
    fight_last = 0.0

    def _start_fight(self, ts: float, boss: str | None):
        self.fight = Fight(ts, boss)
        self.fight_last = ts
        self.focus = None

    def _end_fight(self, ts: float, kill: bool | None):
        fl = self.fight
        if not fl:
            return
        fl.end, fl.kill = ts, kill
        self.fight = None
        if fl.end - fl.start >= MIN_RECAP and fl.damage:
            self.recaps.append(self.recap(fl))
            del self.recaps[:-5]

    def tick(self, wall: float):
        """Called a few times a second: close a non-boss fight whose damage stopped."""
        now = self.game_now(wall)
        if self.fight and not self.encounter and now - self.fight_last > self.idle_limit():
            self._end_fight(self.fight_last, None)

    def uptimes(self, fl: Fight, end: float) -> dict[str, float]:
        length = max(1e-6, end - fl.start)
        main = max(fl.by_target, key=fl.by_target.get) if fl.by_target else None
        out = {}
        for spell in TRACKED:
            key = "self" if spell == "Slice and Dice" else main
            a = self.auras.get((spell, key))
            out[spell] = a.overlap(fl.start, end) / length if a else 0.0
        return out

    def recap(self, fl: Fight) -> list[str]:
        length = fl.end - fl.start
        dps = fl.damage / length
        up = self.uptimes(fl, fl.end)
        res = {True: "KILL", False: "WIPE", None: "FIGHT"}[fl.kill]
        l1 = f"{res} {fl.boss or 'pull'} {fmt_clock(length)}   {dps:.0f} DPS = {dps / self.ceiling:.0%} of sim {self.ceiling:.0f}" \
             + (f"   died {fl.deaths}x" if fl.deaths else "")
        l2 = "uptime  " + "  ".join(f"{n.replace('Slice and Dice', 'SnD')} {up[n]:.0%}" for n in TRACKED)
        gap = {n: SIM_UPTIME[n] - up[n] for n in TRACKED}
        worst = max(gap, key=gap.get)
        if gap[worst] < 0.05:
            l3 = "fix: nothing big, keep it up"
        elif worst == "Death Mark":
            possible = int(length // DM_COOLDOWN) + 1
            l3 = f"fix: Death Mark {up[worst]:.0%} (sim ~50%): {fl.dm_casts} casts of {possible} possible, cast it the moment it is up"
        else:
            l3 = f"fix: {worst} {up[worst]:.0%} (sim ~{SIM_UPTIME[worst]:.0%}): refresh it {WARN_SECS:.0f}s before it ends"
        return [l1, l2, l3]

    # -- advice ------------------------------------------------------------
    def stats(self, wall: float) -> dict:
        now = self.game_now(wall)
        fl = self.fight
        d: dict = {}
        if fl:
            end = min(now, self.fight_last + 2.0) if not self.encounter else min(now, max(self.fight_last, now))
            length = max(5.0, end - fl.start)
            d["dps"] = fl.damage / length
            if fl.recent:
                span = max(3.0, min(10.0, end - fl.recent[0][0]))
                d["dps10"] = sum(a for _, a in fl.recent) / span
            d["len"] = end - fl.start
            d["up"] = self.uptimes(fl, max(fl.start + 1, min(now, end)))
        return d

    def advice(self, wall: float) -> list[Alert]:
        now = self.game_now(wall)
        stale = self.stale(wall)
        q = "?" if stale > 3.0 else ""
        out: list[Alert] = []
        if not self.me:
            return [Alert(10, GREY, "WAITING FOR YOU", f"no {self.my_name or 'character'} lines in the log yet")]
        if not self.alive:
            return [Alert(99, GREY, "YOU ARE DEAD", "release / wait for a res")]
        if self.raw_lag(wall) > 20.0:  # nothing has arrived for 20s: not in a fight (or the game stopped writing)
            return []
        fl = self.fight
        in_combat = fl is not None and now - self.last_activity < self.idle_limit()
        if not in_combat:
            return []
        age = now - fl.start
        boss = self.encounter is not None

        if self.hp and now - self.hp[0] < 4 and self.hp[1] < LOW_HP:
            out.append(Alert(95, RED, f"LOW HP {self.hp[1]:.0%}", "potion / vanish / evasion"))

        snd = self.auras.get(("Slice and Dice", "self"))
        rem = snd.exp - now if snd and snd.active(now) else None
        if age > 2.0:
            if rem is None:
                out.append(Alert(90, RED, "SLICE AND DICE DOWN" + q, "1 combo point is enough"))
            elif rem <= WARN_SECS:
                out.append(Alert(70 + int(WARN_SECS - rem), ORANGE if rem > 2 else RED, f"SLICE AND DICE ENDS {rem:.0f}S",
                                 "refresh with the next finisher"))

        tgt = self.focus
        engaged = tgt is not None and now - self.first_hit.get(tgt, now) >= (1.5 if boss else 6.0)
        if tgt and engaged and (boss or age > 12):
            for spell, dur_prio, want_prior in (("Rupture", 80, True), ("Garrote", 50, False)):
                a = self.auras.get((spell, tgt))
                if a and a.active(now):
                    rem = a.exp - now
                    if rem <= WARN_SECS:
                        out.append(Alert(dur_prio - 15 + int(WARN_SECS - rem), ORANGE if rem > 2 else RED,
                                         f"{spell.upper()} ENDS {rem:.0f}S", "reapply at 4+ combo points" if want_prior else "reapply"))
                elif spell == "Rupture" or (a and a.iv):  # Garrote only when it was up and fell off (it needs stealth to open)
                    out.append(Alert(dur_prio, RED if spell == "Rupture" else YELLOW, f"{spell.upper()} DOWN" + q,
                                     "4+ combo points" if want_prior else ""))

            dm_wait = now - self.dm_ready_at
            if dm_wait >= 0:
                late = dm_wait > 3.0
                out.append(Alert(85 if late else 65, RED if late else YELLOW, "DEATH MARK READY" + q,
                                 f"off cooldown {dm_wait:.0f}s, needs 4+ combo points"))
            elif -dm_wait <= 3.0:
                out.append(Alert(30, CYAN, f"DEATH MARK IN {-dm_wait:.0f}S", "build combo points now"))

        if self.energy and now - self.last_cast < 3.0:
            ts, e, mx = self.energy
            est = min(mx, e + 10 * (now - ts))
            if est >= mx - CAP_MARGIN:
                out.append(Alert(75, ORANGE, "CAPPING ENERGY", f"{est:.0f} of {mx}, spend it"))

        out.sort(key=lambda a: -a.prio)
        return out


# ---------------------------------------------------------------- big text

FONT_SRC = {
    "A": " ### |#   #|#   #|#####|#   #|#   #|#   #", "B": "#### |#   #|#   #|#### |#   #|#   #|#### ",
    "C": " ####|#    |#    |#    |#    |#    | ####", "D": "#### |#   #|#   #|#   #|#   #|#   #|#### ",
    "E": "#####|#    |#    |#### |#    |#    |#####", "F": "#####|#    |#    |#### |#    |#    |#    ",
    "G": " ####|#    |#    |# ###|#   #|#   #| ####", "H": "#   #|#   #|#   #|#####|#   #|#   #|#   #",
    "I": "#####|  #  |  #  |  #  |  #  |  #  |#####", "J": "  ###|   # |   # |   # |   # |#  # | ##  ",
    "K": "#   #|#  # |# #  |##   |# #  |#  # |#   #", "L": "#    |#    |#    |#    |#    |#    |#####",
    "M": "#   #|## ##|# # #|# # #|#   #|#   #|#   #", "N": "#   #|##  #|# # #|#  ##|#   #|#   #|#   #",
    "O": " ### |#   #|#   #|#   #|#   #|#   #| ### ", "P": "#### |#   #|#   #|#### |#    |#    |#    ",
    "Q": " ### |#   #|#   #|#   #|# # #|#  # | ## #", "R": "#### |#   #|#   #|#### |# #  |#  # |#   #",
    "S": " ####|#    |#    | ### |    #|    #|#### ", "T": "#####|  #  |  #  |  #  |  #  |  #  |  #  ",
    "U": "#   #|#   #|#   #|#   #|#   #|#   #| ### ", "V": "#   #|#   #|#   #|#   #|#   #| # # |  #  ",
    "W": "#   #|#   #|#   #|# # #|# # #|## ##|#   #", "X": "#   #|#   #| # # |  #  | # # |#   #|#   #",
    "Y": "#   #|#   #| # # |  #  |  #  |  #  |  #  ", "Z": "#####|    #|   # |  #  | #   |#    |#####",
    "0": " ### |#   #|#  ##|# # #|##  #|#   #| ### ", "1": "  #  | ##  |  #  |  #  |  #  |  #  | ### ",
    "2": " ### |#   #|    #|   # |  #  | #   |#####", "3": "#### |    #|    #| ### |    #|    #|#### ",
    "4": "   # |  ## | # # |#  # |#####|   # |   # ", "5": "#####|#    |#### |    #|    #|#   #| ### ",
    "6": " ### |#    |#    |#### |#   #|#   #| ### ", "7": "#####|    #|   # |  #  | #   | #   | #   ",
    "8": " ### |#   #|#   #| ### |#   #|#   #| ### ", "9": " ### |#   #|#   #| ####|    #|    #| ### ",
    "?": " ### |#   #|    #|   # |  #  |     |  #  ", "!": "#|#|#|#|#| |#", ".": " | | | | | |#", "%": "##  #|##  #|   # |  #  | #   |#  ##|#  ##",
    ":": " |#| | |#| | ", "-": "     |     |     |#####|     |     |     ", "/": "    #|   # |   # |  #  | #   | #   |#    ",
    " ": "   |   |   |   |   |   |   ",
}
FONT = {c: s.split("|") for c, s in FONT_SRC.items()}


def big_width(text: str, xs: int) -> int:
    return sum((len(FONT.get(c, FONT["?"])[0]) + 1) * xs for c in text) - xs if text else 0


def render_big(text: str, xs: int, ys: int, color: int) -> list[str]:
    rows = []
    for r in range(7):
        parts = []
        for c in text:
            g = FONT.get(c, FONT["?"])
            parts.append("".join(("█" if px == "#" else " ") * xs for px in g[r]) + " " * xs)
        row = "".join(parts).rstrip()
        rows.extend([f"\x1b[38;5;{color}m{row}\x1b[0m"] * ys)
    return rows


def wrap(text: str, width: int, xs: int) -> list[str]:
    lines, cur = [], ""
    for w in text.split():
        t = f"{cur} {w}".strip()
        if big_width(t, xs) <= width or not cur:
            cur = t
        else:
            lines.append(cur)
            cur = w
    return lines + [cur] if cur else lines


def best_fit(text: str, cols: int, rows: int) -> tuple[list[str], int, int]:
    """The biggest scale (and fewest wrapped lines) that fits the given space."""
    for ys, xs in ((2, 3), (2, 2), (1, 2), (1, 1)):
        lines = wrap(text, cols, xs)
        if all(big_width(l, xs) <= cols for l in lines) and len(lines) * (7 * ys + 1) <= rows:
            return lines, xs, ys
    return wrap(text, cols, 1), 1, 1


def draw(coach: Coach, wall: float, speed_note: str = "") -> str:
    cols, rows = shutil.get_terminal_size((100, 30))
    alerts = coach.advice(wall)
    st = coach.stats(wall)
    out: list[str] = []
    fl = coach.fight
    head = f"{coach.my_name or 'rogue'}"
    if coach.encounter:
        head += f"  |  {coach.encounter[0]}"
    elif fl:
        head += "  |  in combat"
    if st:
        head += f"  {fmt_clock(st['len'])}"
    lag = coach.raw_lag(wall) if coach.fight else max(0.0, coach.baseline())  # between pulls only the usual delay means anything
    lagtxt = f"log delay ~{lag:.0f}s" + (" (log is behind, advice may be late)" if coach.stale(wall) > 4 else "")
    out.append(f"\x1b[1m{head}\x1b[0m   \x1b[2m{lagtxt}{speed_note}\x1b[0m")
    out.append("")

    body_rows = max(8, rows - 9)
    if not alerts:
        if not coach.fight and coach.recaps:
            out.append("\x1b[1mBETWEEN PULLS\x1b[0m")
            for l in coach.recaps[-1]:
                out.append("  " + l)
        else:
            lines, xs, ys = best_fit("ALL GOOD" if coach.fight else "READY", cols - 1, body_rows)
            for ln in lines:
                out.extend(render_big(ln, xs, ys, GREEN if coach.fight else GREY) + [""])
    else:
        first = alerts[0]
        n2 = len(alerts) > 1
        lines, xs, ys = best_fit(first.text, cols - 1, body_rows * (3 if n2 else 4) // 4 if n2 else body_rows)
        for ln in lines:
            out.extend(render_big(ln, xs, ys, first.color) + [""])
        if first.small:
            out.append(f"\x1b[38;5;{first.color}m  {first.small}\x1b[0m")
        if n2:
            second = alerts[1]
            lines2, xs2, ys2 = best_fit(second.text, cols - 1, 8)
            out.append("")
            for ln in lines2[:1]:
                out.extend(render_big(ln, min(xs2, 2), 1, second.color))
            if second.small:
                out.append(f"\x1b[38;5;{second.color}m  {second.small}\x1b[0m")
        if len(alerts) > 2:
            out.append("\x1b[2m  also: " + ", ".join(a.text for a in alerts[2:4]) + "\x1b[0m")

    # status block pinned to the bottom
    foot = []
    if st:
        pct = st["dps"] / coach.ceiling
        col = GREEN if pct >= 0.8 else YELLOW if pct >= 0.6 else RED
        d10 = f" (last 10s {st['dps10']:.0f})" if "dps10" in st else ""
        foot.append(f"\x1b[38;5;{col}mDPS {st['dps']:.0f}{d10} = {pct:.0%} of sim {coach.ceiling:.0f}{'*' if coach.ceiling_note else ''}\x1b[0m")
        parts = []
        for n in TRACKED:
            u = st["up"][n]
            c = GREEN if u >= SIM_UPTIME[n] - 0.05 else YELLOW if u >= SIM_UPTIME[n] - 0.25 else RED
            parts.append(f"\x1b[38;5;{c}m{n.replace('Slice and Dice', 'SnD')} {u:.0%}\x1b[0m")
        foot.append("uptime  " + "   ".join(parts))
    elif coach.recaps:
        foot.append("\x1b[2mlast: " + coach.recaps[-1][0] + "\x1b[0m")
    if coach.energy and coach.fight:
        ts, e, mx = coach.energy
        est = min(mx, e + 10 * max(0, coach.game_now(wall) - ts))
        foot.append(f"\x1b[2menergy ~{est:.0f}/{mx}\x1b[0m")
    while len(out) < rows - len(foot) - 1:
        out.append("")
    out = out[:max(0, rows - len(foot) - 1)] + foot
    return "\x1b[H" + "\n".join(l + "\x1b[K" for l in out[:rows]) + "\x1b[J"


def plain_line(coach: Coach, wall: float) -> str:
    game = coach.game_now(wall)
    a = coach.advice(wall)
    st = coach.stats(wall)
    shown = " + ".join(x.text for x in a[:2]) or ("ALL GOOD" if coach.fight else "-")
    s = f"{dt.datetime.fromtimestamp(game).strftime('%H:%M:%S')} lag~{(coach.raw_lag(wall) if coach.fight else max(0.0, coach.baseline())):.0f}s  {shown}"
    if st:
        up = st["up"]
        s += f"  | DPS {st['dps']:.0f} ({st['dps'] / coach.ceiling:.0%})  SnD {up['Slice and Dice']:.0%} Rupt {up['Rupture']:.0%} " \
             f"DM {up['Death Mark']:.0%} Garr {up['Garrote']:.0%}"
    return s


# ---------------------------------------------------------------- reading the log

def newest_log(log_dir: Path) -> Path | None:
    logs = list(log_dir.glob("WoWCombatLog*.txt"))
    return max(logs, key=lambda p: p.stat().st_mtime) if logs else None


class Follower:
    """Tails the newest log; switches when the game starts a new file. Partial lines wait for their newline."""

    def __init__(self, log_dir: Path, prefilter: str):
        self.dir, self.pre = log_dir, prefilter
        self.path: Path | None = None
        self.fh = None
        self.buf = b""
        self.last_check = 0.0
        self.year = dt.date.today().year

    def _open(self, p: Path, prime: bool):
        if self.fh:
            self.fh.close()
        self.path, self.buf = p, b""
        self.fh = open(p, "rb")
        if prime:  # rebuild the current state (auras, Death Mark cooldown, who you are) from the recent past
            size = p.stat().st_size
            self.fh.seek(max(0, size - (6 << 20)))
            if self.fh.tell():
                self.fh.readline()

    def poll(self, first: bool = False) -> list[tuple[float, list[str]]]:
        now = time.time()
        if self.fh is None or now - self.last_check > 2.0:
            self.last_check = now
            p = newest_log(self.dir)
            if p and p != self.path:
                self._open(p, prime=first or self.fh is None)
        if not self.fh:
            return []
        try:
            if self.path.stat().st_size < self.fh.tell():  # truncated or rewritten
                self.fh.seek(0)
        except OSError:
            return []
        data = self.buf + self.fh.read()
        if not data:
            return []
        *lines, self.buf = data.split(b"\n")
        evs = []
        for raw in lines:
            if (self.pre.encode() in raw) or b"ENCOUNTER_" in raw:
                p = cl.parse_line(raw.decode("utf-8", "replace"), self.year)
                if p:
                    evs.append(p)
        return evs


def load_replay(path: Path, prefilter: str, start: float | None, until: float | None):
    year = dt.date.fromtimestamp(path.stat().st_mtime).year
    evs = []
    with open(path, "rb") as fh:
        for raw in fh:
            if self_pre(raw, prefilter):
                p = cl.parse_line(raw.decode("utf-8", "replace"), year)
                if p:
                    evs.append(p)
    return evs


def self_pre(raw: bytes, prefilter: str) -> bool:
    return prefilter.encode() in raw or b"ENCOUNTER_" in raw


def parse_hhmm(s: str, ref: float) -> float:
    h, m, *sec = [int(x) for x in s.split(":")]
    d = dt.datetime.fromtimestamp(ref).replace(hour=h, minute=m, second=sec[0] if sec else 0, microsecond=0)
    return d.timestamp()


# ---------------------------------------------------------------- the sim ceiling (never blocks the display)

def load_ceiling(coach: Coach, character: str | None):
    try:
        c = json.loads(CEILING_CACHE.read_text())
        if c.get("dps"):
            coach.ceiling, coach.ceiling_note = float(c["dps"]), ""
            if time.time() - c.get("at", 0) < 3 * 86400:
                return
    except (OSError, ValueError):
        pass
    if not character or os.environ.get("COACH_NO_SIM"):
        return

    def work():
        try:
            import spec_sim
            dps = spec_sim.ceiling(character, "Rogue", "Subtlety Death Mark", 240.0, 1000)
            if dps and dps > 200:
                CEILING_CACHE.write_text(json.dumps({"dps": dps, "secs": 240, "at": time.time()}))
                coach.ceiling, coach.ceiling_note = float(dps), ""
        except Exception:  # noqa: BLE001 - offline, no Armory, no sim binary: keep the estimate
            pass
    threading.Thread(target=work, daemon=True).start()


# ---------------------------------------------------------------- main loop

def run(args) -> int:
    cfg = fs.load_config()
    character = args.character or cfg.get("character")
    if not character:
        print("no character: set `character` in the config or pass --character", file=sys.stderr)
        return 2
    last_name = re.split(r"[\s-]+", character.strip())[1] if len(re.split(r"[\s-]+", character.strip())) > 1 else character
    coach = Coach(character)
    load_ceiling(coach, character)
    plain = args.plain or not sys.stdout.isatty()
    tty = not plain
    if tty:
        sys.stdout.write("\x1b[?1049h\x1b[?25l\x1b[2J")

        signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))  # the finally below puts the terminal back

    last_plain, last_headline = 0.0, ""
    shown_recaps = 0

    def emit(wall: float, note: str = ""):
        nonlocal last_plain, last_headline, shown_recaps
        if tty:
            sys.stdout.write(draw(coach, wall, note))
            sys.stdout.flush()
            return
        game = coach.game_now(wall)
        line = plain_line(coach, wall)
        head = line.split("|")[0][9:]
        if head != last_headline or game - last_plain >= args.plain_every:
            print(line, flush=True)
            last_headline, last_plain = head, game
        while shown_recaps < len(coach.recaps):
            for l in coach.recaps[shown_recaps]:
                print("    " + l, flush=True)
            shown_recaps += 1

    try:
        if args.replay:
            if tty:
                sys.stdout.write("reading the log...")
                sys.stdout.flush()
            evs = load_replay(Path(args.replay), last_name, None, None)
            if not evs:
                print("nothing for that character in the replay log", file=sys.stderr)
                return 1
            t0 = parse_hhmm(args.start, evs[0][0]) if args.start else evs[0][0]
            t1 = parse_hhmm(args.until, evs[0][0]) if args.until else evs[-1][0] + 30
            # who you are and the Death Mark cooldown need the lines before the start point
            pre = [e for e in evs if e[0] < t0 and e[0] > t0 - 120]
            for ts, f in pre:
                coach.feed(ts, f)
            coach.recaps.clear()
            evs = [e for e in evs if t0 <= e[0] <= t1]
            flush = args.flush
            # delivery time of each event: its own time, or the end of its flush window when the game batches
            sched = sorted(((math.ceil(ts / flush) * flush if flush else ts), ts, f) for ts, f in evs) if flush else \
                [(ts, ts, f) for ts, f in evs]
            vnow, i, step = t0, 0, 0.25
            wall_start, started = time.time(), t0
            while vnow < t1:
                batch = False
                while i < len(sched) and sched[i][0] <= vnow:
                    coach.feed(sched[i][1], sched[i][2])
                    i += 1
                    batch = True
                if batch:
                    coach.note_batch(vnow)
                coach.tick(vnow)
                emit(vnow, f"   replay x{args.speed:g}")
                if i < len(sched) and sched[i][0] - vnow > args.skip_gap:  # dead time between pulls
                    vnow = sched[i][0] - 2.0
                else:
                    vnow += step
                if not plain or args.realtime:
                    time.sleep(step / args.speed)
            coach.tick(vnow + 60)
            emit(vnow + 60)
            return 0

        log_dir = Path(args.log_dir or cfg.get("log_dir") or fs.DEFAULT_LOG_DIR)
        fol = Follower(log_dir, last_name)
        first = True
        if not log_dir.is_dir():
            print(f"log dir not found: {log_dir}", file=sys.stderr)
            return 1
        while True:
            evs = fol.poll(first)
            wall = time.time()
            if evs:
                for ts, f in evs:
                    coach.feed(ts, f)
                if not first:  # the priming read is old history, not a delivery delay
                    coach.note_batch(wall)
            first = False
            coach.tick(wall)
            emit(wall)
            time.sleep(0.25)
    except KeyboardInterrupt:
        return 0
    finally:
        if tty:
            sys.stdout.write("\x1b[?25h\x1b[?1049l")
            sys.stdout.flush()





def main():
    ap = argparse.ArgumentParser(description="Live rogue coach: reads the WoW combat log, shows what to do right now.")
    ap.add_argument("--log-dir", help="folder with WoWCombatLog*.txt (default: log_dir from the config)")
    ap.add_argument("--character", help="override the configured character")
    ap.add_argument("--replay", metavar="LOG", help="play a recorded log as if it were live")
    ap.add_argument("--speed", type=float, default=1.0, help="replay speed multiplier (default 1)")
    ap.add_argument("--start", help="replay from this log time, HH:MM[:SS]")
    ap.add_argument("--until", help="replay until this log time")
    ap.add_argument("--flush", type=float, default=0.0, help="replay: deliver lines in batches every N seconds, like the game's flush")
    ap.add_argument("--skip-gap", type=float, default=15.0, help="replay: jump over silences longer than this many seconds")
    ap.add_argument("--plain", action="store_true", help="print a text line per change instead of the full-screen display")
    ap.add_argument("--plain-every", type=float, default=15.0, help="plain mode: also print a status line every N seconds")
    ap.add_argument("--realtime", action="store_true", help="plain replay: sleep like the live display would")
    args = ap.parse_args()
    sys.exit(run(args))


if __name__ == "__main__":
    main()
