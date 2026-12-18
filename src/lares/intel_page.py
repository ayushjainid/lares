"""Pages and Today panels for the intelligence layer: Log, brief, noticed, goals, trips, review, recap, me."""

from __future__ import annotations

from html import escape as E
from urllib.parse import quote

from . import ui
from .brief import Brief
from .insights import Insight
from .me import Group
from .quicklog import ACTIVITIES, HOW, Draft
from .reviews import Section, TripCard


def _csrf(csrf: str) -> str:
    return f"<input type=hidden name=csrf value='{E(csrf)}'>"


def _flash(msg: str) -> str:
    return f"<div class=flash role=status>{E(msg)}</div>" if msg else ""


# ---- Say it, it's logged ------------------------------------------------------------------------

EXAMPLES = ("lunch $18, split with Sam", "ran 5k in 28 min", "guitar 20 min", "coffee with Priya",
            "felt drained today", "when does my passport expire?")


def log_page(csrf: str, msg: str = "", voice: bool = False) -> str:
    ex = "".join(f"<li>{E(x)}</li>" for x in EXAMPLES)
    mic = ("<button type=button id=qlmic class=quiet aria-pressed=false title='Hold to talk; transcribed on this Mac'>"
           f"{ui.icon('mic', 18) if 'mic' in ui.PATHS else ''}Speak</button>") if voice else ""
    return ("<main class='prose qlog'><h1>Say it, it's logged</h1>"
            "<p class=lede>Write it the way you'd say it. Lares turns it into a card; nothing is saved until you "
            "tap Save.</p>" + _flash(msg) +
            "<form method=post action=/log class='card qlform'>" + _csrf(csrf) +
            "<label class=sr for=jtext>What happened?</label>"
            "<textarea id=jtext name=text rows=3 maxlength=2000 required placeholder='lunch $18, split with Sam'>"
            "</textarea><div class=qrow>" + mic +
            "<span class=grow></span><button type=submit class=primary>Make a card</button></div></form>"
            f"<section class='card quiet'><h3>Try</h3><ul class=plain>{ex}</ul>"
            "<p class=muted>Read by code and your local model on this Mac. Splits are recorded here; adding them "
            "to Splitwise stays your step.</p></section>"
            "<script src='/static/qlog.js' defer></script></main>")


def _select(name: str, options: list[str], current: str, label: str, blank: str = "") -> str:
    def nice(o: str) -> str:
        return o.split(":", 1)[-1].replace(":", " · ").replace("_", " ")

    opts = ([f"<option value=''>{E(blank)}</option>"] if blank else []) + [
        f"<option value='{E(o)}'{' selected' if o == current else ''}>{E(nice(o))}</option>" for o in options]
    return f"<label>{E(label)} <select name={name}>{''.join(opts)}</select></label>"


def draft_page(d: Draft, csrf: str, cats: list[str], accounts: list[str], friends: list[str], people: list[str],
               chat_url: str) -> str:
    f = d.fields
    inputs = ""
    if d.kind in ("expense", "split"):
        inputs += (f"<label>Amount ($) <input name=amount inputmode=decimal value='{E(f.get('amount', ''))}'></label>"
                   f"<label>What <input name=what maxlength=60 value='{E(f.get('what', ''))}'></label>"
                   + _select("category", cats, f.get("category", ""), "Category", "Uncategorized (review later)")
                   + _select("account", accounts, f.get("account", ""), "Paid from"))
        if d.kind == "split":
            inputs += _select("friend", friends, f.get("friend", ""), "Split with", "Pick a friend")
    elif d.kind == "workout":
        inputs += (_select("activity", list(ACTIVITIES), f.get("activity", ""), "Activity")
                   + f"<label>Minutes <input name=minutes inputmode=numeric value='{E(str(f.get('minutes') or ''))}'></label>"
                   f"<label>Distance (km) <input name=distance_km inputmode=decimal "
                   f"value='{E(str(f.get('distance_km') or ''))}'></label>")
    elif d.kind == "practice":
        inputs += (f"<label>Hobby <input name=hobby maxlength=30 value='{E(f.get('hobby', ''))}'></label>"
                   f"<label>Minutes <input name=minutes inputmode=numeric value='{E(str(f.get('minutes') or ''))}'></label>")
    elif d.kind == "interaction":
        inputs += (_select("person", people, f.get("person", ""), "Who", "Pick someone")
                   + _select("how", list(HOW), f.get("how", ""), "How"))
    elif d.kind == "mood":
        inputs += "".join(f"<label>{k.capitalize()} (1-5) <input name={k} inputmode=numeric "
                          f"value='{E(str(f.get(k) or ''))}'></label>" for k in ("mood", "energy"))
    if d.kind == "question":
        return ("<main class='prose qlog'><h1>That's a question</h1>"
                f"<section class=card><p>{E(d.text)}</p>"
                f"<a class='btn primary' href='{E(chat_url)}#q={quote(d.text)}'>Ask it</a></section></main>")
    via = {"rule": "read by Lares rules", "model": "read by your local model", "fallback": "best guess"}[d.via]
    problems = "".join(f"<li>{E(p)}</li>" for p in d.problems)
    kinds = "".join(f"<button name=kind value={k} class=quiet>{k}</button>" for k in
                    ("expense", "workout", "practice", "mood", "journal", "note") if k != d.kind)
    return ("<main class='prose qlog'><h1>Check and save</h1>"
            f"<section class='card qcard'><p class=muted>“{E(d.text)}” · {E(via)}</p>"
            f"<h2>{E(d.summary)}</h2>"
            + (f"<ul class='plain warn'>{problems}</ul>" if problems else "")
            + f"<form method=post action=/log/save class=qfields>{_csrf(csrf)}<input type=hidden name=id value='{E(d.id)}'>"
            f"<div class=qgrid>{inputs}</div><div class=qrow><button type=submit class=primary>Save</button>"
            "<a class=btn href=/log>Start again</a></div></form>"
            f"<form method=post action=/log/retype class=retype>{_csrf(csrf)}<input type=hidden name=id value='{E(d.id)}'>"
            f"<span class=muted>Not right? Save it as </span>{kinds}</form></section></main>")


# ---- Today panels -------------------------------------------------------------------------------

def brief_block(b: Brief | None, writing: bool = False) -> str:
    if b is None:
        return ""
    lines = "".join(f"<p>{E(s)}</p>" for s in b.sentences)
    srcs = "".join(f"<li><a href='{E(f.link)}'>{E(f.text)}</a></li>" if f.link else f"<li>{E(f.text)}</li>"
                   for f in b.facts[:10])
    who = "Written by your local model from these facts" if b.via == "model" else "From these facts"
    note = " · a fuller version is being written" if writing else ""
    changed = "".join(f"<li><a href='{E(f.link)}'>{E(f.text)}</a></li>" if f.link else f"<li>{E(f.text)}</li>"
                      for f in getattr(b, "changes", [])[:5])
    changed = f"<div class=changed><h3>What changed</h3><ul class=plain>{changed}</ul></div>" if changed else ""
    return (f"<section class='card brief'>{changed}<div class=btext>{lines}</div>"
            f"<details><summary>{who}{note}</summary><ul class=plain>{srcs}</ul></details></section>")


def goals_panel(goals: list[dict], csrf: str) -> str:
    if not goals:
        return ("<section class='card panel'><h2>This week's goals</h2>"
                "<p class=muted>Pick up to three in the Sunday review.</p>"
                "<a href=/review/week>Plan the week</a></section>")
    def row(g: dict) -> str:
        done = g["done"] or g.get("auto")
        prog = g.get("progress", "")
        note = (f"<span class='gprog{' auto' if g.get('auto') else ''}{' missed' if g.get('missed') else ''}'>"
                + ("✓ met by your data · " if g.get("auto") and not g["done"] else "") + f"{E(prog)}</span>"
                if prog else "")
        return (f"<li><form method=post action=/goals/toggle>{_csrf(csrf)}<input type=hidden name=id value='{E(g['id'])}'>"
                f"<button class='gtick{' on' if done else ''}' aria-pressed={'true' if g['done'] else 'false'} "
                f"aria-label='Mark {E(g['text'])} {'not done' if g['done'] else 'done'}'>{'✓' if done else ''}</button>"
                f"<span class=gtext><span{' class=done' if done else ''}>{E(g['text'])}</span>{note}</span></form></li>")
    rows = "".join(row(g) for g in goals)
    return (f"<section class='card panel wgoals'><h2>This week's goals</h2><ul class=plain>{rows}</ul>"
            "<p class='small more'><a href=/experiments>Try an experiment</a></p></section>")


def experiments_panel(items: list) -> str:
    if not items:
        return ""
    rows = "".join(
        f"<li><strong>{E(x.title)}</strong><span class=muted> · watching {E(r['label'])} · "
        + (f"starts {E(x.start)}" if r["status"] == "planned" else f"day {r['day']} of {r['days']}")
        + "</span>" + (f"<p class=small>{E(r['text'])}</p>" if r.get("before") is not None else "") + "</li>"
        for x, r in items)
    return (f"<section class='card panel'><h2>Experiment</h2><ul class='plain xlist'>{rows}</ul>"
            "<p class='small more'><a href=/experiments>Details</a></p></section>")


def experiments_page(items: list, csrf: str, msg: str = "") -> str:
    from .experiments import METRICS, WEEKS

    opts = "".join(f"<option value='{k}'>{E(v[0].capitalize())}</option>" for k, v in METRICS.items())
    wk = "".join(f"<option value={w}{' selected' if w == 3 else ''}>{w} weeks</option>" for w in WEEKS)
    form = (f"<section class='card panel'><h2>Try something for a few weeks</h2><form method=post class=xform>"
            f"{_csrf(csrf)}<label>What you'll try<input type=text name=title maxlength=80 required "
            "placeholder='No phone after 10pm'></label>"
            f"<label>Number to watch<select name=metric>{opts}</select></label>"
            f"<label>For<select name=weeks>{wk}</select></label>"
            "<button class='btn primary'>Start</button></form><p class='small muted'>Lares compares your weekly "
            "average during the experiment with the same number of weeks just before it. It shows what changed in "
            "your own weeks, not what caused it.</p></section>")
    cards = "".join(
        f"<section class='card panel'><h2>{E(x.title)}</h2><p class=muted>Watching {E(r['label'])} · "
        f"{E(x.start)} for {x.weeks} weeks · {E(r['status'])}</p><p>{E(r['text'])}</p>"
        + (f"<form method=post>{_csrf(csrf)}<input type=hidden name=do value=stop><input type=hidden name=id "
           f"value='{E(x.id)}'><button class='btn sm quiet'>Stop early</button></form>" if r["status"] != "done"
           else "") + "</section>"
        for x, r in items)
    flash = f"<p class=flash>{E(msg)}</p>" if msg else ""
    return f"<main class='prose experiments'>{flash}<h1>Experiments</h1>{form}{cards}</main>"


def noticed_panel(items: list[Insight], csrf: str, limit: int = 2, chat_url: str = "") -> str:
    if not items:
        return ""
    cards = "".join(_insight(i, csrf, chat_url) for i in items[:limit])
    more = f"<a href=/noticed>All {len(items)} things noticed</a>" if len(items) > limit else ""
    return f"<section class='card panel noticed'><h2>I noticed</h2>{cards}{more}</section>"


def _insight(i: Insight, csrf: str, chat_url: str = "") -> str:
    from .ui import spark

    ask = spark(chat_url, f"Lares noticed: {i.title}. Why: {i.why} {i.detail} What could I do about it?", i.title)
    return (f"<article class=insight><p class=ihead><a href='{E(i.link)}'>{E(i.title)}</a>{ask}</p>"
            f"<details><summary>Why am I seeing this?</summary><p class=muted>{E(i.why)} {E(i.detail)} "
            f"Shown for {i.days_left} more day{'s' if i.days_left != 1 else ''}, then it steps aside.</p></details>"
            f"<form method=post action=/noticed/hide>{_csrf(csrf)}<input type=hidden name=id value='{E(i.id)}'>"
            "<button class='quiet small'>Not useful</button></form></article>")


def noticed_page(items: list[Insight], csrf: str, msg: str = "", chat_url: str = "") -> str:
    body = "".join(f"<section class=card>{_insight(i, csrf, chat_url)}</section>" for i in items) or \
        "<p class='card muted'>Nothing stands out right now. That's good news.</p>"
    return ("<main class='prose noticed'><h1>I noticed</h1>"
            "<p class=lede>Links across your life that Lares code found in your own data. They show what goes "
            "together, not what causes what.</p>" + _flash(msg) + body + "</main>")


def trip_cards(cards: list[TripCard]) -> str:
    out = []
    for c in cards:
        rows = []
        if c.packing:
            rows.append(f"<li><a href='{E(c.packing)}'>Packing list</a> (weather-aware)</li>")
        if c.budget:
            rows.append(f"<li>{E(c.budget)}</li>")
        rows += [f"<li>{E(d)}</li>" for d in c.documents]
        rows += [f"<li class=muted>{E(r)}</li>" for r in c.reminders]
        out.append(f"<section class='card trip'><h3>{ui.icon('plane', 18) if 'plane' in ui.PATHS else ''}"
                   f"{E(c.destination)} <span class=muted>{E(c.start)} → {E(c.end)}, {c.days} day(s)</span></h3>"
                   f"<ul class=plain>{''.join(rows)}</ul></section>")
    return f"<section class=sec><h2>Trips coming up</h2>{''.join(out)}</section>" if out else ""


# ---- Sunday review ------------------------------------------------------------------------------

def review_page(sections: list[Section], story: list[str], suggested: list[str], current: list[dict], csrf: str,
                chat_url: str, msg: str = "") -> str:
    secs = "".join(f"<section class=card><h3><a href='{E(s.link)}'>{E(s.area)}</a></h3><ul class=plain>"
                   + "".join(f"<li>{E(f)}</li>" for f in s.facts) + "</ul></section>" for s in sections)
    told = "".join(f"<p>{E(s)}</p>" for s in story)
    vals = [g["text"] for g in current] or suggested
    fields = "".join(f"<label>Goal {i + 1} <input name=goal maxlength=120 value='{E(vals[i] if i < len(vals) else '')}'>"
                     "</label>" for i in range(3))
    q = ("Walk me through my week: money, health, people and journal. Ask me one question at a time, then help me "
         "pick up to three small goals for next week.")
    return ("<main class='prose wreview'><h1>Your week</h1>" + _flash(msg)
            + (f"<section class='card brief'>{told}<p class=small muted>Written by your local model from the facts "
               "below.</p></section>" if told else "")
            + f"<div class=rgrid>{secs}</div>"
            + "<section class=card><h3>Next week: up to three goals</h3>"
            + ("<p class=muted>Suggested by your local model from this week; edit freely.</p>" if suggested and not current
               else "")
            + f"<form method=post action=/review/week class=goalform>{_csrf(csrf)}{fields}"
            "<button type=submit class=primary>Save goals</button></form></section>"
            f"<p><a class=btn href='{E(chat_url)}#q={quote(q)}'>Talk it through in Ask</a></p></main>")


# ---- monthly recap ------------------------------------------------------------------------------

def recap_page(key: str, sections: list[Section], story: list[str], prev: str, nxt: str | None) -> str:
    told = ("".join(f"<p>{E(s)}</p>" for s in story)
            or "<p class=muted>Your local model isn't available; here are the facts.</p>")
    secs = "".join(f"<section class=card><h3><a href='{E(s.link)}'>{E(s.area)}</a></h3><ul class=plain>"
                   + "".join(f"<li>{E(f)}</li>" for f in s.facts) + "</ul></section>" for s in sections)
    nav = (f"<nav class=seg aria-label=Months><a href='/recap?m={E(prev)}'>← {E(prev)}</a>"
           + (f"<a href='/recap?m={E(nxt)}'>{E(nxt)} →</a>" if nxt else "") + "</nav>")
    return (f"<main class='prose recap'><h1>Your {E(key)}</h1>{nav}<section class='card brief story'>{told}</section>"
            f"<div class=rgrid>{secs}</div></main>")


# ---- what Lares knows about me -----------------------------------------------------------------

def me_page(groups: list[Group], csrf: str, msg: str = "") -> str:
    out = []
    for g in groups:
        rows = []
        for ln in g.lines:
            rm = (f"<form method=post action=/me/remove>{_csrf(csrf)}<input type=hidden name=what value='{E(ln.remove)}'>"
                  f"<button class='quiet small' aria-label='Remove {E(ln.text[:40])}'>Remove</button></form>"
                  if ln.remove else "")
            tag = " <span class=pill>local only</span>" if ln.local_only else ""
            rows.append(f"<li><div class=grow>{E(ln.text)}{tag}<p class=meta>{E(ln.source)}</p></div>{rm}</li>")
        body = f"<ul class='plain melist'>{''.join(rows)}</ul>" if rows else f"<p class=muted>{E(g.empty)}</p>"
        out.append(f"<section class=card><h3>{E(g.title)}</h3>{body}</section>")
    return ("<main class='prose me'><h1>What Lares knows about you</h1>"
            "<p class=lede>This is what your local model is told about you. Remove anything that's wrong or that you'd "
            "rather it didn't use. Nothing here is sent anywhere.</p>" + _flash(msg) + "".join(out) + "</main>")


QLOG_JS = r"""(function(){
var b=document.getElementById('qlmic'),ta=document.getElementById('jtext');if(!b||!ta)return;
var ctx,src,proc,chunks=[],rate=16000,stream;
function down(buf,inRate){var r=inRate/rate,n=Math.floor(buf.length/r),o=new Float32Array(n);
for(var i=0;i<n;i++)o[i]=buf[Math.floor(i*r)];return o;}
function wav(samples){var b=new ArrayBuffer(44+samples.length*2),v=new DataView(b);
function s(o,t){for(var i=0;i<t.length;i++)v.setUint8(o+i,t.charCodeAt(i));}
s(0,'RIFF');v.setUint32(4,36+samples.length*2,true);s(8,'WAVE');s(12,'fmt ');v.setUint32(16,16,true);
v.setUint16(20,1,true);v.setUint16(22,1,true);v.setUint32(24,rate,true);v.setUint32(28,rate*2,true);
v.setUint16(32,2,true);v.setUint16(34,16,true);s(36,'data');v.setUint32(40,samples.length*2,true);
for(var i=0;i<samples.length;i++){var x=Math.max(-1,Math.min(1,samples[i]));v.setInt16(44+i*2,x<0?x*0x8000:x*0x7FFF,true);}
return new Blob([v],{type:'audio/wav'});}
async function start(){chunks=[];stream=await navigator.mediaDevices.getUserMedia({audio:true});
ctx=new (window.AudioContext||window.webkitAudioContext)();src=ctx.createMediaStreamSource(stream);
proc=ctx.createScriptProcessor(4096,1,1);proc.onaudioprocess=function(e){chunks.push(down(e.inputBuffer.getChannelData(0),ctx.sampleRate));};
src.connect(proc);proc.connect(ctx.destination);b.setAttribute('aria-pressed','true');b.textContent='Listening… tap to stop';}
async function stop(){proc.disconnect();src.disconnect();stream.getTracks().forEach(function(t){t.stop();});ctx.close();
var len=chunks.reduce(function(a,c){return a+c.length;},0),all=new Float32Array(len),o=0;
chunks.forEach(function(c){all.set(c,o);o+=c.length;});b.textContent='Transcribing…';
var csrf=document.querySelector('input[name=csrf]').value;
var r=await fetch('/log/voice',{method:'POST',headers:{'X-CSRF':csrf},body:wav(all)});
var j=await r.json().catch(function(){return {};});ta.value=(ta.value?ta.value+' ':'')+(j.text||'');
b.setAttribute('aria-pressed','false');b.textContent=j.error?('Speak ('+j.error+')'):'Speak';}
b.addEventListener('click',function(){if(b.getAttribute('aria-pressed')==='true')stop();
else start().catch(function(){b.textContent='Microphone blocked';});});
})();
"""
