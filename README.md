# wow-forever-tools

Analysis tools for World of Warcraft: Forever, built around the game's combat log and the open-source
[WoWSims](https://github.com/wowsims) simulator. Forever blocks addons from reading combat events in game, so all the
analysis happens outside the game, on the log file the client writes.

What it does:

- **Raid report card.** Reads one raid night's combat log and grades every raider S to D against *their own* ceiling:
  each damage dealer's DPS is compared with a WoWSims run of their own spec, in their own gear (pulled from the public
  Armory), for the same length of fight. Healers are graded on time spent casting and overhealing. Grades blend that
  parse with survival (early deaths, avoidable damage) and preparation (flask, elixir, food), plus credit for helping
  the raid (dispels, interrupts, battle res). The output is a static site: an index of every night, a tier board
  with each raider's 3D Armory render, a card per player with what went well and what to fix, and a "full parse"
  dialog per raider (score arithmetic, every pull, ability breakdown, DPS-over-time graph, death recap, per-spec
  rotation checklist, trends across nights).
- **Gear and build sims.** Pulls a character's equipped gear and talents and sims every preset rogue build on every
  legal weapon pair, prices stat upgrades, and scans the whole item database for upgrades as new content unlocks.
- **Fight review and live coach.** Compares a single fight with a same-length sim, keeps a history of every boss pull
  and PvP fight, and a live mode follows the log during a raid and shows the next ability to press.
- **Addons.** Small in-game helpers: automatic combat logging, faster auto loot, and an offline bank viewer.

It runs as a set of [Claude Code](https://claude.com/claude-code) skills (`SKILL.md` and `skills/raid-report/SKILL.md`
are the operating manuals the agent follows), but every script is a plain Python CLI.

| Part | What it does | Entry point |
|---|---|---|
| Sim | Pulls gear and talents from the public Armory page and sims every preset build and weapon pair with wowsimcli | `scripts/forever_sim.py analyze` |
| Fight review | One fight from the combat log against a same-length sim (build read from the log's casts) | `scripts/forever_sim.py fight` |
| Fight history | Every boss pull and PvP fight across nights, with trends; hourly user timer `forever-fights.timer` | `scripts/fight_history.py` |
| Loot watch | Sims new and existing items, every weapon included, and rebuilds the cheat sheet | `scripts/loot_scan.py`, `scripts/loot_watch.sh`, `cheatsheet/build_page.py` |
| Raid report card | One raid night -> S to D tier page with every raider's Armory model, per-role grading notes | `raidreport/raid_report.py` |
| Raid BIS lists | Our own best-in-slot set for every damage spec in the raid, found by simming every wearable item slot by slot (sets and weapon setups included), with each slot's next-best items and a who-wants-each-drop view | `bis/bis_sim.py`, `bis/build_page.py` |

Config lives outside the repo in `~/.config/forever-sim/` (character name, log folder, optional webhook in
`notify.env`); caches, sims and generated pages in `~/.cache/forever-sim/`.

## Raid report card

```bash
python3 raidreport/raid_report.py                       # newest log with boss encounters
python3 raidreport/raid_report.py --log PATH --notes raidreport/nights/example.json
```

Output: `~/.cache/forever-sim/raids/<date>/site/` (publish that folder as an artifact) and `notes.draft.json`, the
generated text in notes format. Copy it to `raidreport/nights/<date>.json`, add context the log can't see (raid
leader, assignments, first night), adjust text, rebuild. Notes keys: `title`, `intro`, `facts`, `how_lead`,
`role_text`, `killers`, `lessons`, and per player `tier`, `spec`, `role_label`, `verdict`, `verdict_append`,
`numbers`, `good`, `fix`.

The page also has a buffs and consumables grid: how many real pulls each raider started with a flask, elixir, food,
extras, and each class or world buff. Consumables come from the COMBATANT_INFO snapshot the log writes at every pull
(it lists consumables and item buffs, not class buffs). Class and world buffs are traced from their aura events.
Buffs are shown and get card bullets (no flask, wrong elixir for the class), but they don't change grades.

### Nights you didn't record: rebuilding a log from Warcraft Logs

```bash
python3 raidreport/raid_report.py --from-wcl https://forever.warcraftlogs.com/reports/CODE   # grade someone's upload
python3 scripts/wcl_log.py CODE                       # just write the log (for the fight review, fight history)
python3 scripts/wcl_log.py CODE --check REAL_LOG      # compare with a real log of the same night, per raider
```

**The design choice: convert at the boundary.** The raid report, the fight review, the fight history and the coach
all read `WoWCombatLog*.txt` files, so teaching each one a second input would mean four parsers and four sets of
bugs. Instead `scripts/wcl_log.py` turns a Warcraft Logs report back into a combat log in the Forever client's own
line format, Advanced Combat Logging block included. Every reader works on it unchanged. Checking the converter is
then just a diff: rebuild a night that also has a real log and compare.

```
forever.warcraftlogs.com API (read-only)                         wcl_log.py                         unchanged readers
  report: fights, actors, abilities  ──►  events, paged 10,000 at a time  ──►  WoWCombatLog-...-wcl-CODE.txt  ──►  raid_report.py
                                          cached in ~/.cache/forever-sim/wcl-logs/                               forever_sim.py fight
                                                                                                                  fight_history.py
```

How the pieces map:

| Warcraft Logs | Combat log | What has to be right |
|---|---|---|
| `damage` (ability 1 = melee, 75 = auto shot, `tick`) | `SWING_` / `RANGE_` / `SPELL_` / `SPELL_PERIODIC_DAMAGE`, `_MISSED` for misses | The game's amount **includes overkill** (Warcraft Logs stops at the target's last hit point). `hitType` gives crit, glancing, crushing, block, partial resist, and the miss kind. |
| `damage` from Thorns, Retribution Aura... | `DAMAGE_SHIELD` | Warcraft Logs records reactive damage as ordinary damage. |
| `damage` from Blessing of Sacrifice | `DAMAGE_SPLIT` | This is shared damage, not damage dealt. Counting it would put damage onto the raid that nobody did. |
| `heal` | `SPELL_HEAL` / `SPELL_PERIODIC_HEAL` | The game's amount is effective healing plus overhealing, with the overhealing as its own field. |
| `cast` | `SPELL_CAST_SUCCESS` | Warcraft Logs' own melee "casts" are dropped (the game writes none). The advanced block carries power type, power, max and cost, which mana tracking reads. |
| `apply`/`remove`/`refresh` `buff`/`debuff`(`stack`) | `SPELL_AURA_*`, `BUFF`/`DEBUFF`, stacks | Uptimes and the buffs grid. |
| `dispel`, `interrupt`, `death`, `resurrect`, `summon`, `resourcechange`, `extraattacks` | the matching `SPELL_*` / `UNIT_DIED` events | Cleansing and utility credit, death recaps, battle resurrections, pet owners. |
| `combatantinfo` | `COMBATANT_INFO` | Consumables at each pull: flasks, elixirs, food. |
| `encounterstart` / `encounterend` | `ENCOUNTER_START` / `ENCOUNTER_END` | Pull boundaries, kill or wipe, raid size. |

The rest is filled in so the readers' assumptions hold:
- **Advanced block.** It goes on the unit Warcraft Logs recorded it on (`resourceActor`).
- **GUIDs.** Built from game ids: `Player-0-<id>` and `Creature-0-0-0-0-<npc>-<instance>`.
- **Unit flags.** Raid, party, pet and hostile are set from each fight's friendly players and the actors' pet owners.
- **Times.** Written in local time, like the game writes them.

**What an upload doesn't have, and what we do about it.**
- **Buffs cast between pulls.** Warcraft Logs keeps only in-fight events, so the rebuff after a wipe is gone. A buff
  that comes off without ever having gone on must have been cast between fights. The converter puts it back on at
  the first quiet moment after that buff's last event.
  - Tested against a real log, this matches 93% of pull-start buffs.
  - Putting it back on just before the fight where it comes off matched 82%.
- **Raiders who leave early.** If someone swaps out after the first boss, their buffs never come off in the uploader's
  log, so the rule above can't fire. For raiders who left before the last boss pull, a buff most of its usual
  holders had at a pull (Blessing of Might is only counted among the raiders who get Might) is assumed up for that
  one pull.
  - This matches the leaver's own log.
  - Applied to everyone, it made 9 other buffs wrong, so it is limited to leavers.
- **Never in an upload:** failed casts ("Out of range", "Not enough energy"), world buffs that never drop, absorb-shield
  events, real positions and realm ids. Nothing here grades on them.

**Grading only the pulls you were in.** Building a night with a mid-raid swap showed that preparation and early deaths
were divided by every pull of the night. A raider who left after one boss was "missing food" on seven pulls they
weren't in. Both now count only the pulls with a `COMBATANT_INFO` line for that raider. This applies to real logs
too.

**How it was checked.** A night with both a real log and an upload (`--check`) came out like this:
- Damage, healing, casts and damage taken were identical for every raider.
- With the same sim ceilings, grades agreed within 1 point. One raider sitting on a tier line flipped tier.

**Cost and access.** The API is read-only, with client credentials from `wcl.py save` (never printed). One report is a
few dozen API points out of 1,000 an hour. The events are cached, so rebuilds are free. Uploading is only done with
Warcraft Logs' own uploader; nothing here writes to Warcraft Logs.

Requires `ffmpeg` (render cropping) and Python 3.11+.

## Live coach

`python3 scripts/coach.py` follows the combat log while you raid and shows the next thing to do (Slice and Dice,
Rupture, Death Mark, energy) in big text, with live DPS against the sim ceiling. `--replay LOG --speed 8` tests it on
a recorded log. See SKILL.md.

## Timers (systemd user units)

`systemd/` holds the units: `forever-fights` (hourly fight history, on the PC that has the WoW logs) and
`forever-loot` (loot watch at 07:40/19:40; runs on one machine only, never two). Install with
`cp systemd/* ~/.config/systemd/user/ && systemctl --user daemon-reload && systemctl --user enable --now forever-fights.timer`.

## Also here

- `addons/`: in-game addons. `AutoCombatLog` switches combat logging on at every login, which every tool here
  needs. `FastLoot` loots instantly (`/fastloot` toggles it). `BankView` saves your bank each visit so `/bank` shows it anywhere. Copy a folder into `_forever_\Interface\AddOns\`. Forever blocks addons from
  reading the combat log event stream, so nothing in-game can do the analysis; it all happens here, on the log file.
- `config.example.toml`: copy to `~/.config/forever-sim/config.toml` and set `character`.
- `experiments/`: one-off questions answered with the sim, kept so they can be rerun after a patch
  (`death_mark_pooling.py`: is holding Death Mark for energy worth it? No).

- `skills/raid-report/`: the `/raid-report` Claude skill. Install with
  `ln -s ~/.claude/skills/wow-forever-tools/skills/raid-report ~/.claude/skills/raid-report`.

## Privacy

Character names in this repository are made up (`Jane Doe`, `Example Rogue`). `tools/check_personal_data.py` runs in
CI and fails on emails and home-directory paths; locally it also reads a gitignored denylist.

## License

MIT, see `LICENSE`.
