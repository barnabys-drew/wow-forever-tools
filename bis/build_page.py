"""Builds the raid BIS page from bis_sim.py's lists: ~/.cache/forever-sim/bis/site/index.html (publish that folder).

    python3 bis/build_page.py
"""
from __future__ import annotations

import html
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "cheatsheet"))
sys.path.insert(0, str(HERE.parent / "scripts"))
sys.path.insert(0, str(HERE))
import item_cards  # noqa: E402
import loot_scan  # noqa: E402
import sources  # noqa: E402

BIS = Path.home() / ".cache/forever-sim/bis"
# Link back to the guild hub page; its URL is kept out of the repo, in BIS/home-url.txt.
HOME_URL = (BIS / "home-url.txt").read_text().strip() if (BIS / "home-url.txt").exists() else ""
HOME_LINK = f'<a class="home" href="{html.escape(HOME_URL)}">&larr; Guild home</a>\n' if HOME_URL else ""
OUT = BIS / "site" / "index.html"
COLOR = {"Warrior": "#c69b6d", "Paladin": "#f48cba", "Hunter": "#aad372", "Rogue": "#fff468", "Priest": "#f2f2f2",
         "Shaman": "#2b8cff", "Mage": "#3fc7eb", "Warlock": "#8788ee", "Druid": "#ff7c0a"}
SHORT = {"Subtlety Death Mark": "Subtlety"}
WEIGHT_NAME = {"strength": "Strength", "agility": "Agility", "intellect": "Intellect", "spell_damage": "Spell damage",
               "arcane_damage": "Arcane damage", "fire_damage": "Fire damage", "frost_damage": "Frost damage",
               "nature_damage": "Nature damage", "shadow_damage": "Shadow damage", "spirit": "Spirit",
               "attack_power": "Attack power", "ranged_attack_power": "Ranged AP", "feral_attack_power": "Feral AP",
               "hit_rating": "Hit rating", "crit_rating": "Crit rating", "haste_rating": "Haste rating", "mp5": "Mp5"}
ORDER = ["Warrior", "Paladin", "Hunter", "Rogue", "Shaman", "Druid", "Mage", "Warlock", "Priest"]

db_full = json.loads((Path.home() / ".cache/forever-sim/current/db.json").read_text())
src = sources.load()
cards: dict[int, dict] = {}


def where(iid: int) -> str:
    s = src.get(iid)
    if s:
        return f"{s['boss']}, {s['raid']}" + (f" (token: {s['token']})" if s.get("token") else "")
    it = item_cards.db.get(iid)
    return loot_scan.source_text(it, db_full) if it else ""


def boss_of(iid: int) -> list[str] | None:
    s = src.get(iid)
    return [s["raid"], s["boss"]] if s else None


def spec_doc(path: Path) -> dict:
    d = json.loads(path.read_text())
    slots = []
    for s in d["slots"]:
        if not s.get("id"):
            continue
        cards[s["id"]] = item_cards.card(s["id"])
        alts = []
        for a in s["alts"][:3]:
            cards[a["id"]] = item_cards.card(a["id"])
            alts.append({"id": a["id"], "loss": a["loss"], "src": where(a["id"]), "boss": boss_of(a["id"])})
        slots.append({"slot": item_cards.SL.get(s["slot"], s["slot"]), "key": s["slot"], "id": s["id"],
                      "src": where(s["id"]), "boss": boss_of(s["id"]), "start": s.get("start") == s["id"],
                      "alts": alts})
    hum = d.get("humanoid") or None
    picked = {}
    if hum:
        for grp in hum.get("adopted", []) + hum.get("swaps", []):
            for r in grp["rows"]:
                for iid in (r.get("from"), r.get("to")):
                    if iid:
                        cards[iid] = item_cards.card(iid)
        for grp in hum.get("adopted", []):
            for r in grp["rows"]:
                picked[r["slot"]] = grp.get("what") or "its bonus"
    for row in slots:
        row["hum"] = picked.get(row["key"])
    w = sorted(((WEIGHT_NAME.get(k, k), v) for k, v in d["weights"].items() if v > 0.01), key=lambda x: -x[1])
    trink = trinket_doc(path, d)
    return {"key": path.stem, "cls": d["class"], "spec": SHORT.get(d["spec"], d["spec"]), "color": COLOR[d["class"]],
            "from": d["from"], "start": d["start_dps"], "bis": d["bis_dps"], "weights": w[:8],
            "setups": d.get("setups"), "hum": hum, "converged": d.get("converged", True), "slots": slots,
            "release": d["release"], "date": d["date"], "sims": d["sims"], "trink": trink}


def trinket_doc(path: Path, d: dict) -> dict | None:
    """trinkets.py's study for this spec, only if it was run on the trinkets this list now wears."""
    tp = path.with_name("trinkets-" + path.name)
    if not tp.exists():
        return None
    t = json.loads(tp.read_text())
    worn = {s["id"] for s in d["slots"] if s["slot"].startswith("TRINKET")}
    if set(t["bis_pair"]) != worn:
        return None
    singles = [x for x in t["singles"] if x["dps"] > -15][:10]
    pairs = {}
    for k, v in t["pairs"].items():
        best = v["pairs"][0]
        pairs[k] = {"bis": v["bis"], "best": best[:2], "dps": best[2]}
    flagged = [x for x in t["singles"][:25] if x["model"] not in ("modelled", "stats only")]
    for x in singles + flagged:
        cards[x["id"]] = item_cards.card(x["id"])
    for v in pairs.values():
        for i in v["best"]:
            cards[i] = item_cards.card(i)
    return {"base": t["base"], "iter": t["iterations"], "singles": [{"id": x["id"], "dps": x["dps"], "model": x["model"]}
            for x in singles], "pairs": pairs, "flagged": [{"id": x["id"], "model": x["model"]} for x in flagged]}


specs = [spec_doc(p) for p in sorted(BIS.glob("*.json")) if p.name != "sources.json" and not p.name.startswith("trinkets-")]
specs.sort(key=lambda s: (ORDER.index(s["cls"]), s["spec"]))
if not specs:
    sys.exit("no lists in ~/.cache/forever-sim/bis: run bis_sim.py first")
release = max(s["release"] for s in specs)
dates = sorted({s["date"] for s in specs})
data = json.dumps({"specs": specs, "cards": cards}, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
search = ("Best-in-slot gear lists for each damage spec in a WoW Forever raid, found by simulating every item each "
          "class can wear. Pick a class and spec to see the item for every slot, where it drops and the next best "
          "choices, or switch to the boss view to see who wants each drop. A dark loot table with class colours.")

page = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Raid BIS lists</title>
<meta name="claude:search" content="{html.escape(search)}">
<link rel="preconnect" href="https://fonts.googleapis.com">
<link href="https://fonts.googleapis.com/css2?family=Marcellus&family=Inter:wght@400;600&display=swap" rel="stylesheet">
<style>
:root{{color-scheme:dark;--bg:#111317;--panel:#1a1d23;--line:#2c313a;--ink:#ece4d6;--dim:#9a9ea7;--cc:#3fc7eb;
--rare:#4a9dff;--epic:#b56cf2;--leg:#ff8000}}
:root[data-theme=light],:root[data-theme=dark]{{color-scheme:dark}}
*{{box-sizing:border-box;min-width:0}}
html{{background:var(--bg)}}
body{{margin:0;background:var(--bg);color:var(--ink);font:16px/1.55 Inter,system-ui,sans-serif;overflow-x:clip}}
.band{{padding:clamp(22px,3.5vw,48px) max(5vw,16px);max-width:1240px;margin:0 auto}}
h1,h2,h3{{font-family:Marcellus,Georgia,serif;font-weight:400;line-height:1.05;margin:0;text-wrap:balance}}
h1{{font-size:clamp(34px,5vw,52px)}}
h2{{font-size:clamp(26px,3.4vw,38px)}}
h3{{font-size:21px;margin:0 0 10px}}
.lede{{max-width:70ch;margin:12px 0 0}}
.home{{display:inline-flex;align-items:center;min-height:44px;color:var(--dim);text-decoration:none;font-size:15px;margin-bottom:6px}}.home:hover,.home:focus-visible{{color:var(--ink);text-decoration:underline}}
.meta{{color:var(--dim);font-size:14px;margin-top:8px}}
nav{{display:flex;flex-wrap:wrap;gap:8px;margin-top:22px}}
nav button{{font:inherit;font-size:15px;min-height:44px;padding:0 14px;border-radius:8px;border:1px solid var(--line);
 background:var(--panel);color:var(--ink);cursor:pointer;display:flex;align-items:center;gap:8px}}
nav button i{{width:10px;height:10px;border-radius:50%;background:var(--c)}}
nav button[aria-pressed=true]{{background:var(--c);color:#111;border-color:var(--c)}}
nav button[aria-pressed=true] i{{background:#111}}
nav button:focus-visible,a:focus-visible{{outline:2px solid var(--cc);outline-offset:2px}}
nav .boss{{--c:#ece4d6}}
#view{{border-top:6px solid var(--cc);background:linear-gradient(180deg,color-mix(in srgb,var(--cc) 10%,var(--bg)) 0,var(--bg) 340px)}}
.head{{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:16px 32px;align-items:end}}
.head h2 span{{color:var(--cc)}}
.big{{font-family:Marcellus,Georgia,serif;font-size:clamp(40px,6vw,64px);line-height:1;color:var(--cc)}}
.big small{{font:600 15px Inter,sans-serif;color:var(--dim);margin-left:6px}}
.gain{{color:var(--dim);font-size:15px;margin-top:6px;text-align:right}}
.gain b{{color:var(--ink)}}
.grid{{display:grid;grid-template-columns:minmax(0,1fr) 300px;gap:28px;margin-top:26px}}
@media(max-width:900px){{.grid{{grid-template-columns:minmax(0,1fr)}}.head{{grid-template-columns:minmax(0,1fr)}}.gain{{text-align:left}}}}
table{{width:100%;border-collapse:collapse}}
th{{text-align:left;font-weight:600;font-size:14px;color:var(--dim);padding:8px 10px;border-bottom:1px solid var(--line)}}
td{{padding:10px;border-bottom:1px solid var(--line);vertical-align:top}}
td.sl{{color:var(--dim);font-size:14px;white-space:nowrap}}
.src{{display:block;color:var(--dim);font-size:13.5px}}
a.itm{{text-decoration:none;font-weight:600}}
a.itm:hover{{text-decoration:underline}}
.q3{{color:var(--rare)}}.q4{{color:var(--epic)}}.q5{{color:var(--leg)}}
.alts a.itm{{font-weight:400;font-size:14.5px}}
.alt{{display:block;margin-bottom:4px}}
.loss{{font-size:13.5px;color:var(--dim);font-variant-numeric:tabular-nums;margin-left:4px}}
.loss.up{{color:var(--cc)}}
.num{{text-align:right;white-space:nowrap;color:var(--dim)}}.num.up{{color:var(--cc)}}
h3.sub{{margin:28px 0 4px;font-family:Marcellus,serif;font-weight:400;font-size:20px}}
.have{{font-size:13px;color:var(--dim);margin-left:6px}}
.src.hum{{color:var(--cc)}}
aside{{display:flex;flex-direction:column;gap:24px}}
.panel{{background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:16px}}
.bar{{display:grid;grid-template-columns:110px minmax(0,1fr) 44px;gap:8px;align-items:center;font-size:14px;margin:6px 0}}
.bar div{{height:10px;border-radius:5px;background:var(--line)}}
.bar div i{{display:block;height:100%;border-radius:5px;background:var(--cc)}}
.bar span:last-child{{text-align:right;font-variant-numeric:tabular-nums;color:var(--dim)}}
.note{{font-size:14px;color:var(--dim);margin:8px 0 0}}
.chips{{display:flex;flex-wrap:wrap;gap:6px}}
.chip{{font-size:13px;padding:2px 8px;border-radius:999px;border:1px solid var(--c);color:var(--c);white-space:nowrap}}
.chip.alt2{{border-style:dashed;opacity:.8}}
.raid{{margin-top:28px}}
.raid h3{{color:var(--ink)}}
.how{{border-top:1px solid var(--line)}}
.how ol{{padding-left:20px;max-width:75ch}}
.how li{{margin-bottom:6px}}
.tip{{position:fixed;z-index:9;max-width:320px;background:#0b0d10;border:1px solid #4a505c;border-radius:6px;padding:10px 12px;
 font-size:14px;line-height:1.4;pointer-events:none;box-shadow:0 6px 24px #000a}}
.tip .tn{{font-weight:600;font-size:15px}}.tip .ti{{color:#ffd100}}.tip .tk{{display:flex;justify-content:space-between;gap:12px}}
.tip .tg{{color:#1eff00}}.tip .tf{{color:var(--dim);font-size:13px;margin-top:6px}}
@media(max-width:600px){{table{{font-size:14px}}.stack thead{{display:none}}.stack tr{{display:grid;padding-block:10px;border-bottom:1px solid var(--line)}}
 .stack td{{display:flow-root;border:0;padding:3px 0;padding-inline-start:6.5em}}
 .stack td::before{{content:attr(data-l);float:inline-start;width:6em;margin-inline-start:-6.5em;color:var(--dim);font-size:13px}}
 .stack td:empty{{display:none}}.bar{{grid-template-columns:96px minmax(0,1fr) 44px}}}}
@media(prefers-reduced-motion:no-preference){{nav button{{transition:background .15s}}}}
</style>
</head>
<body>
<header class="band">
{HOME_LINK}<h1>Raid BIS lists</h1>
<p class="lede">Best in slot for every damage spec in the raid, worked out by simming every item each class can wear,
one slot at a time, until nothing beats the set. Not copied from anyone's preset list.</p>
<p class="meta">WoWSims Forever {html.escape(release)}, content phase 1 (Hyjal Summit, Barrow Deeps, Onyxia, dungeons,
crafted, rep). 180-second fight against a level 63 boss with full raid buffs. Simmed {html.escape(dates[-1])}.</p>
<nav id="nav" aria-label="Spec"></nav>
</header>
<main id="view"><div class="band" id="body"></div></main>
<section class="band how">
<h2>How these lists were made</h2>
<ol>
<li>Each spec starts from a raider's real Armory gear, on the spec's preset talents, rotation and consumables.</li>
<li>Stat weights come from one sim per stat. They only pick which items to sim; every item in a list was simmed.</li>
<li>For each slot, the best items by weight, every item with a proc or on-use effect near the top, and (for melee
and hunters) every weapon the class can hold are simmed in place of what is worn. The winner stays, then the next
slot. Rings and trinkets fill two slots with two different items. Two-handers are weighed against main hand plus
off hand. Each set's pieces, weapons included, are tried together in every combination, so set bonuses count.</li>
<li>Passes repeat until one changes nothing. "Next best" numbers are each alternative simmed in place of the BIS
item with everything else BIS: the DPS you give up.</li>
</ol>
<p class="note">The boss has no creature type, so slayer bonuses ("+AP against Undead") count for nothing in the main list. Gear
with bonuses against Humanoids is searched again on a humanoid boss: a change that costs no more than about 0.3% on
other bosses joins the list (the bonus breaks the tie), and the rest are listed as swaps for humanoid bosses only.
Healers and tanks are not listed: the sim cannot score how much healing a raid needs or how well a tank survives.
Differences under about 1.5 DPS are sim noise, so those alternatives read "about even": either item is fine.</p>
</section>
<script id="data" type="application/json">{data}</script>
<script>
{{
const D=JSON.parse(document.getElementById('data').textContent),S=D.specs,C=D.cards;
const esc=s=>String(s??'').replace(/[&<>"']/g,c=>({{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}})[c]);
const WH=id=>`https://www.wowhead.com/forever/item=${{id}}`;
const QC={{3:'q3',4:'q4',5:'q5'}};
const itm=id=>{{const c=C[id]||{{n:id,q:3}};return `<a class="itm ${{QC[c.q]||''}}" data-id="${{id}}" href="${{WH(id)}}">${{esc(c.n)}}</a>`}};
const nav=document.getElementById('nav'),body=document.getElementById('body'),view=document.getElementById('view');
nav.innerHTML=S.map(s=>`<button id="b-${{s.key}}" style="--c:${{s.color}}" aria-pressed="false"><i></i>${{esc(s.spec)}} ${{esc(s.cls)}}</button>`).join('')
 +`<button id="b-boss" class="boss" aria-pressed="false">By boss</button>`;
function specHtml(s){{
 const pct=((s.bis/s.start-1)*100).toFixed(0);
 const rows=s.slots.map(r=>`<tr><td class="sl">${{esc(r.slot)}}</td><td>${{itm(r.id)}}${{r.start?'<span class="have">already worn</span>':''}}${{r.hum?`<span class="src hum">Picked for the humanoid bonus (${{esc(r.hum)}}): even on other bosses, more on humanoids</span>`:''}}<span class="src">${{esc(r.src)}}</span></td>
  <td class="alts">${{r.alts.map(a=>`<span class="alt">${{itm(a.id)}}<span class="loss${{a.loss>=1.5?' up':''}}">${{Math.abs(a.loss)<1.5?'about even':(a.loss>0?'+':'')+a.loss.toFixed(1)}}</span><span class="src">${{esc(a.src)}}</span></span>`).join('')}}</td></tr>`).join('');
 const max=Math.max(...s.weights.map(w=>w[1]));
 const bars=s.weights.map(([n,v])=>`<div class="bar"><span>${{esc(n)}}</span><div><i style="width:${{(v/max*100).toFixed(0)}}%"></i></div><span>${{v.toFixed(2)}}</span></div>`).join('');
 let setup='';
 if(s.setups){{const t=s.setups.two_hand,o=s.setups.one_hand,win=t>o?'A two-hander':'Main hand and off hand';
  setup=`<div class="panel"><h3>Weapons</h3><p class="note" style="margin:0">${{win}} wins: ${{Math.max(t,o).toFixed(0)}} against ${{Math.min(t,o).toFixed(0)}} DPS for the best ${{t>o?'one-hand setup':'two-hander'}}, measured mid-search.</p></div>`}}
 return `<div class="head"><div><h2><span>${{esc(s.spec)}}</span> ${{esc(s.cls)}}</h2>
  <p class="meta">Started from ${{esc(s.from)}}'s gear. ${{s.sims.toLocaleString()}} sims.${{s.converged?'':' Search stopped at its pass limit before settling: a rerun may still shift a slot.'}}</p></div>
  <div><div class="big">${{s.bis.toFixed(0)}}<small>DPS in BIS</small></div><div class="gain">${{esc(s.from)}}'s gear today: <b>${{s.start.toFixed(0)}}</b> (BIS is +${{pct}}%)</div></div></div>
  <div class="grid"><div><table class="stack"><thead><tr><th>Slot</th><th>Best in slot</th><th>Next best (DPS given up)</th></tr></thead><tbody>${{rows}}</tbody></table>${{trinkHtml(s)}}</div>
  <aside><div class="panel"><h3>Stat weights</h3>${{bars}}<p class="note">DPS per point of each stat in this BIS set.</p></div>${{setup}}${{humHtml(s)}}</aside></div>`;
}}
function trinkHtml(s){{
 const t=s.trink;if(!t)return '';
 const bis=new Set(s.slots.filter(r=>r.key.startsWith('TRINKET')).map(r=>r.id));
 const lab={{'120s':'2-minute fight','180s':'3-minute fight','300s':'5-minute fight','180s humanoid':'3-minute humanoid boss'}};
 const one=t.singles.map(x=>`<tr><td>${{itm(x.id)}}${{x.model==='modelled'||x.model==='stats only'?'':`<span class="src">Sim: ${{esc(x.model.toLowerCase())}}</span>`}}</td><td class="num${{x.dps>=1.5?' up':''}}">${{Math.abs(x.dps)<1.5?'about even':(x.dps>0?'+':'')+x.dps.toFixed(1)}}</td></tr>`).join('');
 const two=Object.entries(t.pairs).map(([k,v])=>{{const g=v.dps-v.bis;return `<tr><td class="sl">${{esc(lab[k]||k)}}</td><td>${{itm(v.best[0])}} + ${{itm(v.best[1])}}</td><td class="num${{g>=1.5?' up':''}}">${{g>=1.5?'+'+g.toFixed(1):(v.best.every(i=>bis.has(i))?'the BIS pair':'about even')}}</td></tr>`}}).join('');
 return `<h3 class="sub">Trinkets, every one tested</h3><p class="note">Each trinket beside the other BIS trinket (${{t.iter.toLocaleString()}} iterations each); DPS against the BIS pair.</p>
  <table class="stack"><thead><tr><th>Trinket</th><th>DPS</th></tr></thead><tbody>${{one}}</tbody></table>
  <p class="note">Best pair from the top dozen, by fight length:</p><table class="stack"><thead><tr><th>Fight</th><th>Pair</th><th>Against BIS pair</th></tr></thead><tbody>${{two}}</tbody></table>`;
}}
function humHtml(s){{
 const h=s.hum;if(!h)return '';
 const grp=g=>g.rows.map(r=>`${{r.from?itm(r.from):'nothing'}} &rarr; ${{r.to?itm(r.to):'nothing'}}`).join('<br>');
 const ad=(h.adopted||[]).map(g=>`<p class="note">In the list: ${{g.what?esc(g.what)+': ':''}}${{grp(g)}}<br>+${{g.humanoid_gain.toFixed(0)}} on humanoids, ${{g.typeless_cost>0?'-'+g.typeless_cost.toFixed(1):'+'+(-g.typeless_cost).toFixed(1)}} elsewhere (noise).</p>`).join('');
 const sw=(h.swaps||[]).map(g=>`<p class="note">${{grp(g)}}<br>+${{g.humanoid_gain.toFixed(0)}} on humanoids, costs ${{g.typeless_cost.toFixed(0)}} on other bosses.</p>`).join('');
 return `<div class="panel"><h3>Humanoid bosses</h3><p class="note" style="margin:0">Some gear adds attack power or spell damage against Humanoids. This set does <b>${{h.bis_dps.toFixed(0)}}</b> DPS on a humanoid boss${{(h.swaps||[]).length?`, <b>${{h.swap_dps.toFixed(0)}}</b> with every swap below`:''}}.</p>${{ad}}${{sw?'<p class="note"><b>Swap in for humanoid bosses only:</b></p>'+sw:''}}</div>`;
}}
function bossHtml(){{
 const by={{}};
 for(const s of S)for(const r of s.slots){{
  const add=(id,b,kind)=>{{if(!b)return;const k=b.join('|');(by[k]??={{raid:b[0],boss:b[1],items:{{}}}});(by[k].items[id]??=[]).push({{s,kind}})}};
  add(r.id,r.boss,'bis');for(const a of r.alts)if(a.loss>-1.5*Math.max(1,s.bis/1000))add(a.id,a.boss,'near');}}
 const raids={{}};for(const v of Object.values(by))(raids[v.raid]??=[]).push(v);
 return `<h2>Who wants each drop</h2><p class="lede">Every raid drop that is best in slot for a spec (solid), or within about 1.5 DPS of it (dashed). Tier pieces sit under the boss that drops their token.</p>`
  +Object.entries(raids).map(([raid,bs])=>`<div class="raid"><h3>${{esc(raid)}}</h3><table class="stack"><thead><tr><th>Boss</th><th>Item</th><th>Specs</th></tr></thead><tbody>`
  +bs.flatMap(b=>Object.entries(b.items).map(([id,w])=>`<tr><td class="sl">${{esc(b.boss)}}</td><td>${{itm(id)}}</td><td><div class="chips">${{w.sort((x,y)=>(x.kind>y.kind)-(x.kind<y.kind)).map(x=>`<span class="chip${{x.kind==='near'?' alt2':''}}" style="--c:${{x.s.color}}">${{esc(x.s.spec)}} ${{esc(x.s.cls)}}</span>`).join('')}}</div></td></tr>`)).join('')
  +`</tbody></table></div>`).join('');
}}
function show(key){{
 const s=S.find(x=>x.key===key);
 if(!s&&key!=='boss')key=S[0].key;
 nav.querySelectorAll('button').forEach(b=>b.setAttribute('aria-pressed',b.id==='b-'+key?'true':'false'));
 const cur=S.find(x=>x.key===key);
 view.style.setProperty('--cc',cur?cur.color:'#ece4d6');
 body.innerHTML=cur?specHtml(cur):bossHtml();
 if(location.hash.slice(1)!==key)history.replaceState(null,'','#'+key);
 try{{localStorage.setItem('bis-view',key)}}catch(e){{}}
}}
nav.addEventListener('click',e=>{{const b=e.target.closest('button');if(b)show(b.id.slice(2))}});
addEventListener('hashchange',()=>show(location.hash.slice(1)));
const tipEl=document.createElement('div');tipEl.className='tip';tipEl.setAttribute('role','tooltip');tipEl.hidden=true;document.body.appendChild(tipEl);
function tipHtml(id){{const c=C[id];if(!c)return '';const L=[];
 L.push(`<div class="tn ${{QC[c.q]||''}}">${{esc(c.n)}}</div>`);
 if(c.il)L.push(`<div class="ti">Item Level ${{c.il}}</div>`);
 if(c.k.length)L.push(`<div class="tk"><span>${{esc(c.k[0])}}</span><span>${{esc(c.k[1]||'')}}</span></div>`);
 if(c.w)L.push(`<div class="tk"><span>${{c.w[0]}} - ${{c.w[1]}} Damage</span><span>Speed ${{c.w[2].toFixed(2)}}</span></div><div>(${{c.w[3].toFixed(1)}} damage per second)</div>`);
 c.st.forEach(([t,g])=>L.push(`<div class="${{g?'tg':''}}">${{esc(g&&!t.startsWith('Equip')?'Equip: '+t:t)}}</div>`));
 c.fx.forEach(t=>L.push(`<div class="tg">${{esc(t)}}</div>`));
 L.push(`<div class="tf">Click to open on Wowhead</div>`);return L.join('');}}
function placeTip(x,y){{const r=tipEl.getBoundingClientRect(),m=12;let l=x+16,t=y+16;
 if(l+r.width>innerWidth-m)l=Math.max(m,x-r.width-16);if(t+r.height>innerHeight-m)t=Math.max(m,innerHeight-r.height-m);
 tipEl.style.left=l+'px';tipEl.style.top=t+'px';}}
function showTip(a,x,y){{tipEl.innerHTML=tipHtml(a.dataset.id);tipEl.hidden=false;placeTip(x,y);}}
document.addEventListener('mouseover',e=>{{const a=e.target.closest&&e.target.closest('a.itm');if(a)showTip(a,e.clientX,e.clientY);}});
document.addEventListener('mousemove',e=>{{if(!tipEl.hidden&&e.target.closest&&e.target.closest('a.itm'))placeTip(e.clientX,e.clientY);}});
document.addEventListener('mouseout',e=>{{const a=e.target.closest&&e.target.closest('a.itm');if(a&&!a.contains(e.relatedTarget))tipEl.hidden=true;}});
document.addEventListener('focusin',e=>{{const a=e.target.closest&&e.target.closest('a.itm');if(a){{const r=a.getBoundingClientRect();showTip(a,r.left,r.bottom);}}}});
document.addEventListener('focusout',e=>{{if(e.target.closest&&e.target.closest('a.itm'))tipEl.hidden=true;}});
document.addEventListener('keydown',e=>{{if(e.key==='Escape')tipEl.hidden=true;}});
let start=location.hash.slice(1);
if(!start){{try{{start=localStorage.getItem('bis-view')||''}}catch(e){{start=''}}}}
show(start);
}}
</script>
</body>
</html>
"""
OUT.parent.mkdir(parents=True, exist_ok=True)
OUT.write_text(page)
print(f"{OUT}: {len(specs)} specs, {len(cards)} item cards, {len(page) // 1024} KB")
