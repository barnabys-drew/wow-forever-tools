---
name: raid-report
description: Build an honest S-to-D raid report card from a WoW Forever raid night's combat log and publish it as a shareable page. Every raider's Armory model under tier banners, a card per player (verdict, numbers, what went well, what to fix), buffs and consumables grid, dispel credit, what killed us, and lessons. Use when the user says /raid-report, "grade the raid", "report card for tonight", "tier list the raid", "make a raid report", optionally with a date or a log path.
---

# Raid report card

The engine is `~/.claude/skills/wow-forever-tools/raidreport/raid_report.py`.
It reads one combat log, grades everyone, fetches Armory renders, and writes a static site. Your job is the part the
log cannot do: check every claim, add context, and write it honestly.

Arguments: none = the newest log with boss pulls; a date (`2026-12-19`) = the log from that night; a path = that log.
Logs: `/mnt/d/Battle.net/World of Warcraft/_forever_/Logs/WoWCombatLog-MMDDYY_HHMMSS.txt`. One log can hold PvP too;
only ENCOUNTER_START..END pulls are graded. The Warcraft Logs app moves uploaded logs into `Logs/warcraftlogsarchive/`
(`Archive-WoWCombatLog-...`): look there for older nights; the no-argument search only reads `Logs/`.

**A night you didn't record (or left early):** a Warcraft Logs link or code = build from that upload:
`raid_report.py --from-wcl CODE|URL`. `scripts/wcl_log.py` fetches the report's events (read-only API, cached in
`~/.cache/forever-sim/wcl-logs/`) and writes them back out as a WoWCombatLog in the game's own format, so everything
below works unchanged; percentiles come from the same report. Checked on 12-12 against the real log
(`wcl_log.py CODE --check REAL_LOG`): damage, healing, casts and damage taken identical for every raider; grades
within 1 point (one tier change, on a line). What it cannot see: failed casts, and buffs cast *between* fights
(Warcraft Logs keeps only in-fight events; a buff that comes off without going on is put back on at the first quiet
moment after its last event, which matched 93% of pull-start buffs), world buffs that never drop. Say on the page
that the night came from someone else's upload, and whose (the report's owner). The same file works for the rogue
fight review: `forever_sim.py fight --log-dir ~/.cache/forever-sim/wcl-logs`.

## Steps

1. **Build the draft.**
   `cd ~/.claude/skills/wow-forever-tools/raidreport && python3 raid_report.py [--log PATH] --out /tmp/<scratch>/rr`
   (takes a few minutes; it prints each raider's tier, score and role). Use the session scratchpad for `--out`.
   Watch stderr for `warning: dispelled debuff with no known type`: look the spell up on
   `https://www.wowhead.com/forever/spell=<id>` (web-fetch agent), add it to `DEBUFF_TYPE`, rerun.
2. **Check roles and specs** in the printed list. Tanks are found by tank spells plus top-2 damage taken, healers by
   healing > damage, specs by casts (the Armory shows whatever spec someone logged out in). If one is wrong, fix it
   in the notes (`spec`, `role_label`), not by hand-editing the page.
3. **Read `notes.draft.json`** (the generated text for every player) and **verify each claim** against the log
   before keeping it: counts, "most/least of anyone", who died first, killers. Earlier drafts shipped wrong
   superlatives; a quick script over the log beats trusting the draft. Things to know:
   - Always name the character when reading one player's fights: the raid can hold another rogue.
   - Damage to friendly units (e.g. Well of Sorrow's Power Overwhelming) is never damage.
   - Totem dispels don't appear as SPELL_DISPEL; the script credits them from early-ending debuffs.
   - Check what can dispel what before blaming a healer (priests can't remove poison, etc.).
4. **Ask the user for context the log can't see**, briefly, only if they haven't already given it: who led the raid, first
   night on a boss, assignments (who was on adds, kicks, dispels), anyone on an alt or new spec. One question round.
5. **Write `raidreport/nights/<YYYY-MM-DD>.json`** (copy the draft, edit). Keys, all optional:
   `title`, `intro`, `facts`, `how_lead`, `role_text`, `killers`, `lessons`, `buffs_note`, `artifact`
   (slug of the published page), and `players` keyed by "First Last" with `tier`, `spec`, `role_label`, `verdict`,
   `verdict_append`, `numbers`, `good`, `fix`. Override `tier` only with a reason in the verdict; leave the score
   alone. Buff and dispel bullets are added automatically even under hand-written `good`/`fix`.
   `nights/example.json` shows the format (made-up names).
5b. **World percentiles.** The report looks the night up on forever.warcraftlogs.com by itself (the upload with the
   most of our raiders, in a window around the log's pulls; `wcl_user_id` in config.toml makes that exact and cheap),
   and prints the report it found: check it is the right night. To force one, put the code or link in the night's
   JSON as `"wcl"` (or `--wcl`); `--no-wcl` skips it. Uploading is only through Warcraft Logs' own uploader (Live
   Log mode uploads during the raid); the API credentials are read-only, and imitating the uploader is off limits. Kills then get each raider's Warcraft Logs percentile in
   the parse, in the site's colours; wipes have none (the site ranks kills only). Credentials:
   `~/.config/forever-sim/warcraftlogs.env` (chmod 600), filled from the clipboard by
   `python3 ~/.claude/skills/wow-forever-tools/scripts/wcl.py save id` then `save secret` (copy each value first; it
   prints only a masked form), and `wcl.py check` proves they work. Never print, cat or echo that file. If the
   credentials are missing or refused, the report builds without percentiles and says so in a warning.
6. **Rerun with `--notes nights/<date>.json`**, then screenshot to check the look: serve `<out>/site` with
   `python3 -m http.server PORT --bind 127.0.0.1` (run it in the background, stop it by its PID after), and
   `~/.cache/ms-playwright/chromium_headless_shell-*/chrome-headless-shell-linux64/chrome-headless-shell --no-sandbox
   --hide-scrollbars --window-size=1280,5400 --virtual-time-budget=4000 --screenshot=out.png URL` (also 390 wide for
   phones). Read the PNG; crop with ffmpeg to look at one section.
7. **Publish** into the one shared page, artifact ("Raid report cards", its slug kept in
   your own notes), where every night is a tab.
   The artifact holds each night's site in its own folder (`2026-12-12/index.html`, `img/`, `bg/`), `nights.json`
   (newest first: `date`, `raid`, `label`, plus for the index `name` (a short title for the night), `raiders`,
   `pulls`, `parse` (raid parse average), `bosses` [{`n`, `wipes`, `kill`}] in pull order, and `top` [{`n`, `t` tier,
   `s` spec, `img` file stem in `<date>/img/`}] for the three best scores) and a root `index.html` that lists every
   night as a card (name, date, bosses, top three models); each night's tab bar starts with an "All nights" link to it; the master copies of
   both are in `raidreport/site_root/`. Each page's tab bar reads `../nights.json` at view time, so a new night is:
   add its line to `site_root/nights.json`, then `publish_files` (default patch mode) with `<date>/...` for every
   file of the new site plus `nights.json`; older nights stay untouched. Republishing needs `shared_live: "public"`
   and `artifact_title: "Raid report cards"`. Rebuilding an older night: publish only its folder.

8. **Commit and push** the night's JSON (and any script fixes) to the wow-forever-tools repo: `main`, explicit paths.
9. **Tell the user**: the link, the tier list in one line, their own grade and top fix, and anything you corrected or
   are unsure of.

## The full parse

Every card has a "Full parse" button: a dialog with the score arithmetic ("Why B": output, early deaths, deaths on
kills, cleansing, missed cures, summing to the score), a table of every graded pull (result, time alive, DPS or HPS,
against the role median, rank, idle, death), and per pull the ability breakdown (amount, share, casts, hits/ticks,
crit, average, misses or overheal), damage taken by source and a death recap of the last 5 seconds. Each pull also has a damage or healing
per second graph (5 s buckets, 15 s smoothing) against the role's raid median, with the death marked, and the parse
ends with "Compare with someone": any other raider, one pull (both lines on one graph, numbers and ability tables side
by side) or the whole night. World percentiles come only from Warcraft Logs (step 5b), never computed here.

### Rotation checks (spec checklists)

Every parse has a "Rotation checks" table (check, this night, goal, tick/cross) from `raidreport/checklists.py`, and the
failed and passed checks also become card bullets (not under hand-written `good`/`fix` in the night's notes; the draft
holds them, so compare it with the notes and add the ones that are true). Display and bullets only: grades never move.
Rogues show their existing bleed/Slice and Dice/Death Mark/Preparation rows; every other spec has its own list, and any
spec without one falls back to casting time, consumables and mana.

- **Where goals come from.** The WoWSims Forever APL for the spec (`~/.cache/forever-sim/specs/<tag>/<class>/<spec>/apls/`
  or `defaults.siml`; `spec_sim.SPECS` says which one is simmed), and what the sim reaches: run
  `scripts/check_ref_sim.py "First Last" Mage Arcane 240` for a spec's casts a minute and uptimes. A goal is about
  85% of the sim figure, since the sim never moves or waits on a mechanic. Shield Block 75% (sim 88%), Holy Shield 80%
  (90%), Flame Shock 75% (91%), Thunder Clap 80%, Sunder at 5 stacks 80%, a seal up 95%. Pre-applied raid debuffs
  read 100% in the sim, so Sunder and Demoralizing Shout use the APL's refresh rules instead. Resto druid and Holy
  priest have no APL (the sim's healing is stubbed): their goals are ours, and the row's source column says so.
- **Cooldowns** are "used N of M possible": M is the most casts the cooldown allows inside the pulls, casting it the
  moment it is ready (a cast before the first pull starts the clock). Lengths are the shortest gaps in the 12-12 log
  (Arcane Power and Presence of Mind and Inner Focus 180 s, Prayer of Mending 10 s, Judgement and Consecration 8 s,
  Holy Strike 10 s Ret / 6 s Prot, Shield Slam 6 s, Revenge 5 s, Innervate 360 s, Lightning Mastery 120 s). Check
  a length against the log before adding a new row; Forever changes cooldowns.
- **Auras** are tracked from SPELL_AURA_* events (`Track` in checklists.py, fed by `read_log`) by spell name, so rank
  ids do not matter. Add a name to `WATCH_AURAS` or `WATCH_CASTS` before a check can read it. Debuffs on the boss
  count only the raider's own casts where the spell is theirs (Flame Shock, Thunder Clap), any caster for Sunder stacks.
  The boss is the creature named as the encounter, else the enemy that took the most raid damage.
- **Prot warrior crushes**: boss melee hits on the tank are split by whether Shield Block was up; on 12-12 the tank took 2
  crushes in 507 hits with it up against 37 in 471 without.
- **On-use trinkets** (`raidreport/trinkets.py`, every class): the gear in each pull's COMBATANT_INFO says what was worn;
  WoWSims' db.json says which trinkets have an on-use effect, its spell and cooldown. A use is the wearer's cast of that
  spell (Forever made some, like Blackhand's Breadth, a debuff on the target), else the buff landing on them. Row: used
  N of M possible (pressed when ready, a press up to 3 s before the pull counts) and the median first press. Only
  trinkets in `OFFENSIVE` are judged (85% of possible uses, first press within 20 s), with a card bullet; healers' and
  defensive or mana trinkets are shown, never judged. Grades never move. Add a trinket to `OFFENSIVE` after checking
  its effect on wowhead.com/forever.
- Adding a spec: write a function in `checklists.py` returning rows built with `R`, `uptime_row`, `cd_row`, `rate_row`,
  and put it in `CHECKS`. Bullets need `good` and/or `fix` text on the row; `ok=None` rows are information only. When checking a
night, open a couple of parses: the breakdown rows must add up to the score (the script guarantees it; a mismatch
means a scoring change missed the breakdown).

## How grades work

Grades ask "how close did you get to your own best?" (design decision, 2026-12-13), not "how did you rank".

1. **Sim ceiling (damage dealers and tanks).** `scripts/spec_sim.py` sims each raider's spec in their own Armory
   gear with the spec's preset rotation and talents, full raid buffs and consumables, one boss, for each pull's
   length (cached in `~/.cache/forever-sim/raids/sim-ceilings.json`; ~4 s a sim, ~100 a night). Base = DPS while
   alive as a share of that ceiling, weighted by time alive, pulls where they lived 30 s+. Tiers S 90, A 80, B 70,
   C 60. Simmable: every rogue preset, Ret and Prot paladin, Elemental shaman, Arcane mage, Fury, Arms and Prot
   warrior, and since 2026-12-16 Enhancement shaman, Balance and Feral (cat) druid, Shadow priest, Marksmanship, Beast
   Mastery and Survival hunter, and Affliction, Demonology and Destruction warlock, so every damage dealer is measured
   against their own ceiling. Fire mage since 12-16; Combat rogue maps to the "Combat BS" preset with a dagger main
   hand, else "Combat SS" (WoWSims split "Combat SS/BS" in two). Only healers and bear tanks are left without one. Try one by hand:
   `spec_sim.py "First Last" "Paladin Retribution" 255`.
   When WoWSims ships a new spec, add it to `SPECS` in `spec_sim.py`; check that `build()` gives it an `encounter`
   (one without never got its fight length: Prot paladin and Prot warrior ceilings were wrong until 2026-12-16).
<<<<<<< skills/raid-report/SKILL.md
   **Boss weighting** (`raidreport/boss_factor.py`, 2026-12-17): the sim is Patchwerk, so each pull's share is
   divided by that boss's factor: the top 10 kills of the spec on Warcraft Logs (page 1, gear_tips.top_gear, full
=======
   **Boss weighting** (`raidreport/boss_factor.py`, Drew 2026-12-17): the sim is Patchwerk, so each pull's share is
   divided by that boss's factor, on kills only (wipes keep the raw share: 12-12's Well of Sorrow wipes all dropped
   when the kill-measured 1.3x was applied to them): the top 10 kills of the spec on Warcraft Logs (page 1, gear_tips.top_gear, full
>>>>>>> /tmp/claude-1000/s/531238619645/scratchpad/mf/new
   gear kept), each simmed in their own gear on the preset talents for their kill length; their median real/sim on
   the boss over the median of those across the night's bosses (at least 4). Relative on purpose: top players beat
   their own sim on most bosses (world buffs, adds), so the raw figure would just make grades harsher. 12-16: Bandalar
   1.14 to 1.64 by spec, Battalion and Gharalis 0.87 to 0.95; parses moved 1 to 4 points. Cached in
   `raids/boss-factors.json`; a refused Warcraft Logs query leaves that spec on the raw share for the build (warning),
   so fill the cache first. `--no-boss-factor` turns it off.
2. **Own potential (healers).** No sim models the damage a raid took (WoWSims' priest healer heals 9 dummies that
   never take damage; Resto druid is stubbed, Resto shaman disabled; checked 2026-12-13). So from the log: share of
   each pull spent casting, less overhealing above 30%, weighted by time alive, same tiers. Mana (lowest point,
   spent, healing per mana) comes from the advanced-logging power fields on each SPELL_CAST_SUCCESS and is shown,
   not graded. End-of-pull mana is unreliable on wipes (Spirit of Redemption etc.): use the lowest point.
3. **World percentile** for any spec with neither. Bands S 95, A 75, B 50, C 25.
4. **Raid-relative** only when none of these exists (docstring formula).

All three then take the same adjustments: minus 2 per early death (at most 15), plus 1 per harmful effect removed
per pull (at most 10, not tanks), plus a utility bonus (below), minus 5 for a healer who never cured a type their class can. The world percentile
always shows on the card and in the parse as a data point; `--no-sim` grades on it instead. Night notes written for
one grading mode (verdicts quoting percentiles, role_text overrides) need rereading when the mode changes: a stale
`role_text` override silently replaces the generated role explanation.

### Utility bonus (helping the raid)

Cleansing alone left rogues, warriors and mages with no way to earn team credit, so a utility bonus sits beside it. It
counts events inside boss pulls only, per pull (events / real pulls), and cleansing plus utility together stay under
the same cap of 10 (cleansing keeps its value first). Weights (`UTIL_W` in raid_report.py): interrupt of a hostile
cast 2, purge or steal 0.5, battle resurrection mid-pull (SPELL_RESURRECT on a raider) 5, Innervate or Power
Infusion on someone else 3, Blessing/Hand of Protection, Freedom, Sacrifice or Divine Intervention on someone else
1.5, Mana Tide Totem / Bloodlust / Heroism 2, and for non-healers 1 per 10k effective healing on others. Tanks get
utility but still no cleansing credit. The Why table gets one "Utility:" row listing the parts; the full parse has a
"Helping the raid" line and cards get "Doing well" bullets (interrupts and battle res from the first one, other
kinds from 3). Interrupts on friendly targets and everything outside a pull (duels, PvP, out-of-combat res) are
ignored. On 12-12 no boss cast anything interruptible, so interrupts and purges were zero: expect them to matter on
caster-heavy bosses. Do not credit raid buffs or totems already in the buffs grid.

### Players like you (OFF by default, `--peers`)

Design decision, 2026-12-17: off. Most of our raiders rank below the 2,000 kills Warcraft Logs lists per boss and spec
(about 3,000 ranked), and a kill below the cut-off can't be placed: the peers' share among the unlisted kills is
unknown (lower item levels sit there), and Warcraft Logs' own percentile with the listed share just returns that
percentile. With the honest rule (no figure below the cut-off, and none for a raider with any such kill) only 1 of 8 on
12-12 had one, mostly tanks (small lists), which moved them 5 to 10 points over everyone else. An earlier version
counted every unlisted kill as slower and inflated grades (four Ret paladins all 84.6 on 12-13). Worth retrying if
splitting the rankings by server (`serverSlug`) gets each list under 2,000. What follows is how it works when on.

Design decision, 2026-12-16: the sim never moves or dodges, so a damage dealer's or tank's parse is half the sim and half
"players like you" (`raidreport/peers.py`, `PEER_W` in raid_report.py): each kill against Warcraft Logs' ranked kills
of the same boss by the same spec, at an item level within 1 and a fight length within 25%, on damage over the whole
fight (the site's measure). Kills only; without 20 comparable kills, or on wipes, the sim stands alone. A pull a
damage dealer spent healing (more healing than damage) is left out of both halves.
- The site's lists stop at 2,000 kills, best first, with no item-level filter. A list is read only down to the
  night's slowest kill on it; every kill below is counted from `totalParses` (any report's rankings give it), with the
  share of peers among the slower kills read. Checked on Well of Sorrow Balance: 40 against the site's own 41.
- Item level barely predicts DPS in Forever (r 0.16, nearly everyone 60 to 62); fight length predicts more (r -0.35).
- Rankings pages draw on a "database points" allowance besides the hourly 1000 points: about 200 pages an hour, after
  which the API answers "no database points remaining". The lists are cached a week in
  `~/.cache/forever-sim/wcl/peers/`; a build that is refused grades the rest on the sim alone and says so in a warning,
  so fill the cache first (rebuild each hour into a scratch folder with `--history` on a temp file) and build the real
  night once no warning is left. `--no-peers` turns it off.
- Asking each entry's gear (`includeCombatantInfo`) used the allowance up after about 30 lists: gear for trinket and
  weapon suggestions must be fetched for the top few only.

### Gear tips from the top players (not graded)

`raidreport/gear_tips.py` (design decision, 2026-12-16), information rows in each damage dealer's and tank's checks, with a card
bullet when the sim finds a gain: the trinkets the top 100 kills of their spec wear on the night's bosses; a popular
one (20%+) they don't wear, simmed in their own gear in place of each of theirs (`spec_sim.ceiling_detail(swap=...)`),
shown as "worth getting" at +1% or more and as "not worth chasing" below; when the top 5 press the on-use trinkets
they wear (casts from those kills' own reports); and for melee, the main hand the top bring to each boss, priced on
that boss's kill length (one row per weapon, gains averaged over the bosses). Gear comes from page 1 of the rankings with `includeCombatantInfo` (one page per boss and
spec, cached a week in `~/.cache/forever-sim/wcl/topgear/`); sims are cached in `raids/gear-sims.json`. Example: 69% of top Balance druids wore Weakness Analyzer on one night, but
in one raider's gear it simmed +3 DPS, so no tip.

### Parse badge and the blend

Every card, tier-row plate and parse header shows the night's parse as a badge beside the tier letter (WoWSims share
of own ceiling; "casting" for healers; "world" where neither exists), plus the Warcraft Logs average on cards.
The tier is a blend (design decision, 2026-12-13, live from the 12-12 page on): parse 55%, survival 30% (early deaths,
damage dumped on the raid), preparation 15% (flask or battle elixir, and food), plus the helping bonus (cleansing and utility).
Survival is 100 x (1 - early deaths / pulls), minus up to 15 for damage dumped on our own raid, minus up to 15 for
avoidable damage. Avoidable damage: `AVOIDABLE` in `raid_report.py` is a hand-curated table of spell ids a raider can
dodge by moving (each entry carries a comment on why: hit counts uneven across raiders, some took none; not tank hits,
not raid-wide pulses, not dispellable DoTs). Per real pull, a non-tank's avoidable damage per second alive is divided
by the same figure averaged over the non-tank raiders on that pull; 1x or less costs nothing, 3x costs the full 15,
linear between, and the cut is the mean over the pulls judged (a pull is judged when the raid took 5k+ avoidable
damage). Tanks are not judged. The "Why" row shows the cut; the parse dialog tags those abilities "avoidable"; the
card gets a "fix" bullet at 2x or more. NOTE: a night's notes JSON `fix` list replaces the generated one, so write that
bullet by hand there. Each night, extend `AVOIDABLE`: for each new boss, list what hits raiders (the build's per-pull
"Damage taken, by source", with hit counts) and add an ability only when hits are uneven (some raiders take none) and it
is not a tank hit; add a comment, and put abilities you rejected in the "left out" comment below the table.
`--no-blend` grades on the parse alone. Verdicts that quote points must use the blend's numbers: one early death in
14 pulls costs about 2.1 points.

### History across nights

Every build saves a compact record of the night to `~/.cache/forever-sim/raids/history.json` (override with
`--history PATH` or `$WRS_HISTORY`; use a temp file when testing so the real store stays clean). Keyed by night date
(a rebuild of the same night overwrites it); inside, `raid_parse` (raid average of sim/casting parses) and `players`
keyed by full character name (`Name-Realm`), each with `tier, score, parse, kind, world, early, pulls, kills,
survival, prep, spec, cls, role`, `boss` (best sim/casting parse per boss) and `bossw` (best Warcraft Logs world percentile per boss, floored; kills only, so empty for a night with no upload; records from before this field load fine and show a dash). Each card shows a trend beside the parse badge
("53% → 61% ▲", vs the raider's last earlier night); the full parse dialog has an "Across nights" sparkline (tier
dots, parse per night) and a per-boss table (in an overflow-x scroll box, so phones are not widened): one row per boss, one column per night plus Best, each cell showing the Warcraft Logs percentile (in WCL colours, a dash on a wipe or a night with no upload) and the WoWSims potential % (share of own sim ceiling) beside it, a legend line above, and an Average row (mean of the bosses shown, per night and overall; the legend names nights with no WCL data). The facts row also shows the raid's Warcraft Logs average, or says the night has no upload. The facts row gains "raid parse average (last night
X%)" when an earlier night exists. With one night the page shows nothing but a "first night on record" note in the
dialog. Rebuild each night with its own log; backfill an older night by building it.

## Every card: a real strength and a plan (design decision, 2026-12-15)

- **Strengths.** `strengths()` makes sure every card, a D included, has at least two "Doing well" bullets that are
  true against the log, strongest first: top quarter of the role on damage while alive, more than every other raider
  of the same spec, a key ability (8%+ of their damage) used as often as the best of their class, a best pull 8+
  points above the night, never died early, among the least idle, a healer's above-even share of healing, helping
  the raid, alive 75%+ of pull time. Check a couple against the parse before publishing.
- **Plan.** `action_plan()` turns the fix list into steps ordered by points: early deaths (one line, killers named,
  each worth survival 30 / pulls), preparation (prep 15% x the gap), damage (best pull against the night, starting
  with the first failed rotation check), then the remaining checks. Rank fixes stay first. Each night's problems are
  saved as `issues` in the history store, so a repeat is tagged "[N nights in a row]" or "[also on MM-DD]".
  Rebuild nights oldest first after a change, so each sees the earlier nights' issues. Hand-written `fix` lists in
  a night's notes still replace the plan: for repeat strugglers, prefer leaving `fix` out.

- **Rotation improvements** (full parse, under the score): `rotation_review()` lists every failed rotation check and
  sets each ability against the same-spec raider with the most damage while alive (casts a minute, DPS, the gap and
  what to do: cast more often, or same casts with less damage each), plus idle time against them. Biggest DPS gap
  first; repeats tagged from the history (`gap:<ability>` and `check:<name>` issues). Display only.

## Tone and rules

- Be honest, the way they asked: everyone gets a fix list, the S included. Specific and fixable ("Garrote up 55% of
  the time"), never personal. A tier rates one log, not the person; the page says so.
- Spell ranks (requested, 2026-12-14): `rank_checks()` reads the spell id of every cast in boss pulls, ranks from
  WoWSims' `db.json` (`spellIcons`), and compares each raider with the highest rank any raider cast, tonight or on an
  earlier night (`~/.cache/forever-sim/raids/top-ranks.json`; build a newer night before re-building an older one).
  Not the database's top rank: Forever may not sell the book ranks yet. Damage spells and seals below it are a fix,
  first on the card even under hand-written fixes; heals are information (downranking saves mana); rank 1 and threat
  drops (Fade) are never flagged. Spells missing from db.json (Rejuvenation, Hemorrhage...) are not checked.
- Pickup players: tag them in the notes with `role_label` ending " · pug" (graded like everyone, marked).
- Hunters: Feign Death logs UNIT_DIED; the reader undoes a hunter's "death" followed by their own cast or swing within
  6 s. A battle res brings a raider back: time alive counts the stretches alive (`living()`), not only up to the
  first death. Specs with no sim and no upload are graded on damage against the raid median, scaled so the median
  equals the raid's median sim parse (badge "vs raid").
- Tank grades carry *, healer grades †: the log has no threat, assignments or positioning. Keep the "How to read these
  grades" section.
- Buffs are shown, never graded. Dispels are graded (credit for removing; healers lose 0.10 for never removing a type
  their class can that hit every pull).
- The page is shareable: no real names, emails or anything beyond character names and in-game facts.
- Scoring formula and tier cut-offs are in the script docstring. Change them only when asked, and say what moved.
