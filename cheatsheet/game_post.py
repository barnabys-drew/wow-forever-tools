"""Turns a loot_scan --all report into the page's whole-game data: Alliance-only, raid sources filled in."""
import json, re, sys
from pathlib import Path
ns = {'SRC': json.load(open(Path(__file__).resolve().parent / 'raid_sources.json'))}
TOKEN = {280930: 273930, 280931: 273931}
src = {}
for raid, bosses in ns['SRC'].items():
    for boss, ids in bosses.items():
        for i in ids:
            src[TOKEN.get(i, i)] = f'{boss} ({raid})'
HORDE = re.compile(r"High Warlord|Warlord's|General's|Champion's|Legionnaire's|Blood Guard's|Defiler's|Stone Guard's")
SL = {'MAIN_HAND': 'Main hand', 'OFF_HAND': 'Off hand', 'FINGER_2': 'Ring', 'FINGER_1': 'Ring', 'TRINKET_1': 'Trinket',
      'TRINKET_2': 'Trinket', 'HEAD': 'Head', 'NECK': 'Neck', 'SHOULDER': 'Shoulder', 'BACK': 'Back', 'CHEST': 'Chest',
      'WRIST': 'Wrist', 'HANDS': 'Hands', 'WAIST': 'Waist', 'LEGS': 'Legs', 'FEET': 'Feet', 'RANGED': 'Ranged'}
rep = json.load(open(sys.argv[1]))
rows = []
for r in rep['items']:
    if r['dps'] < 4 or HORDE.search(r['name']):
        continue
    s = src.get(r['id']) or r['source']
    if r['id'] == 1728:
        s = 'World drop'
    elif s == 'PvP reward':
        s = 'PvP vendor (Alliance)'
    elif s == 'source not in the data yet':
        s = 'Source not known yet'
    rows.append([r['id'], SL[r['slot']], r['replaces_id'], s, r['dps']])
best = {}
for s in rep.get('sets', []):
    if HORDE.search(s['set']) or s['dps'] < 4:
        continue
    if s['set'] not in best or s['dps'] > best[s['set']]['dps']:
        best[s['set']] = s
sets = []
for s in sorted(best.values(), key=lambda x: -x['dps']):
    so = src.get(s['add_ids'][0]) or s['source']
    if 'Grimstitch' in s['set']:
        so = 'Raid tier 1 tokens (Hyjal Summit, Onyxia) and crafted patterns'
    sets.append([s['set'], s['pieces'], s['add_ids'], so, s['dps']])
json.dump({'rows': rows[:30], 'sets': sets, 'base': rep['base'], 'build': rep['build'], 'mh': rep['mh'], 'oh': rep['oh']},
          open(sys.argv[2], 'w'))
print(sys.argv[2], len(rows[:30]), 'rows', len(sets), 'sets')
