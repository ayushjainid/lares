"""HTML for the Today page: a motivating daytime layout and a calm evening one.

What goes where is decided here, by code, from `lares.today`. Everything shown is escaped; merchant
names and other untrusted strings were already cleaned by the collectors.
"""

from __future__ import annotations

import html
from contextvars import ContextVar
from datetime import date, datetime

from . import today as T
from . import ui
from .config import Settings

E = html.escape


def _ours(link: str | None) -> bool:
    """A link to Lares itself: a path on this address, or the chat app's own address."""
    chat = _CHAT_URL.get()
    return bool(link) and (link.startswith("/") or (bool(chat) and link.startswith(chat)))


def _link_button(item: T.Item) -> str:
    if not _ours(item.link):
        return ""
    label = {"/checkin": "Start check-in", "/reports/health": "See the trend"}.get(item.link, "Open")
    label = "Review" if item.link.endswith("/memories") else label
    return f'<a class=btn href="{E(item.link)}">{label}</a>'


_CHAT_URL: ContextVar[str] = ContextVar("chat_url", default="")


def _ask(item: T.Item) -> str:
    """A link that opens Lares chat with a question about this item (you still press Send)."""
    base = _CHAT_URL.get()
    if not base or item.title.startswith("+"):  # no Ask on "+3 more in Health" rows
        return ""
    facts = f"{item.title}" + (f" ({item.detail})" if item.detail else "")
    return ui.spark(base, f"Lares shows this on Today, under {item.area}: {facts}. Explain it and what I could do.",
                    item.title)


def _area(item_area: str) -> str:
    """The wayfinding sign for an area: its shape and name in its colour."""
    return (f'<span class="area a-{ui.area_key(item_area)}">{ui.mark(item_area, 10)}{E(item_area)}</span>')


def _task(item: T.Item) -> str:
    detail = f"<span>{E(item.detail)}</span>" if item.detail else ""
    return (f'<article class="card task a-{ui.area_key(item.area)}">{ui.tile(item.area, 20)}'
            f'<div class=grow><h3>{E(item.title)}</h3><p class=meta>{_area(item.area)}{detail}</p></div>'
            f"<div class=acts>{_ask(item)}{_link_button(item)}</div></article>")


def _row(item: T.Item) -> str:
    link = f' <a href="{E(item.link)}">Open</a>' if _ours(item.link) else ""
    link += (" " + _ask(item)) if _CHAT_URL.get() else ""  # the spark
    detail = f"<span>{E(item.detail)}</span>" if item.detail else ""
    return (f'<li>{ui.tile(item.area, 17, small=True)}'
            f"<div class=grow><p><b>{E(item.title)}</b></p><p class=meta>{_area(item.area)}{detail}{link}</p></div></li>")


def _list(items: list[T.Item], quiet: bool = False) -> str:
    return f'<ul class="list{" quiet" if quiet else ""}">' + "".join(_row(i) for i in items) + "</ul>"


def _split_system(t: T.Today) -> tuple[list[T.Item], list[T.Item], list[T.Item], list[T.Item]]:
    """(now, week, glance, system): Mac and setup problems leave the life sections and get their own strip."""
    sysi = [i for i in t.items if i.area == "System" and i.section in (T.NOW, T.WEEK)]
    keep = [i for i in t.section(T.NOW) if i.area != "System"]
    week = [i for i in t.section(T.WEEK) if i.area != "System"]
    return keep, week, t.section(T.GLANCE), sorted(sysi, key=lambda i: (i.section != T.NOW, i.rank))


def system_strip(items: list[T.Item]) -> str:
    if not items:
        return ""
    urgent = any(i.section == T.NOW for i in items)
    rows = "".join(f"<li><b>{E(i.title)}</b>" + (f" <span class=muted>· {E(i.detail)}</span>" if i.detail else "")
                   + "</li>" for i in items[:8])
    n = len(items)
    return (f"<details class='sysstrip{' urgent' if urgent else ''}'{' open' if urgent else ''}>"
            f"<summary>{ui.icon('server', 16)}<span>{n} thing{'s' if n != 1 else ''} to fix on the Mac</span>"
            "<a href=/setup>Open Setup</a></summary>"
            f"<ul class=plain>{rows}</ul></details>")


def _week_list(week: list[T.Item], shown: int = 5) -> str:
    items = T.compact(week, 2)
    if len(items) <= shown:
        return _list(items)
    return (_list(items[:shown]) + f"<details class=more><summary>{len(items) - shown} more this week</summary>"
            + _list(items[shown:]) + "</details>")


def _progress(p: T.Progress) -> str:
    if p.dots:
        meter = "<div class=dots aria-hidden=true>" + "".join(
            f"<i{' class=on' if d else ''}></i>" for d in p.dots) + "</div>"
    elif p.pct is not None:
        meter = f'<div class=bar aria-hidden=true><i style="width:{int(p.pct)}%"></i></div>'
    else:
        meter = ""
    note = f"<p class=muted>{E(p.note)}</p>" if p.note else ""
    return (f'<div class="prog a-{ui.area_key(p.area)}"><div class=row><b>{ui.mark(p.area, 10)}{E(p.label)}</b>'
            f"<span class=muted>{E(p.value)}</span></div>{meter}{note}</div>")


def _greet(now: datetime, mode: str) -> str:
    return f"<span class=greet>{ui.greeting(now, mode)}.</span><br>"


def _now_playing(music) -> str:
    """What's playing on Spotify right now, with play/pause and skip. Nothing is stored."""
    if music is None:
        return ""
    state = "Now playing" if music.is_playing else "Paused"
    toggle = ("pause", "Pause") if music.is_playing else ("play", "Play")
    link = (f' <a class=src href="{E(music.url)}" rel="noreferrer noopener" target=_blank>Open in Spotify</a>'
            if music.url else "")
    return ("<div class=nowplaying>"
            f'<p class=np>{ui.icon("music", 16)}<span><b>{state}:</b> {E(music.title)} · {E(music.artist)}</span></p>'
            f'<form method=post action="/music/{toggle[0]}"><input type=hidden name=csrf value="{E(music.csrf)}">'
            f"<button type=submit>{toggle[1]}</button></form>"
            f'<form method=post action="/music/next"><input type=hidden name=csrf value="{E(music.csrf)}">'
            "<button type=submit>Skip</button></form>"
            f"<span class=src>Spotify</span>{link}</div>")


def _momentum_sentence(progress: list[T.Progress], cfg=None) -> str:
    parts = []
    w = next((p for p in progress if p.label == "Workouts" and " of " in p.value), None)
    if w:
        done, target = (int(x) for x in w.value.split(" of "))
        parts.append("one workout from this week's goal" if target - done == 1
                     else "at this week's workout goal" if done >= target
                     else f"{done} of {target} workouts into this week")
    j = next((p for p in progress if p.label == "Journal"), None)
    if j and j.value.endswith("streak") and not j.value.startswith(("0", "1-")):
        parts.append(f"{j.value.split('-')[0]} days into your journal streak")
    if not parts:
        return "Here's what matters today, worked out on your Mac."
    return "You're " + " and ".join(parts) + ". " + ui.say(cfg, "keep_going", "Keep it going.")


def _chips(progress: list[T.Progress], week: list[T.Item]) -> str:
    chips = []
    for p in progress:
        if p.label == "Workouts":
            chips.append(("dumbbell", f"{p.value} workouts" if " of " in p.value else p.value))
        elif p.label == "Journal" and p.value.endswith("streak"):
            chips.append(("book", f"{p.value.replace('streak', 'journal streak')}"))
    trip = next((i for i in week if i.area == "Travel"), None)
    if trip:
        chips.append(("plane", trip.title.replace("Trip to ", "")))
    if not chips:
        return ""
    area = {"dumbbell": "health", "book": "journal", "plane": "other"}
    return "<div class=chips>" + "".join(f"<span class='chip a-{area[n]}'>{ui.icon(n, 16)}{E(t)}</span>"
                                         for n, t in chips[:3]) + "</div>"


def _glance(glance: list[T.Item]) -> str:
    system = [i for i in glance if i.area == "System"]
    other, seen = [], set()
    for i in glance:  # the top line from each area, so one busy area can't push the others off the card
        if i.area != "System" and i.area not in seen:
            seen.add(i.area)
            other.append(i)
    rows = "".join(f"<div><dt>{ui.mark(i.area, 9)}{E(i.area)}</dt><dd>{E(i.title)}</dd></div>" for i in other[:8])
    status = "".join(f"<p>{ui.icon('check', 16)}{E(i.title)}</p>" for i in system[:3])
    return ("<section class='card panel'><h2>At a glance</h2>"
            + (f"<dl class=glance>{rows}</dl>" if rows else "")
            + (f"<div class=status>{status}</div>" if status else "")
            + "<div class=links><a href=\"/reports/finance\">Money review</a><a href=\"/reports/health\">Health review</a>"
              "<a href=\"/reports/lifestyle\">Life review</a></div></section>")


def _day(t: T.Today, progress: list[T.Progress], now: datetime, approvals: list[str], reading: str = "",
         cfg=None, music=None) -> str:
    now_items, week, glance, system = _split_system(t)
    n = len(now_items) + len(approvals)
    if n:
        headline = f"{ui.count_words(n)} need{'s' if n == 1 else ''} you, then the day is yours."
    else:
        headline = "Nothing needs you. The day is yours."
    hero = (f"<section class=hello><h1>{_greet(now, ui.DAY)}{headline}</h1>"
            f"<p class=lede>{E(_momentum_sentence(progress, cfg))}</p>{ui.day_line(now, cfg)}"
            f"{_chips(progress, week)}{_now_playing(music)}</section>")
    needs = ("<section class=sec><div class=sec-head><h2>Needs you</h2>"
             f"<span>{n} item{'s' if n != 1 else ''}</span></div>"
             + "".join(approvals) + "".join(_task(i) for i in now_items)
             + ("" if n else f"<p class='card muted'>{E(ui.say(cfg, 'nothing_needs_you', 'Nothing urgent. Enjoy the day.'))}</p>")
             + "</section>")
    this_week = (f"<section class=sec><h2>This week</h2>{_week_list(week)}</section>" if week else "")
    mom = (f"<section class='card panel'><h2>{E(ui.say(cfg, 'momentum', 'Your momentum'))}</h2>"
           + "".join(_progress(p) for p in progress)
           + "</section>") if progress else ""
    errors = f"<p class=muted>{E('; '.join(t.errors))}</p>" if t.errors else ""
    return (hero + system_strip(system) + f"<div class=cols><div class=main>{needs}{this_week}{errors}</div>"
            f"<aside class=side>{mom}{reading}{_glance(glance)}</aside></div>")


def _is_tonight(i: T.Item) -> bool:
    """In the evening only what truly can't wait stays on top: critical labs, a red check-in, system alerts."""
    return i.section == T.NOW and i.rank <= 3


def _is_coming_up(i: T.Item) -> bool:
    return i.area == "Travel" or "birthday" in i.title or i.link == "/checkin"


def _evening(s: Settings, t: T.Today, day: date, now: datetime, approvals: list[str], music=None) -> str:
    now_items, week, glance, system = _split_system(t)
    tonight = [i for i in now_items if _is_tonight(i)]
    gentle = [i for i in now_items if i.area == "Wellbeing" and not _is_tonight(i) and i.link != "/checkin"]
    coming = [i for i in now_items + week if _is_coming_up(i) and i not in tonight]
    later = [i for i in now_items + week if i not in tonight and i not in gentle and i not in coming]
    n_later = len(later) + len(approvals)
    if tonight:
        headline = f"{ui.count_words(len(tonight))} need{'s' if len(tonight) == 1 else ''} you tonight."
        lede = "Everything else can wait until morning."
    else:
        headline = "You did enough today."
        if not n_later:
            lede = "Nothing is waiting on you, so tonight is for winding down."
        elif n_later <= 3:
            lede = (f"Nothing urgent is waiting. {ui.count_words(n_later)} can wait until morning, "
                    "so tonight is for winding down.")
        else:
            lede = "Nothing urgent is waiting. The rest can wait until morning, so tonight is for winding down."
    prompt = (f"<div class=prompt><div><p>{E(ui.prompt_for(day))}</p><p class=small>Tonight's journal prompt</p></div>"
              '<a class="btn primary" href="/journal">Write two lines</a></div>')
    hero = (f"<section class=hello><h1>{_greet(now, ui.EVENING)}{headline}</h1>"
            f"<p class=lede>{lede}</p>{ui.day_line(now, s.today)}{prompt}{_now_playing(music)}</section>")
    parts = []
    if tonight:
        parts.append("<section class=sec><h2>Needs you tonight</h2>" + "".join(_task(i) for i in tonight) + "</section>")
    done = T.done_today(s, day)
    brief = "".join(f"<li>{ui.icon('check', 20)}<p>{E(a)}" + (f" <span class=muted>· {E(b)}</span>" if b else "")
                    + "</p></li>" for a, b in done)
    parts.append(f"<section class=sec><h2>{E(ui.say(s.today, 'recap', 'Today, in brief'))}</h2>"
                 + (f"<ul class='list quiet'>{brief}</ul>" if brief else
                    f"<p class='card muted'>{E(ui.say(s.today, 'quiet_day', 'A quiet day. That counts too.'))}</p>")
                 + "</section>")
    if coming:
        parts.append(f"<section class=sec><h2>Tomorrow and soon</h2>{_list(coming, quiet=True)}</section>")
    if n_later:
        parts.append(f"<details class=later><summary>Can wait until morning ({n_later})</summary>"
                     + "".join(approvals) + (_list(T.compact(later), quiet=True) if later else "") + "</details>")
    side = []
    for g in gentle:
        said = (f"Your last check-in came out {g.title.rsplit(' ', 1)[-1]}." if g.title.startswith("Wellbeing check-in is")
                else f"{g.title}.")
        side.append(f"<section class='card panel'><h2>A gentle note</h2><p>{E(said)}</p>"
                    + (f"<p class=muted>{E(g.detail)}</p>" if g.detail else "")
                    + '<a href="/reports/lifestyle">See your check-in</a></section>')
    side.append(_reading(s, day))
    side.append(_wind_down(s, day))
    status = [i for i in glance if i.area == "System"][:3]
    if status:
        side.append("<div class=status>" + "".join(f"<p>{ui.icon('check', 16)}{E(i.title)}</p>" for i in status) + "</div>")
    urgent_sys = [i for i in system if i.section == T.NOW]  # at night only what can't wait
    return (hero + system_strip(urgent_sys)
            + f"<div class=cols><div class=main>{''.join(parts)}</div><aside class=side>{''.join(side)}</aside></div>")


def _reading(s: Settings, day: date) -> str:
    """Today's 5-minute review (a wiki topic + highlights) when the wiki is set up, else one Readwise highlight."""
    if s.obsidian.vault and s.obsidian.wiki_folder:
        try:
            from .notes import wiki as W
            from .notes import wiki_page as WPG

            if (r := W.review(s, day)) is not None:
                return WPG.review_card(r)
        except Exception:  # noqa: BLE001, S110 - the card is optional
            pass
    if not s.readwise.enabled:
        return ""
    try:
        from .notes.readwise import ReadwiseStore, store_path

        h = ReadwiseStore(store_path(s)).of_the_day(day)
    except Exception:  # noqa: BLE001 - the card is optional
        return ""
    if h is None:
        return ""
    who = h.book + (f" · {h.author}" if h.author else "")
    return ("<section class='card panel reading'><h2>From your reading</h2>"
            f"<blockquote>{E(h.text)}</blockquote><p class=muted>{E(who)}</p></section>")


def _wind_down(s: Settings, day: date) -> str:
    cfg = s.today
    lh, lm = (int(x) for x in cfg.lights_out.split(":"))
    wh, wm = (int(x) for x in cfg.wake_up.split(":"))
    mins = ((wh * 60 + wm) - (lh * 60 + lm)) % (24 * 60)
    text = f"That gives you {mins // 60} h {mins % 60:02d} min before your {ui.clock(cfg.wake_up)} wake-up."
    sleep = ""
    try:
        if s.health_db_path.exists():
            from .fitness import analysis as F
            from .health.store import HealthStore

            m = F.recovery(HealthStore(s.health_db_path), day)["metrics"].get("sleep_hours")
            if m:
                h = m["last_7_days_avg"]
                sleep = f" Your 7-day average is {int(h)} h {round((h % 1) * 60):02d} min."
    except Exception:  # noqa: BLE001, S110 - sleep data is optional
        pass
    return ("<section class='card panel'><h2>Wind down</h2>"
            f"<p><span class=big>{ui.clock(cfg.lights_out)}</span> <span class=muted>lights out</span></p>"
            f"<p class=muted>{E(text + sleep)}</p></section>")


def render(settings: Settings, day: date, now: datetime, mode: str, vault=None, approvals: list[str] | None = None,
           music=None, intel: dict | None = None) -> str:
    """`intel` (optional) carries ready-made HTML: brief (under the greeting), main (end of the main column),
    side (top of the side column)."""
    _CHAT_URL.set(settings.chat.url)
    t = T.build(settings, day, vault=vault)
    approvals = approvals or []
    if mode == ui.EVENING:
        out = _evening(settings, t, day, now, approvals, music)
    else:
        out = _day(t, T.momentum(settings, day), now, approvals, _reading(settings, day), settings.today, music)
    intel = intel or {}
    if intel.get("brief"):
        out = out.replace("</section>", "</section>" + intel["brief"], 1)
    if intel.get("inbox"):
        if mode == ui.EVENING:
            box = intel["inbox"].replace("<section class=sec id=inbox>", "<details class=later id=inbox><summary>Inbox, "
                                         "for the morning</summary><section class=sec>", 1) + "</details>"
            out = out.replace("</div><aside class=side>", box + "</div><aside class=side>", 1)
        else:
            at = out.find("<h2>Needs you</h2>")
            end = out.find("</section>", at) + len("</section>") if at >= 0 else -1
            out = out[:end] + intel["inbox"] + out[end:] if end > 0 else out
    if intel.get("main"):
        out = out.replace("</div><aside class=side>", intel["main"] + "</div><aside class=side>", 1)
    if intel.get("side"):
        out = out.replace("<aside class=side>", "<aside class=side>" + intel["side"], 1)
    return out
