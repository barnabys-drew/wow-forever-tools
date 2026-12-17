"""Spec checklists for the raid report: rotation checks read from the combat log, set against what the WoWSims Forever
rotation (APL) for that spec does, so "good" means "close to what the parse ceiling assumes".

raid_report.read_log feeds a Track (aura events and cast times for the names below); checklist(o, ...) turns one
raider's pulls into rows: {"check", "got", "goal", "ok" (True, False or None for information), "src", and the card
bullets "good"/"fix" when the row has one}. Checklists are display and bullets only: nothing here touches a score.

Where the numbers come from (WoWSims Forever v1.0.44, one boss, 240 s, the raider's own gear, 300 iterations, via
scripts/check_ref_sim.py):
  Prot warrior   Shield Block 88%, Thunder Clap 98%, Rend 81%, Shield Slam 9.75/min, Revenge 10.2/min
                 (Demoralizing Shout and Sunder are pre-applied in the sim, so their goals come from the APL's refresh rules)
  Prot paladin   Holy Shield 90%, Consecration 94%, Seal of Fury 63%, Judgement of Fury 37%, Holy Strike 8.8/min
  Ret paladin    a seal up 99% (Seal of Command 79% twisted with Righteousness), Judgement 7.0/min, Consecration 6.9/min,
                 Holy Strike 5.8/min, Hammer of Wrath 2.0/min
  Elemental      Flame Shock 91%, Searing Totem 98%, Elemental Mastery 2 in 240 s, Lightning Bolt 21.9/min
  Arcane mage    Arcane Power and Presence of Mind 2 in 240 s, Arcane Wrath 4.8/min, Fire Blast 5.5/min, Evocation at <10% mana
  Combat rogue   Slice and Dice 92%, Blade Flurry 2.7 in 240 s (120 s cooldown), Garrote 8% (opener only, so not a check)
  Sub DM rogue   Garrote 97%, Slice and Dice 94%, Preparation (Subtlety only)
Cooldown lengths are the shortest gaps between casts in the 2026-12-12 log (Arcane Power 182 s, Holy Shield 10 s ...).
Resto druid and Holy priest have no sim (the healing models are stubbed or absent): their goals are our own, and the rows
say so.
"""
from __future__ import annotations

import statistics as st
from collections import defaultdict

AURA_EVS = ("SPELL_AURA_APPLIED", "SPELL_AURA_REMOVED", "SPELL_AURA_REFRESH", "SPELL_AURA_APPLIED_DOSE",
            "SPELL_AURA_REMOVED_DOSE")

# auras worth keeping: buffs on raiders, and debuffs raiders put on enemies
WATCH_AURAS = {
    "Shield Block", "Holy Shield", "Consecration", "Seal of Fury", "Seal of Command", "Seal of Righteousness",
    "Seal of Wisdom", "Seal of Light", "Righteous Fury", "Clearcasting", "Missile Barrage", "Rejuvenation", "Regrowth",
    "Wild Growth", "Renew", "Sunder Armor", "Demoralizing Shout", "Thunder Clap", "Rend", "Flame Shock",
    "Judgement of Fury", "Judgement of Wisdom", "Judgement of Light", "Prayer of Mending", "Insight",
}
# casts worth keeping with their times (also before the pull: a cooldown used at the pull line starts before it)
WATCH_CASTS = {
    "Arcane Power", "Presence of Mind", "Evocation", "Fire Blast", "Arcane Wrath", "Inner Focus", "Innervate",
    "Divine Favor", "Elemental Mastery", "Lightning Mastery", "Mana Tide Totem", "Windfury Totem", "Mana Spring Totem",
    "Strength of Earth Totem", "Stoneskin Totem", "Grace of Air Totem", "Searing Totem", "Magma Totem", "Prayer of Mending",
    "Swiftmend", "Wild Growth", "Holy Shield", "Consecration", "Judgement", "Holy Strike", "Hammer of Wrath", "Shield Slam",
    "Revenge", "Thunder Clap", "Shield Block", "Sunder Armor", "Demoralizing Shout", "Rend", "Flame Shock",
    "Chain Lightning", "Lightning Bolt", "Seal of Fury", "Seal of Command", "Seal of Righteousness", "Renew",
    "Prayer of Healing", "Shoot", "Rejuvenation", "Regrowth", "Last Stand", "Shield Wall", "Lay on Hands", "Divine Shield",
    "Pyroblast", "Fireball", "Frostbolt", "Scorch", "Arcane Blast", "Arcane Missiles", "Holy Shock", "Lesser Healing Wave",
    "Healing Wave", "Chain Heal", "Riptide", "Restore Mana", "Blade Flurry", "Adrenaline Rush",
    "Replenish Mana", "Dark Rune", "Demonic Rune", "Healing Potion", "Nature's Swiftness",
}
MANA_ITEMS = ("Restore Mana", "Replenish Mana", "Dark Rune", "Demonic Rune", "Evocation", "Innervate", "Mana Tide Totem")
MIN_ALIVE = 30.0      # a pull where the raider lived less than this says little about their rotation
PROC_LIFE = 14.5      # a proc that lasted this long ran out (they last 15 s) instead of being used


class Track:
    """Aura events and cast times from the whole log, filled in by raid_report.read_log."""

    def __init__(self):
        self.auras = defaultdict(list)      # (target guid, aura name) -> [(t, event, caster guid, stacks)]
        self.casts = defaultdict(list)      # (caster guid, spell name) -> [t]

    def aura(self, ev, t, f, src, dst, sfl, dfl, in_raid):
        n = f[13] if len(f) > 13 and f[13].isdigit() else "1"
        if f[12] == "BUFF" and dst.startswith("Player-") and in_raid(dfl):
            self.auras[(dst, f[10])].append((t, ev, src, int(n)))
        elif f[12] == "DEBUFF" and not dst.startswith("Player-") and src.startswith("Player-") and in_raid(sfl):
            self.auras[(dst, f[10])].append((t, ev, src, int(n)))

    def cast(self, t, src, name):
        self.casts[(src, name)].append(t)


def intervals(events, src=None, need=1):
    """[(start, end)] while the aura held at least `need` stacks, from its events (only the caster's if src is given).
    An aura still on at the end of the log ends at infinity."""
    out, stacks, t0 = [], 0, None
    for t, ev, s, n in events:
        if src is not None and s != src:
            continue
        before = stacks
        if ev == "SPELL_AURA_APPLIED":
            stacks = 1
        elif ev in ("SPELL_AURA_APPLIED_DOSE", "SPELL_AURA_REMOVED_DOSE"):
            stacks = n
        elif ev == "SPELL_AURA_REMOVED":
            stacks = 0
        elif ev == "SPELL_AURA_REFRESH":
            stacks = max(stacks, 1)
        if before < need <= stacks:
            t0 = t
        elif before >= need > stacks and t0 is not None:
            out.append((t0, t))
            t0 = None
    if t0 is not None:
        out.append((t0, float("inf")))
    return out


def merge(ivs):
    out = []
    for a, b in sorted(ivs):
        if out and a <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], b))
        else:
            out.append((a, b))
    return out


def overlap(ivs, t0, t1):
    return sum(max(0.0, min(b, t1) - max(a, t0)) for a, b in ivs)


class Ctx:
    """One raider's night, with the measurements the checklists are built from."""

    def __init__(self, o, real, track, people, boss_guids):
        self.o, self.real, self.tr, self.people = o, real, track, people
        self.g, self.cls, self.spec = o["guid"], o["cls"], o["spec"]
        self.wins = []                       # (start, end while alive, pull, boss guids)
        for e, bg in zip(real, boss_guids):
            d = e["P"].get(self.g)
            if d is None:
                continue
            alive = (d["death"] if d["death"] is not None else e["end"] - e["start"])
            if alive >= MIN_ALIVE:
                self.wins.append((e["start"], e["start"] + alive, e, bg))
        self.time = sum(b - a for a, b, _, _ in self.wins)

    def minutes(self):
        return max(self.time, 1.0) / 60.0

    # ---- auras
    def self_up(self, *names, need=1):
        """Share of the time alive in these pulls with any of these buffs on the raider."""
        ivs = merge([iv for nm in names for iv in intervals(self.tr.auras.get((self.g, nm), []), need=need)])
        return sum(overlap(ivs, a, b) for a, b, _, _ in self.wins) / max(self.time, 1.0)

    def boss_up(self, name, mine=False, need=1):
        """Share of the pulls' length that the boss had this debuff (put on by this raider if mine)."""
        have = tot = 0.0
        for a, _, e, bg in self.wins:
            if not bg:
                continue
            for guid in bg:
                ivs = merge(intervals(self.tr.auras.get((guid, name), []), self.g if mine else None, need))
                have += overlap(ivs, e["start"], e["end"]) / len(bg)
            tot += e["end"] - e["start"]
        return have / tot if tot else 0.0

    def hot_up(self, name, tank_guid, mine=True):
        """Share of the time the tank was alive in these pulls that they carried this raider's HoT."""
        ivs = merge(intervals(self.tr.auras.get((tank_guid, name), []), self.g if mine else None))
        have = tot = 0.0
        for _, _, e, _ in self.wins:
            d = e["P"].get(tank_guid)
            if d is None:
                continue
            end = e["start"] + (d["death"] if d["death"] is not None else e["end"] - e["start"])
            have += overlap(ivs, e["start"], end)
            tot += end - e["start"]
        return have / tot if tot else 0.0

    def proc_use(self, name):
        """(procs, expired unused) for a buff that comes from procs and lasts 15 s."""
        ev = sorted(self.tr.auras.get((self.g, name), []))
        procs = gone = 0
        on = None
        for t, e, _, _ in ev:
            if e == "SPELL_AURA_APPLIED":
                on = t
                if any(a <= t <= b for a, b, _, _ in self.wins):
                    procs += 1
            elif e == "SPELL_AURA_REMOVED" and on is not None:
                if t - on >= PROC_LIFE and any(a <= on <= b for a, b, _, _ in self.wins):
                    gone += 1
                on = None
        return procs, gone

    # ---- casts
    def count(self, *names):
        return sum(1 for nm in names for t in self.tr.casts.get((self.g, nm), [])
                   if any(a <= t <= b for a, b, _, _ in self.wins))

    def per_min(self, *names):
        return self.count(*names) / self.minutes()

    def on_cooldown(self, name, cd):
        """(used, possible): casts in the pulls against the most a cooldown of `cd` seconds allows, cast as soon as it is
        ready inside a pull (a cast before the first pull starts the cooldown)."""
        times = sorted(self.tr.casts.get((self.g, name), []))
        first = self.wins[0][0] if self.wins else 0
        ready = max([t + cd for t in times if t < first], default=-1e18)
        possible = 0
        for a, b, _, _ in self.wins:
            t = max(a, ready)
            while t <= b - 3:
                possible += 1
                ready = t + cd
                t = ready
        used = self.count(name)
        return used, max(possible, used)

    def casts_per_pull(self, *names):
        return [sum(1 for nm in names for t in self.tr.casts.get((self.g, nm), []) if a <= t <= b)
                for a, b, _, _ in self.wins]

    # ---- mana
    def dry_pulls(self, low=10):
        """Pulls in which mana fell under `low`%, and how many of those had a mana item or Evocation cast."""
        dry = used = 0
        for a, b, e, _ in self.wins:
            m = e["P"][self.g]["mana"]
            if m and min(100 * x / mx for _, x, mx in m) < low:
                dry += 1
                used += any(a <= t <= b for nm in MANA_ITEMS for t in self.tr.casts.get((self.g, nm), []))
        return dry, used


def R(check, got, goal, ok, src, good=None, fix=None):
    return {"check": check, "got": got, "goal": goal, "ok": ok, "src": src, "good": good, "fix": fix}


def pct(x):
    return f"{x * 100:.0f}%"


def uptime_row(check, x, goal, src, what, sim=None, fix_extra=""):
    ok = x >= goal
    return R(check, pct(x), f"{pct(goal)} or more" + (f" (sim {pct(sim)})" if sim is not None else ""), ok, src,
             good=f"{what} up {pct(x)} of the time",
             fix=f"{what} up only {pct(x)} of the time ("
                 + (f"the sim holds {pct(sim)}" if sim is not None else f"aim for {pct(goal)} or more") + ")" + fix_extra)


def cd_row(c, check, name, cd, goal, src, fix_extra="", lead=None):
    used, possible = c.on_cooldown(name, cd)
    x = used / possible if possible else 1.0
    ok = x >= goal
    word = f"{name}" if lead is None else lead
    return R(check, f"{used} of {possible} possible", f"{pct(goal)} or more of the casts the cooldown allows ({cd:g} s)", ok, src,
             good=f"{word} used {used} of {possible} possible times",
             fix=f"{word} used only {used} of {possible} possible times (every {cd:g} s){fix_extra}")


def rate_row(c, check, name, cd, sim_rate, src, share=0.85, fix_extra="", what="cooldown"):
    """Casts a minute against the most a cooldown of `cd` seconds allows; the goal is `share` of what the sim reaches
    (the sim never moves or waits on a mechanic, so a raider is not asked to match it exactly)."""
    names = [name] if isinstance(name, str) else list(name)
    n, top = c.per_min(*names), 60.0 / cd
    goal = sim_rate * share
    a = "an" if f"{cd:g}".startswith("8") else "a"
    return R(check, f"{n:.1f} a minute ({pct(n / top)} of the most possible)",
             f"{goal:.1f} or more a minute (sim {sim_rate:.1f}, most possible {top:.1f})", n >= goal, src,
             good=f"{check} {n:.1f} times a minute, {pct(n / top)} of the most {a} {cd:g} second {what} allows",
             fix=f"{check} {n:.1f} times a minute, {pct(n / top)} of what {a} {cd:g} second {what} allows (the sim reaches "
                 f"{pct(min(1, sim_rate / top))}){fix_extra}")


def proc_row(c, name, src):
    procs, gone = c.proc_use(name)
    if procs < 10:
        return None
    x = 1 - gone / procs
    return R(f"{name} procs used", f"{procs - gone} of {procs}", "9 in 10 or more", x >= 0.9, src,
             good=None, fix=f"{gone} of {procs} {name} procs ran out unused: spend them as they come up")


def mana_row(c, src):
    if c.cls not in ("Mage", "Priest", "Druid", "Shaman", "Paladin", "Warlock", "Hunter"):
        return None
    lows = [min(100 * x / mx for _, x, mx in e["P"][c.g]["mana"]) for _, _, e, _ in c.wins if e["P"][c.g]["mana"]]
    if not lows:
        return None
    dry, used = c.dry_pulls()
    items = c.count(*MANA_ITEMS)
    got = f"lowest {st.median(lows):.0f}% on a typical pull; {items} mana items cast"
    if not dry:
        return R("Mana", got, "no pull under 10% without a mana item", True, src)
    return R("Mana", got + f"; {dry} pulls under 10%", "no pull under 10% without a mana item", used >= dry, src,
             fix=f"Ran under 10% mana in {dry} pulls and used a potion, rune or Evocation in only {used}: use them before the "
                 "bar is empty")


def casting_row(o, src="from the log"):
    idle = st.median(o["idle"]) if o["idle"] else 0
    return R("Time casting", pct(1 - idle), f"{pct(0.7)} or more", idle <= 0.3, src)


# ---------------------------------------------------------------- specs

def arcane_mage(c):
    s = "mage/dps/apls/arcane.apl.siml"
    rows = [
        cd_row(c, "Arcane Power on cooldown", "Arcane Power", 180, 0.8, s + ": autocast_other_cooldowns, sim 2 in 240 s",
               fix_extra=": pair it with Presence of Mind and Arcane Wrath"),
        cd_row(c, "Presence of Mind on cooldown", "Presence of Mind", 180, 0.8,
               s + ": strict_sequence(Presence of Mind, Arcane Wrath), sim 2 in 240 s"),
        rate_row(c, "Arcane Wrath", "Arcane Wrath", 10, 4.8, s + ": cast when ready, sim 4.8 a minute"),
        rate_row(c, "Fire Blast", "Fire Blast", 6, 5.5, s + ": cast when ready, sim 5.5 a minute"),
    ]
    dab = defaultdict(float)
    for u in c.o["pulls"]:
        for nm_, amt, *_ in u["dab"]:
            dab[nm_] += amt
    total = sum(dab.values()) or 1
    off = sum(dab[k] for k in ("Pyroblast", "Fireball", "Frostbolt", "Scorch") if k in dab) / total
    rows.append(R("Damage from outside the rotation", pct(off), f"{pct(0.05)} or less", off <= 0.05,
                  s + ": never casts Pyroblast, Fireball or Frostbolt",
                  good=None, fix=f"{pct(off)} of the damage came from Pyroblast, Fireball and Frostbolt; the rotation is Arcane "
                                 "Blast, Missiles on Missile Barrage, Arcane Wrath and Fire Blast"))
    rows += [r for r in (proc_row(c, "Missile Barrage", s + ": Arcane Missiles whenever Missile Barrage is up"),
                         proc_row(c, "Clearcasting", "from the log"), mana_row(c, s + ": Evocation at 10% mana")) if r]
    return rows


def prot_warrior(c):
    s = "warrior/protection/apls/default.apl.siml"
    sb = c.self_up("Shield Block")
    hits = [h for _, _, e, _ in c.wins for h in e["P"][c.g]["swings"]]
    up = merge(intervals(c.tr.auras.get((c.g, "Shield Block"), [])))
    w_up = [h for h in hits if any(a <= h[0] <= b for a, b in up)]
    w_no = [h for h in hits if not any(a <= h[0] <= b for a, b in up)]
    cu, cn = sum(h[1] for h in w_up), sum(h[1] for h in w_no)
    rows = [uptime_row("Shield Block up", sb, 0.75, s + ": cast at 40 rage or when Revenge is not ready, sim 88%",
                       "Shield Block", sim=0.88,
                       fix_extra=f": {cn} crushing blows landed with it down against {cu} with it up" if hits else "")]
    if hits:
        rows.append(R("Crushing blows", f"{cu} in {len(w_up)} hits with Shield Block up, {cn} in {len(w_no)} without",
                      "information", None, "boss melee on this tank"))
    rows += [
        uptime_row("Sunder Armor, 5 stacks", c.boss_up("Sunder Armor", need=5), 0.8,
                   s + ": sunder_armor until 5 stacks, refresh under 10 s", "Sunder Armor at 5 stacks on the boss",
                   fix_extra=": refresh it before it falls off"),
        uptime_row("Demoralizing Shout", c.boss_up("Demoralizing Shout", mine=True), 0.8,
                   s + ": demoralizing_shout when it should refresh", "Demoralizing Shout on the boss"),
        uptime_row("Thunder Clap", c.boss_up("Thunder Clap", mine=True), 0.8, s + ": thunder_clap, sim 98%",
                   "Thunder Clap on the boss", sim=0.98),
        uptime_row("Rend", c.boss_up("Rend", mine=True), 0.7, s + ": rend when it is not up, sim 81%", "Rend on the boss", sim=0.81),
        rate_row(c, "Shield Slam", "Shield Slam", 6, 9.75, s + ": cast when ready, sim 9.8 a minute"),
        rate_row(c, "Revenge", "Revenge", 5, 10.2, s + ": cast when ready, sim 10.2 a minute"),
    ]
    return rows


def prot_paladin(c):
    s = "paladin/protection/apls/default.apl.siml"
    rows = [
        uptime_row("Holy Shield up", c.self_up("Holy Shield"), 0.8, s + ": holy_shield on cooldown, sim 90%", "Holy Shield",
                   sim=0.90, fix_extra=": cast it on every cooldown (10 s)"),
        uptime_row("Consecration under the boss", c.self_up("Consecration"), 0.75, s + ": consecration on cooldown, sim 94%",
                   "Standing in Consecration", sim=0.94),
        rate_row(c, "Judgement", "Judgement", 8, 7.5, s + ": judgement first, every 8 s, sim 7.5 a minute"),
        rate_row(c, "Holy Strike", "Holy Strike", 6, 8.8, s + ": holy_strike, sim 8.8 a minute"),
        uptime_row("Seal of Fury up", c.self_up("Seal of Fury"), 0.5, s + ": seal_of_fury when it ends, sim 63%", "Seal of Fury",
                   sim=0.63, fix_extra=": the rotation holds Seal of Fury (it is what Judgement of Fury rides on)"),
        uptime_row("Judgement of Fury on the boss", c.boss_up("Judgement of Fury", mine=True), 0.3,
                   s + ": judgement under Seal of Fury, sim 37%", "Judgement of Fury on the boss", sim=0.37),
    ]
    rf = c.self_up("Righteous Fury")
    rows.append(R("Righteous Fury up", pct(rf), f"{pct(0.95)} or more", rf >= 0.95, s + ": prepull",
                  fix=None))
    return rows


def ret_paladin(c):
    s = "paladin/retribution/apls/default.apl.siml"
    seal = c.self_up("Seal of Command", "Seal of Righteousness", "Seal of Wisdom", "Seal of Light", "Seal of Fury")
    rows = [
        rate_row(c, "Judgement", "Judgement", 8, 7.0, s + ": judgement first, sim 7.0 a minute"),
        rate_row(c, "Consecration", "Consecration", 8, 6.9, s + ": consecration at 10% mana or more, sim 6.9 a minute"),
        rate_row(c, "Holy Strike", "Holy Strike", 10, 5.8, s + ": holy_strike, sim 5.8 a minute"),
        R("A seal up", pct(seal), f"{pct(0.95)} or more (sim 99%)", seal >= 0.95, s + ": seal of command and righteousness",
          good=f"A seal up {pct(seal)} of the time", fix=f"No seal up {pct(1 - seal)} of the time: recast it as it ends"),
    ]
    rows.append(R("Hammer of Wrath", f"{c.per_min('Hammer of Wrath'):.1f} a minute", "information (sim 2.0 a minute)", None,
                  s + ": whenever the target is under 20%"))
    rows.append(R("Seal casts", f"{c.per_min('Seal of Command', 'Seal of Righteousness'):.1f} a minute", "about 8 (sim 8.0)", None,
                  s + ": twists Command and Righteousness around Judgement, so many recasts are by design"))
    r = mana_row(c, s + ": consecration and exorcism hold at 10% mana")
    return rows + ([r] if r else [])


def elemental(c):
    s = "shaman/elemental/defaults.siml (apl)"
    rows = [
        uptime_row("Flame Shock on the boss", c.boss_up("Flame Shock", mine=True), 0.75, s + ": multidot flame_shock, sim 91%",
                   "Flame Shock on the boss", sim=0.91, fix_extra=": recast it as it ends"),
        rate_row(c, "Lightning Bolt and Chain Lightning", ("Lightning Bolt", "Chain Lightning"), 2, 28.4,
                 s + ": lightning_bolt filler, chain_lightning on cooldown, sim 28.4 a minute", share=0.8,
                 what="cast time", fix_extra=f"; {c.count('Lesser Healing Wave', 'Healing Wave', 'Chain Heal', 'Riptide')} casts went to healing spells"),
    ]
    used, possible = c.on_cooldown("Elemental Mastery", 120)
    u2, p2 = c.on_cooldown("Lightning Mastery", 120)
    if u2 or not used:
        used, possible = u2, p2
        nm = "Lightning Mastery"
    else:
        nm = "Elemental Mastery"
    x = used / possible if possible else 1.0
    rows.append(R(f"{nm} on cooldown", f"{used} of {possible} possible", f"{pct(0.8)} or more of the casts the cooldown allows (120 s)",
                  x >= 0.8, s + ": cast on cooldown once Flame Shock is up, sim 2 in 240 s",
                  good=f"{nm} used {used} of {possible} possible times", fix=f"{nm} used only {used} of {possible} possible times (every 120 s)"))
    pulls = len(c.wins)
    for what, names, why in (("Windfury Totem", ("Windfury Totem",), "windfury_totem in the prepull"),
                             ("Mana Spring Totem", ("Mana Spring Totem",), "mana_spring_totem in the prepull"),
                             ("Earth totem", ("Strength of Earth Totem", "Stoneskin Totem"), "strength_of_earth_totem in the prepull")):
        have = sum(1 for a, b, e, _ in c.wins if any(a - 120 <= t <= b for nm_ in names for t in c.tr.casts.get((c.g, nm_), [])))
        rows.append(R(f"{what} dropped", f"{have} of {pulls} pulls", "every pull", have >= pulls - 1, s + ": " + why,
                      fix=f"{what} not dropped in {pulls - have} of {pulls} pulls: drop it before the pull and again every 2 minutes"))
    heals = c.count("Lesser Healing Wave", "Healing Wave", "Chain Heal", "Riptide")
    rows.append(R("Healing spells cast in pulls", str(heals), "information", None, s,
                  fix=None))
    rows.append(R("Fire totem", f"{c.per_min('Searing Totem', 'Magma Totem'):.1f} dropped a minute", "information (sim 1.2)", None,
                  s + ": searing_totem when none is up"))
    rows += [r for r in (proc_row(c, "Clearcasting", "from the log"), mana_row(c, s + ": potion under 80%, rune under 70%, Mana Tide under 50%")) if r]
    return rows


def main_tanks(c):
    tanks = sorted((p for p in c.people if p["role"] == "Tank"), key=lambda p: -p["tot"]["taken"])
    return tanks


def resto_druid(c):
    s = "no APL (Resto druid is stubbed in the sim): goal is ours"
    tanks = main_tanks(c)
    rows = []
    if tanks:
        mt = tanks[0]
        for hot in ("Rejuvenation", "Regrowth"):
            x = c.hot_up(hot, mt["guid"])
            if hot == "Regrowth" and x < 0.05 and not c.count("Regrowth"):
                continue
            goal = 0.8 if hot == "Rejuvenation" else 0.0
            rows.append(R(f"{hot} on {mt['name'].split()[0]}", pct(x), f"{pct(goal)} or more" if goal else "information",
                          (x >= goal) if goal else None, s,
                          good=f"{hot} on the main tank up {pct(x)} of the time" if goal else None,
                          fix=f"{hot} on the main tank up only {pct(x)} of the time: keep it rolling on the tank" if goal else None))
    used, possible = c.on_cooldown("Swiftmend", 15)
    x = used / possible if possible else 1.0
    rows.append(R("Swiftmend", f"{used} of {possible} possible", "information (15 s cooldown, needs a HoT to eat)", None, s))
    used, possible = c.on_cooldown("Wild Growth", 8)
    x = used / possible if possible else 1.0
    rows.append(R("Wild Growth", f"{used} of {possible} possible", "information (8 s cooldown)", None, s))
    used, possible = c.on_cooldown("Innervate", 360)
    if possible:
        rows.append(R("Innervate on cooldown", f"{used} of {possible} possible", f"{pct(0.7)} or more (6 minutes)",
                      used / possible >= 0.7, s, good=f"Innervate used {used} of {possible} possible times",
                      fix=f"Innervate used only {used} of {possible} possible times (every 6 minutes)"))
    rows += [r for r in (proc_row(c, "Clearcasting", "from the log"), mana_row(c, s)) if r]
    return rows


def holy_priest(c):
    s = "no APL (the sim's priest heals dummies): goal is ours"
    rows = [cd_row(c, "Prayer of Mending on cooldown", "Prayer of Mending", 10, 0.7, s,
                   fix_extra=": it is free healing every 10 seconds"),
            R("Prayer of Healing", f"{c.count('Prayer of Healing')} casts, {c.per_min('Prayer of Healing'):.1f} a minute",
              "information", None, s)]
    tanks = main_tanks(c)
    if tanks:
        mt = tanks[0]
        x = c.hot_up("Renew", mt["guid"])
        rows.append(R(f"Renew on {mt['name'].split()[0]}", pct(x), f"{pct(0.5)} or more", x >= 0.5, s,
                      good=f"Renew on the main tank up {pct(x)} of the time",
                      fix=f"Renew on the main tank up only {pct(x)} of the time: a cheap HoT that keeps the tank topped"))
    rows.append(cd_row(c, "Inner Focus on cooldown", "Inner Focus", 180, 0.7, s))
    w = c.count("Shoot")
    rows.append(R("Wand shots in pulls", str(w), "none", w <= 5, s, good=None,
                  fix=f"{w} wand shots during boss pulls: spend those global cooldowns on Renew or Prayer of Mending"))
    rows += [r for r in (mana_row(c, s),) if r]
    return rows


def rogue(c):
    """Each rogue spec against its own preset's rotation. Subtlety Death Mark keeps Garrote up and uses Preparation;
    Combat opens with Garrote once (sim 8%) and has no Preparation, so those checks belong to Subtlety only."""
    r = c.o.get("rogue") or {}
    up, rows, spec = r.get("up", {}), [], c.spec
    if spec == "Subtlety Death Mark":
        s = "rogue rotation of the Subtlety Death Mark sim"
        for nm_, goal, perfect in (("Garrote", 0.8, "97%"), ("Rupture", None, ""), ("Slice and Dice", 0.8, "94%")):
            if nm_ in up:
                rows.append(R(f"{nm_} up", pct(up[nm_]), f"{pct(goal)} or more (perfect {perfect})" if goal else "information",
                              (up[nm_] >= goal) if goal else None, s))
        if r.get("dm_gap"):
            rows.append(R("Death Mark cadence", f"every {r['dm_gap']:.0f} s", "13 s or less", r["dm_gap"] <= 13, s))
        rows.append(R("Preparation used", str(c.o["tot"]["casts"].get("Preparation", 0)), "at least once",
                      bool(c.o["tot"]["casts"].get("Preparation", 0)), s))
    elif spec == "Combat":
        s = "rogue rotation of the Combat SS/BS sim"
        if "Slice and Dice" in up:
            rows.append(R("Slice and Dice up", pct(up["Slice and Dice"]), f"{pct(0.8)} or more (sim 92%)",
                          up["Slice and Dice"] >= 0.8, s + ": keeps Slice and Dice up, sim 92%"))
        rows.append(cd_row(c, "Blade Flurry on cooldown", "Blade Flurry", 120, 0.7, s + ": cast on cooldown, sim 2.7 in 240 s"))
        if c.count("Adrenaline Rush"):
            rows.append(cd_row(c, "Adrenaline Rush on cooldown", "Adrenaline Rush", 300, 0.7, s + ": cast on cooldown"))
    else:
        # no trustworthy sim reference for this spec yet (the Asn Muti preset needs daggers): numbers only, no goals
        s = f"no checklist for {spec or 'this'} rogue yet: shown as information"
        for nm_ in ("Rupture", "Slice and Dice"):
            if nm_ in up:
                rows.append(R(f"{nm_} up", pct(up[nm_]), "information", None, s))
    return rows


CHECKS = {("Mage", "Arcane"): arcane_mage, ("Warrior", "Protection"): prot_warrior,
          ("Paladin", "Protection"): prot_paladin, ("Paladin", "Retribution"): ret_paladin,
          ("Shaman", "Elemental"): elemental, ("Druid", "Restoration"): resto_druid, ("Priest", "Holy"): holy_priest,
          ("Rogue", "Subtlety Death Mark"): rogue, ("Rogue", "Assassination"): rogue, ("Rogue", "Combat"): rogue}


def generic(c):
    """Any other spec: casting time, consumables and mana, plus defensive cooldowns for tanks."""
    s = "generic: no spec checklist yet"
    rows = []
    if c.o["role"] == "Tank":
        n = c.count("Shield Block", "Holy Shield", "Last Stand", "Shield Wall", "Divine Shield", "Lay on Hands")
        rows.append(R("Defensive cooldowns used", str(n), "information", None, s))
    pots = sum(v for k_, v in c.o["tot"]["casts"].items() if any(w in k_ for w in ("Potion", "Rune", "Healthstone", "Restore")))
    rows.append(R("Potions, runes and healthstones", str(pots), "information", None, s))
    r = mana_row(c, s)
    return rows + ([r] if r else [])


def checklist(o, real, track, people, boss_guids):
    c = Ctx(o, real, track, people, boss_guids)
    if not c.wins:
        return []
    fn = CHECKS.get((o["cls"], o["spec"]), generic)
    rows = [r for r in fn(c) if r]
    if fn is not rogue and o["role"] != "Tank":
        rows.append(casting_row(o))
    return rows


def bullets(rows, most=3):
    """(good, fix) card bullets from the checklist rows: the failed checks, and the passed ones that carry a line."""
    fix = [r["fix"] for r in rows if r["ok"] is False and r["fix"]] + [r["fix"] for r in rows if r["ok"] is None and r["fix"]]
    good = [r["good"] for r in rows if r["ok"] and r["good"]]
    return good[:most - 1], fix[:most]
