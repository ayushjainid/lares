"""First run: a one-minute animated walkthrough of Lares, and welcome cards for areas with no data yet.

The tour is plain HTML and CSS animation with a little script for Next/Back and arrow keys. With script off
it's a row of slides you swipe through; with "reduce motion" on, nothing moves. All mock data is invented.
"""

from __future__ import annotations

from dataclasses import dataclass
from html import escape as E

from . import ui
from .config import Settings

COOKIE = "lares_welcomed"


@dataclass
class Empty:
    area: str
    text: str
    link: str
    action: str


def empty_areas(settings: Settings) -> list[Empty]:
    """Areas with nothing in them yet, each with the one step that fills it."""
    out = []
    try:
        from .finance.ledger import Ledger

        has_money = settings.ledger_path.exists() and bool(Ledger.load(settings.ledger_path).transactions)
    except Exception:  # noqa: BLE001 - a broken ledger shows on Setup, not here
        has_money = True
    if not has_money:
        out.append(Empty("Money", "Drop a bank or card statement (CSV or PDF) and your local model books it.",
                         "/setup", "Add a statement"))
    if not (settings.journal_dir.exists() and any(settings.journal_dir.glob("*.md"))):
        out.append(Empty("Journal", "Two lines a day is enough. Mood and themes are worked out on this Mac.",
                         "/journal", "Write the first entry"))
    if not settings.health_db_path.exists():
        out.append(Empty("Health", "Log a workout in plain words, or connect your workout app on Setup.",
                         "/log", "Log a workout"))
    if not settings.people_path.exists():
        out.append(Empty("People", "Add the people you want to keep in touch with, or import a contacts file.",
                         "/setup", "Add people"))
    return out


def welcome_cards(items: list[Empty], first_visit: bool) -> str:
    tour = ("<section class='card welcome'><div><h2>New here? Take the one-minute tour</h2>"
            "<p class=muted>See how Today, Log, Money, Ask and Journal fit together.</p></div>"
            "<a class='btn primary' href=/welcome>Start the tour</a></section>") if first_visit else ""
    if not items:
        return tour
    cards = "".join(
        f"<li>{ui.tile(i.area, 20)}<div class=grow><b>{E(i.area)}</b><p class=muted>{E(i.text)}</p></div>"
        f"<a class=btn href='{E(i.link)}'>{E(i.action)}</a></li>" for i in items)
    return (tour + "<section class='card welcome-list'><h2>Get started</h2>"
            f"<ul class='plain wlist'>{cards}</ul></section>")


SLIDES = (
    ("today", "Today", "Your day in one place",
     "A short brief each morning, what needs you, and a calm look back in the evening. Mac problems stay in "
     "their own strip, out of your way."),
    ("log", "Log", "Say it, it's logged",
     "Type it the way you'd say it. Lares turns it into a card; nothing is saved until you tap Save, and you "
     "can undo for 15 minutes."),
    ("money", "Money", "Money that books itself",
     "Drop a statement and your local model files it. Hover any chart to trace the numbers; ask why something "
     "changed."),
    ("ask", "Ask", "Ask anything about your life",
     "Ask runs on the model on this Mac. Every answer shows where it came from. Your journal never leaves."),
    ("journal", "Journal", "Look back, gently",
     "Two lines a day, a Sunday review with up to three goals, and a monthly recap told as a short story."),
)


def _art(key: str) -> str:
    """Small animated mock screens drawn with HTML and CSS (invented data)."""
    if key == "today":
        return ("<div class='art art-today' aria-hidden=true><div class=ln><i class=dot></i></div>"
                "<div class='c c1'><b>Good morning.</b><span>Two things need you, then the day is yours.</span></div>"
                "<div class='c c2'><span class=tag style='--a:var(--money)'></span>Approve split · $21</div>"
                "<div class='c c3'><span class=tag style='--a:var(--journal)'></span>6-day journal streak</div></div>")
    if key == "log":
        return ("<div class='art art-log' aria-hidden=true><div class=field><span class=typed>lunch $18, split with Sam"
                "</span></div><div class='c card-pop'><b>$18.00 on lunch, split equally with Sam</b>"
                "<span>Sam owes $9.00</span><em>Save</em></div></div>")
    if key == "money":
        return ("<div class='art art-money' aria-hidden=true><svg viewBox='0 0 300 120' role=presentation>"
                "<path class=area d='M0 100 L40 92 L80 95 L120 78 L160 70 L200 74 L240 52 L300 40 L300 120 L0 120Z'/>"
                "<path class=line d='M0 100 L40 92 L80 95 L120 78 L160 70 L200 74 L240 52 L300 40'/>"
                "<line class=cursor x1=200 x2=200 y1=0 y2=120 /><circle class=pt cx=200 cy=74 r=5 /></svg>"
                "<div class=tip>Oct · $48,210</div></div>")
    if key == "ask":
        return ("<div class='art art-ask' aria-hidden=true><div class='b me'>How much did I spend on dining in November?"
                "</div><div class='b ai'>$412 across 14 meals, about $30 less than October."
                "<small>From: ledger · November</small></div></div>")
    return ("<div class='art art-journal' aria-hidden=true><div class=week>"
            + "".join(f"<i style='--h:{h}%;--d:{n * 0.12:.2f}s'></i>" for n, h in enumerate((40, 65, 55, 80, 70, 90, 75)))
            + "</div><div class='c'><b>Next week</b><span>✓ Two runs</span><span>Guitar 3×</span></div></div>")


def tour_page() -> str:
    slides = "".join(
        f"<section class='slide a-{ui.area_key(area) if area in ('Money', 'Journal') else 'other'}' id=s{i} "
        f"aria-roledescription=slide aria-label='{i + 1} of {len(SLIDES)}: {E(title)}'>"
        f"{_art(key)}<div class=copy><p class=eyebrow>{i + 1} of {len(SLIDES)} · {E(area)}</p>"
        f"<h2>{E(title)}</h2><p>{E(text)}</p></div></section>"
        for i, (key, area, title, text) in enumerate(SLIDES))
    dots = "".join(f"<a href=#s{i} aria-label='Slide {i + 1}'></a>" for i in range(len(SLIDES)))
    return ("<main class=tour aria-roledescription=carousel aria-label='Lares tour'>"
            f"<div class=track id=track tabindex=0>{slides}</div>"
            f"<nav class=tournav><button type=button id=prev class=quiet>Back</button><div class=dots>{dots}</div>"
            "<button type=button id=next class=primary>Next</button>"
            "<a id=finish class='btn primary' href='/welcome/done' hidden>Start using Lares</a></nav>"
            "<p class=skip><a href='/welcome/done'>Skip the tour</a></p>"
            "<script src='/static/tour.js' defer></script></main>")


TOUR_JS = r"""(function(){
var t=document.getElementById('track');if(!t)return;var s=t.querySelectorAll('.slide'),i=0;
var prev=document.getElementById('prev'),next=document.getElementById('next'),fin=document.getElementById('finish'),
dots=document.querySelectorAll('.dots a');
function show(n){i=Math.max(0,Math.min(s.length-1,n));t.scrollTo({left:s[i].offsetLeft-t.offsetLeft,behavior:
matchMedia('(prefers-reduced-motion: reduce)').matches?'auto':'smooth'});
s.forEach(function(x,k){x.classList.toggle('on',k===i);x.setAttribute('aria-hidden',k===i?'false':'true');});
dots.forEach(function(d,k){d.setAttribute('aria-current',k===i?'step':'false');});
prev.disabled=i===0;var last=i===s.length-1;next.hidden=last;fin.hidden=!last;}
prev.addEventListener('click',function(){show(i-1);});next.addEventListener('click',function(){show(i+1);});
dots.forEach(function(d,k){d.addEventListener('click',function(e){e.preventDefault();show(k);});});
t.addEventListener('keydown',function(e){if(e.key==='ArrowRight'){show(i+1);e.preventDefault();}
if(e.key==='ArrowLeft'){show(i-1);e.preventDefault();}});
var timer;t.addEventListener('scroll',function(){clearTimeout(timer);timer=setTimeout(function(){
var w=t.clientWidth,n=Math.round(t.scrollLeft/w);if(n!==i){i=n;show(n);}},120);});
show(0);})();
"""
