---
name: wow-forever-tools
description: Sim a WoW Forever rogue on its current gear and say which build to play. Pulls equipped gear and active talents from the Blizzard Armory, then runs every WoWSims Forever rogue preset build (Asn Muti, Combat SS/BS, Combat Venom, Subtlety Death Mark, Hemo Seal Fate, plus the current talents) on every legal weapon pair the player owns, including bag weapons, and prices +1% hit/crit/+20 AP. Use when asked which rogue spec/build/talents to run, whether to switch from Mutilate/Combat/Sub, which weapons to use, what a gear upgrade is worth, or to "sim my rogue" / "run the rogue sim". Also reviews real fights from the WoW combat log against a sim of the same fight: "check my last fight", "review my fight", "how did I do", "check my fights".
---

# WoW Forever rogue sim

`scripts/forever_sim.py` does the work: it builds SIML setups and runs wowsims/forever's own `wowsimcli`, so
the numbers match the site at https://www.wowsims.com/forever/rogue/dps/. Standard library Python only.

## Run it

```bash
S=~/.claude/skills/wow-forever-tools/scripts/forever_sim.py
python3 $S setup                 # once, and again to pick up a new wowsims release (skips if current)
python3 $S analyze               # Armory pull + ~55 sims + re-sims of the leaders: about 3 minutes
```

Run `analyze` with `run_in_background` and wait for it to finish; progress goes to stderr, the report to
stdout and to `~/.cache/forever-sim/last_report.md`.

- `--offline` reuses the last Armory pull (`~/.cache/forever-sim/character.json`).
- `--character-file ~/.config/forever-sim/manual-character.json` sims gear typed in by hand, for when the
  Armory is unreachable or they want to test gear they do not have yet. That file is the Armory trim's shape:
  `items` = `[{slot: "MAIN_HAND", id: 13368, enchant: 803}, ...]`, `talents` = `[{talentId, rank}]`.
- `--weapon "Item Name + Enchant Name"` adds a weapon for one run. Permanent bag weapons go in
  `bag_weapons` in `~/.config/forever-sim/config.toml`; the Armory only sees equipped items, so ask them
  whether their bags changed when the weapon answer matters.
- `--iterations` (screen, default 2000) and `--final-iterations` (leaders, default 10000).

## Review a real fight ("check my last fight")

```bash
python3 $S fight            # the last fight of 8s+ in the newest WoWCombatLog*.txt
python3 $S fight --list     # recent fights with an index; then --fight -3 etc.
python3 $S fight --raid     # raids: compare with the raid-buffed sim
python3 $S fight --boss rend  # the last fight against a boss or target by name
```

It reads `D:\Battle.net\World of Warcraft\_forever_\Logs` (`log_dir` in config.toml overrides), finds their rogue
by name, splits fights at 6s without their damage, and prints: their DPS against a sim of the same length with and
without raid buffs, uptimes of Garrote / Rupture / Hemorrhage / Death Mark / Slice and Dice against the sim's,
Ghostly Strike -> Garrote follow-ups, time with nothing cast, and casts and damage share per ability.

- No log means `/combatlog` was not on: it must be typed in game after every login.
- Lead with the one or two biggest gaps against the sim (usually Garrote uptime or idle time) and what to do about
  them, not the whole table. A dungeon pull is compared with the no-raid-buff sim; a short pull (<45s) favours
  Mutilate/Combat over this build anyway, so say so rather than blaming their play.
- `combatlog.py` was written before any real WoW Forever log existed. On the first real log, check its numbers
  against their meter (Details) once: total damage and DPS should match closely. If lines are reported as not
  understood, or numbers are off, fix the parser (likely the Advanced Combat Logging block in `damage_amount`).
- The talents come from the log (Death Mark casts -> Subtlety Death Mark, Mutilate -> Asn Muti; `--build` overrides),
  because the Armory shows whichever spec they logged out in, often their Sub PvP spec (16/6/29). The raid group has
  another rogue: never call `combatlog.read_fights(path, None)` in ad-hoc code, pass `cfg["character"]`.
- A new log starts at every login: for an earlier session use `--log-dir` on a folder holding a symlink to that log.
- A fight you didn't record (someone else uploaded it): `scripts/wcl_log.py <warcraftlogs link>` rebuilds the log from
  the upload, then `fight --log-dir ~/.cache/forever-sim/wcl-logs` (exact damage and casts; failed casts are missing).

## Live coach during a fight ("start the coach", "coach me tonight")

A terminal program, separate from the game: it only reads the combat log the game writes and never touches the game.
Run it in its own window (WezTerm/WSL) before the pull, with `/combatlog` on (the AutoCombatLog addon does that):

```bash
python3 scripts/coach.py                 # follows the newest WoWCombatLog*.txt, switches when the game starts a new file
python3 scripts/coach.py --replay LOG --speed 8 --start 13:03 --until 13:12 [--flush 5] [--plain]   # test on a recorded log
```

It shows the top one or two things to do in big colour-coded text (red = now, orange = ending, yellow = ready, cyan =
soon), with a status line of live DPS against the sim ceiling (cached in `~/.cache/forever-sim/coach_ceiling.json`,
computed once in the background, ~940 for Subtlety Death Mark) and uptimes, and a 3-line recap between pulls.
Alerts: SLICE AND DICE DOWN / ENDS (warns at 4s), RUPTURE and GARROTE DOWN / ENDS (4s; on bosses or after 12s of a
pull), DEATH MARK READY (10s cooldown, red once 3s late, DEATH MARK IN 3S ahead of it), CAPPING ENERGY (within 10 of
the cap), LOW HP under 35%, YOU ARE DEAD. Needs Advanced Combat Logging (combo points and energy come from it).
The log is flushed in bursts: "log delay ~Ns" is the age of the newest line, timers run on each aura's own event time,
and alerts that rest on a line that may not have arrived yet get a "?". Ctrl-C quits. `--plain` prints one text line
per change instead (also used automatically when stdout is not a terminal).

## Trends across nights ("how am I doing", "my trends", PvP)

`scripts/fight_history.py` keeps every boss pull (ENCOUNTER_START..END, their damage merged over the pull, compared
with a same-length sim on the build their casts show, raid buffs only for raid groups) and every PvP fight (exchanges
with hostile players, flag 0x40 on a `Player-` guid; ends after 12 s quiet; kills = enemy died within 15 s of their
damage, killing blows from PARTY_KILL; opener = their first ability; defensives = Evasion/Vanish/Sprint/Prep), by
night and by battleground. Data: `~/.cache/forever-sim/fights/history.json`; report: `.../fights/report.md`.
Timer `forever-fights.timer` (user unit on this PC, hourly) reads only new or grown logs, so the report is current;
read report.md first, run `fight_history.py` for fresh data, `--rebuild` after changing the parser.
- Compare nights, not single pulls: % of sim median, idle, Garrote/Rupture/SnD, Vanish per pull, deaths. More than
  100% of sim means cleave targets or a fight buff (Power Overwhelming on Well of Sorrow), not perfect play.
- PvP has no sim: trends are kills/deaths, how often they opens from stealth, CC used (Cheap Shot, Kidney, Kick, Blind,
  Gouge), and whether a defensive was used in fights they died in.

## Raid report card ("grade the raid", "tier list", "report card")

The step-by-step workflow is its own skill, `/raid-report` (`skills/raid-report/SKILL.md`, symlinked to
`~/.claude/skills/raid-report`). The notes below are the background.

`raidreport/raid_report.py` turns a raid night's log into an S to D tier page: every raider's Armory model on
their race backdrop under item-quality banners, a "how to read these grades" note per role, a card per player and
a "what killed us" chart. It finds the newest log with ENCOUNTER events (or `--log`), works out class, role and spec
from casts (tank = tank spells and top-2 damage taken; healer = more healing than damage), scores everyone (formula in
the script's docstring), drafts text, and writes `~/.cache/forever-sim/raids/<date>/site/` plus `notes.draft.json`.
- Workflow: run it, read the draft, write `raidreport/nights/<date>.json` with context the log cannot see (who led,
  assignments, first night on a boss) and honest edits, rerun with `--notes`, screenshot (headless Chromium in
  `~/.cache/ms-playwright/chromium_headless_shell-*/`, serve the folder on 127.0.0.1), then publish the site folder
  with the artifact tool. Republishing a shared page needs `shared_live` and `artifact_title`.
- Be honest, as they asked: everyone gets a fix list, including the S. Check every claim against the data before
  publishing (earlier drafts had wrong "most of anyone" claims). Tank grades carry *, healer grades †: the log has no
  threat, assignments or positioning. A tier is a rating of one log, never of the person.
- Buffs: COMBATANT_INFO at each pull lists consumables and item buffs (ids in CONSUMABLES; add new ones after checking
  wowhead.com/forever/spell=<id>), class and world buffs come from aura events (RAID_BUFFS). Shown in a grid and card
  bullets, never in the grade.
- Damage to friendly units (Well of Sorrow's Power Overwhelming) is never damage; it is reported as damage put onto
  the raid. Example notes: `raidreport/nights/example.json`.

## Config

`~/.config/forever-sim/config.toml`: `region`, `character` ("First Last": Forever has no realms), and
`bag_weapons`. No API keys are needed: without them `fetch` reads the public Armory page
(`worldofwarcraft.blizzard.com/en-us/forever/us/armory/character/first-last`), which embeds gear, enchants and
talents as `characterProfileInitialState`; `--page` forces that path. Optionally, `~/.config/forever-sim/battlenet.env` holds `BLIZZARD_CLIENT_ID` / `BLIZZARD_CLIENT_SECRET`
(chmod 600) from a client at https://develop.battle.net/access/clients. Never print or echo the secret. If it
is missing, have them write it themselves:
`! printf 'BLIZZARD_CLIENT_ID=%s\nBLIZZARD_CLIENT_SECRET=%s\n' '<id>' '<secret>' > ~/.config/forever-sim/battlenet.env && chmod 600 ~/.config/forever-sim/battlenet.env`

The Armory shows a character only after it logs out (and refreshes at each logout), so after a gear change they
should log out once before a pull. A 404 can also mean Account Settings -> Privacy -> Community Sites and Apps
is off.

## Reading the report

- Lead with the answer: the top build and weapon pair, and how far it is ahead of their current setup (and of the
  build they asked about). Rows marked ¹ are 2000-iteration screens: within ~2% of each other is a tie.
- Stat prices (+1% hit etc.) say what to chase next. Hit past the 8% soft cap is worth much less.
- Fixed assumptions, worth saying when they matter: a 3-minute single-target fight against a level 63 raid boss,
  full raid buffs (Kings, Might, MotW, Fort, Windfury, Battle Shout, LotP), Mongoose / Juju Might / Major
  Frenzy Potion consumables, Instant Poison main hand and Deadly off hand, the site's default rotation. Leveling,
  dungeons without a raid or PvP will rank differently.
- The sim is "Phase 1 - Alpha" and changes often. If a result looks wrong, re-run `setup` and check
  https://www.wowsims.com/forever/rogue/dps/ by hand.

## How it works (for fixing it)

- `setup` takes the latest GitHub release of wowsims/forever, checks `wowsimcli_linux_amd64.zip` against
  `checksums.txt`, and fetches the matching tag's `ui/specs/rogue/dps/presets.ts`, default APL,
  `ui/sim/talents/trees/rogue.json`, `sim/siml/names.json` and `assets/database/db.json` into
  `~/.cache/forever-sim/<tag>/` (`current` links to it).
- The Armory call mirrors wowsims' own worker (`workers/armory`): client-credentials token, then
  `/profile/wow/character/<first>-<last>` and its `/equipment` and `/specializations` in the
  `profile-forever-<region>` namespace. Blizzard's talent id is the tree file's `definitionId`.
- Preset builds are read from `presets.ts` (`makePresetBuild`), so new presets show up without code changes.
- Each sim's `.siml` stays in `~/.cache/forever-sim/runs/<time>/`; `wowsimcli sim --infile x.siml` re-runs one.

## Blizzard item changes WoWSims lacks (item_patches)

When Blizzard changes items before WoWSims ships the numbers (e.g. the 2026-12-14 buff to 376 Onyxia, Barrow
Deeps and Hyjal items), `scripts/item_patches.json` carries the new values and every sim uses them:
`forever_sim.Data` writes them over db.json, and `run_sim` sims a changed armor piece as itself plus the stat
difference in bonus stats, and a weapon with new damage or speed as a stand-in id carrying the new numbers. The sim
ignores a request database entry for an id it already has, and ties procs to the real id, so a proc weapon also gets
`real - stand-in` on its old numbers (same seed) added back. Add a change list with
`scripts/item_patches.py parse <saved.html> --source <url>`; Wowhead 403s curl and hides the per-boss tabs from page
text, so save the HTML with headless Chromium (the playwright-core under the Playwright MCP's node_modules, pointed
at `~/.cache/ms-playwright/chromium_headless_shell-*`). `item_patches.py check` says how many WoWSims still lacks;
delete entries once a release has them. Then rerun `cheatsheet/raid_lists.py` (the per-raid lists),
`loot_scan.py --all --build ...` + `cheatsheet/game_post.py` per build (the whole-game lists), and the page.

## Gear Gauge weights (loot answers in game)

`python3 $S weights --mh "<main hand + enchant>" --oh "<off hand + enchant>"` sims the build (default Subtlety Death
Mark, 3 minutes, raid buffs) on their gear with each stat raised and writes DPS per point into Gear Gauge's
`SimWeights.lua` in the game's AddOns folder (repo: ~/code/wow-forever-addons, addon folder ForeverDpsCompare).
They then `/reload`s; tooltips say "simmed", and loot rolls or items linked in raid chat get an instant "+X DPS" line.
Re-run after gear changes, a new sim release, or a talent change (`--build "Asn Muti"` etc.). Takes ~3 minutes.

## Loot watch and the cheat sheet page

`scripts/loot_scan.py --all [--build ...]` ranks every live-phase rogue item (item level 55+, `phase` in config.toml)
and armor-set combinations on their gear; `--new` sims only items new since `~/.cache/forever-sim/loot/seen.json` for
every build in `[loot_builds]` and appends `loot/history.json`. The page is built by `cheatsheet/build_page.py`
(tabs Subtlety / Combat Venom / Mutilate) into `cheatsheet/sub-cheatsheet.html`.

The daily job is `forever-loot.timer` (07:40/19:40, a systemd user timer in `systemd/`) running
`scripts/loot_watch.sh` (setup, fetch --page, loot_scan --new, rebuild the page). Set `FOREVER_PAGE_OUT` to write the
page somewhere a web server serves it.
