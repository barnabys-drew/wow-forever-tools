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
