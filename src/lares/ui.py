"""Look and feel of the owner's web pages: Side A (a bright, motivating day) and Side B (a calm evening).
See DESIGN.md for the world, palette and the record signature.

The mode comes from the clock (`[today]` in config.toml) unless the owner switches it by hand.
No web fonts or outside assets: everything is inline, so pages load nothing from the internet.
"""

from __future__ import annotations

import html
from datetime import datetime, time, timedelta

DAY, EVENING = "day", "evening"


def _hm(s: str) -> time:
    h, m = s.split(":")
    return time(int(h), int(m))


def mode_at(now: datetime, cfg) -> str:
    if cfg.theme in (DAY, EVENING):
        return cfg.theme
    return DAY if _hm(cfg.morning_starts) <= now.time() < _hm(cfg.evening_starts) else EVENING


def next_switch(now: datetime, cfg) -> datetime:
    """When the clock next changes the mode (used so a manual switch lasts until then)."""
    candidates = []
    for s in (cfg.morning_starts, cfg.evening_starts):
        t = datetime.combine(now.date(), _hm(s), now.tzinfo)
        candidates.append(t if t > now else t + timedelta(days=1))
    return min(candidates)


def greeting(now: datetime, mode: str) -> str:
    if now.hour < 5:
        return "Up late"
    if mode == DAY:
        return "Good morning" if now.hour < 12 else "Good afternoon" if now.hour < 18 else "Good evening"
    return "Good evening"


WORDS = ["Nothing", "One thing", "Two things", "Three things", "Four things", "Five things", "Six things",
         "Seven things", "Eight things", "Nine things"]


def count_words(n: int) -> str:
    return WORDS[n] if 0 <= n < len(WORDS) else f"{n} things"


PROMPTS = ("What gave you energy today?", "What's one thing worth remembering from today?",
           "Who made today a little better?", "What can you let go of tonight?",
           "What went better than you expected?", "What are you looking forward to tomorrow?",
           "What did you learn today?")


def prompt_for(day) -> str:
    return PROMPTS[day.toordinal() % len(PROMPTS)]


# Stroke icons (24x24). Decorative: always aria-hidden.
PATHS = {
    "people": ("M16 19v-1a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v1M9 10a3 3 0 1 0 0-6 3 3 0 0 0 0 6z"
               "M22 19v-1a4 4 0 0 0-3-3.9M16 4.1a3 3 0 0 1 0 5.8"),
    "health": "M9 3h6M10 3v6l-5 9a2 2 0 0 0 1.7 3h10.6a2 2 0 0 0 1.7-3l-5-9V3M7.5 14h9",
    "heart": "M20.8 5.6a5 5 0 0 0-7.1 0L12 7.3l-1.7-1.7a5 5 0 0 0-7.1 7.1L12 21.5l8.8-8.8a5 5 0 0 0 0-7.1z",
    "wallet": "M3 7h15a3 3 0 0 1 3 3v7a3 3 0 0 1-3 3H6a3 3 0 0 1-3-3V7zm0 0l2-3h11M16 14h2",
    "alert": "M12 9v4M12 17h.01M10.3 3.9L2 18a2 2 0 0 0 1.7 3h16.6a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0z",
    "plane": "M21 16v-2l-8-5V3.5a1.5 1.5 0 0 0-3 0V9l-8 5v2l8-2.5V19l-2 1.5V22l3.5-1 3.5 1v-1.5L13 19v-5.5z",
    "calendar": "M8 2v4M16 2v4M3 9h18M5 4h14a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2z",
    "doc": "M6 2h9l5 5v13a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2zM14 2v6h6",
    "dumbbell": "M6 7v10M18 7v10M3 10v4M21 10v4M6 12h12",
    "music": "M9 18V5l12-2v13M9 18a3 3 0 1 1-6 0 3 3 0 0 1 6 0zM21 16a3 3 0 1 1-6 0 3 3 0 0 1 6 0z",
    "book": "M4 19.5A2.5 2.5 0 0 1 6.5 17H20V3H6.5A2.5 2.5 0 0 0 4 5.5v14zM4 19.5A2.5 2.5 0 0 0 6.5 22H20v-5",
    "check": "M20 6L9 17l-5-5",
    "shield": "M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z",
    "cloud": "M17.5 19H8a5 5 0 1 1 1.1-9.9A6 6 0 0 1 20.6 11 4 4 0 0 1 17.5 19z",
    "inbox": "M22 12h-6l-2 3h-4l-2-3H2M5.5 5h13L22 12v6a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2v-6z",
    "sun": ("M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"
            "M16 12a4 4 0 1 1-8 0 4 4 0 0 1 8 0z"),
    "moon": "M20 14.5A8 8 0 1 1 9.5 4a6.5 6.5 0 0 0 10.5 10.5z",
    "server": "M4 4h16v6H4zM4 14h16v6H4zM8 7h.01M8 17h.01",
    "chat": "M21 12a8 8 0 0 1-11.6 7.1L4 21l1.9-5.4A8 8 0 1 1 21 12z",
    "gear": ("M12 15a3 3 0 1 0 0-6 3 3 0 0 0 0 6zM19.4 15a1.7 1.7 0 0 0 .3 1.8l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.7 1.7 0 0 "
             "0-1.8-.3 1.7 1.7 0 0 0-1 1.5V21a2 2 0 1 1-4 0v-.1a1.7 1.7 0 0 0-1.1-1.5 1.7 1.7 0 0 0-1.8.3l-.1.1a2 2 0 1 "
             "1-2.8-2.8l.1-.1a1.7 1.7 0 0 0 .3-1.8 1.7 1.7 0 0 0-1.5-1H3a2 2 0 1 1 0-4h.1a1.7 1.7 0 0 0 1.5-1.1 1.7 1.7 "
             "0 0 0-.3-1.8l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1a1.7 1.7 0 0 0 1.8.3H9a1.7 1.7 0 0 0 1-1.5V3a2 2 0 1 1 4 0v.1a1.7 "
             "1.7 0 0 0 1 1.5 1.7 1.7 0 0 0 1.8-.3l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.7 1.7 0 0 0-.3 1.8V9a1.7 1.7 0 0 0 "
             "1.5 1H21a2 2 0 1 1 0 4h-.1a1.7 1.7 0 0 0-1.5 1z"),
    "today": "M12 3v2M5.6 5.6l1.4 1.4M3 12h2M19 12h2M17 7l1.4-1.4M7 17a5 5 0 0 1 10 0M3 21h18M8 17h8",
    "pen": "M12 20h9M16.5 3.5a2.1 2.1 0 0 1 3 3L7 19l-4 1 1-4 12.5-12.5z",
    "send": "M5 12h14M13 6l6 6-6 6",
    "spark": "M12 3l1.8 5.2L19 10l-5.2 1.8L12 17l-1.8-5.2L5 10l5.2-1.8zM19 15v4M17 17h4",
    "search": "M11 18a7 7 0 1 0 0-14 7 7 0 0 0 0 14zM21 21l-5-5",
    "clock": "M12 22a10 10 0 1 0 0-20 10 10 0 0 0 0 20zM12 6v6l4 2",
}
AREA_ICON = {"Finance": "wallet", "Health": "health", "Fitness": "dumbbell", "Wellbeing": "heart",
             "People": "people", "Hobbies": "music", "Journal": "book", "Documents": "doc", "Travel": "plane",
             "System": "server", "Inbox": "inbox", "Split": "people", "Cloud": "cloud", "Calendar": "calendar",
             "Email": "inbox", "Bills": "wallet"}

# Wayfinding: every area of life has a colour AND a shape, so it never depends on colour alone.
AREA_OF = {"Finance": "money", "Split": "money", "Health": "health", "Fitness": "health", "Wellbeing": "people",
           "People": "people", "Journal": "journal", "Hobbies": "journal"}
SHAPES = {
    "money": '<rect x="1.5" y="1.5" width="9" height="9" rx="1.5"/>',
    "health": '<circle cx="6" cy="6" r="5"/>',
    "people": '<path d="M6 1.2 11 10.5H1z"/>',
    "journal": '<path d="M6 .8 11.2 6 6 11.2.8 6z"/>',
    "other": '<path d="M6 1 10.3 3.5v5L6 11 1.7 8.5v-5z"/>',
}


def area_key(area: str) -> str:
    return AREA_OF.get(area, "other")


def mark(area: str, size: int = 12) -> str:
    """The area's shape in its colour: the wayfinding sign."""
    k = area_key(area) if area not in SHAPES else area
    return (f'<svg class="mk a-{k}" width="{size}" height="{size}" viewBox="0 0 12 12" aria-hidden="true">'
            f"{SHAPES[k]}</svg>")


def icon(name: str, size: int = 20) -> str:
    d = PATHS.get(name, PATHS["check"])
    return (f'<svg width="{size}" height="{size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
            f'stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">'
            f'<path d="{d}"/></svg>')


def area_icon(area: str, size: int = 20) -> str:
    return icon(AREA_ICON.get(area, "check"), size)


def tile(area: str, size: int = 20, small: bool = False) -> str:
    """An area-coloured icon tile for a card or row."""
    return f'<span class="tile{" sm" if small else ""} a-{area_key(area)}">{area_icon(area, size)}</span>'


def spark(chat_url: str, question: str, what: str = "this") -> str:
    """The spark: one tap opens Ask with this card's own facts filled in as the question (after "#", so the
    text never reaches a server or its logs). Nothing is sent until the owner presses Send."""
    if not chat_url:
        return ""
    from urllib.parse import quote

    label = html.escape(f"Ask about {what}"[:90])
    return (f'<a class=sparkask href="{html.escape(chat_url)}#q={html.escape(quote(question[:300]))}" '
            f'aria-label="{label}" title="{label}">{icon("spark", 18)}</a>')


def say(cfg, key: str, plain: str) -> str:
    """Copy with a little personality when `[today] personality` is on; the plain wording otherwise.
    Only used in low-stakes places (see DESIGN.md): never on health, wellbeing, money warnings or errors."""
    return VOICE.get(key, plain) if getattr(cfg, "personality", False) else plain


# Light, playful lines in low-stakes places only (see DESIGN.md).
VOICE = {
    "nothing_needs_you": "Nothing needs you. Go touch grass.",
    "momentum": "On a roll",
    "keep_going": "Keep the streak alive.",
    "recap": "Today's wins",
    "quiet_day": "A quiet day. Those count too.",
    "reports_intro": "Your week, written up every Sunday on this Mac by Lares code.",
    "no_splits": "Nobody owes anybody. Wholesome.",
    "chat_empty": "Ask anything about your life. It stays on this Mac.",
    "chat_working": "Thinking on your Mac. You can leave this page; it keeps going.",
    "foot": "Made on this Mac.",
}


def _side_frac(now: datetime, cfg, mode: str) -> float:
    """How far through the current side of the day we are, 0..1 (Side A: morning to evening; Side B:
    evening to lights out)."""
    def mins(hm: str) -> int:
        t = _hm(hm)
        return t.hour * 60 + t.minute
    cur = now.hour * 60 + now.minute
    if mode == DAY:
        start, end = mins(cfg.morning_starts), mins(cfg.evening_starts)
    else:
        start, end = mins(cfg.evening_starts), mins(cfg.lights_out)
        if end <= start:
            end += 24 * 60
        if cur < start:
            cur += 24 * 60
    span = max(1, end - start)
    return min(1.0, max(0.0, (cur - start) / span))


def _mins(hm: str) -> int:
    t = _hm(hm)
    return t.hour * 60 + t.minute


def day_line(now: datetime, cfg) -> str:
    """The signature: your day as one line, wake-up to lights out, with the evening stretch shaded and a dot
    for now. The same clock that switches day and evening mode."""
    start, eve, end = _mins(cfg.morning_starts), _mins(cfg.evening_starts), _mins(cfg.lights_out)
    if end <= start:
        end += 24 * 60
    if eve < start:
        eve += 24 * 60
    cur = now.hour * 60 + now.minute
    if cur < start and cur + 24 * 60 <= end:
        cur += 24 * 60
    span = max(1, end - start)
    pos = min(100.0, max(0.0, (cur - start) / span * 100))
    ev = min(100.0, max(0.0, (eve - start) / span * 100))
    state = "before your day starts" if cur < start else "after lights out" if cur > end else ""
    label = (f"It's {now:%-I:%M %p}".replace("AM", "am").replace("PM", "pm")
             + (f", {state}" if state else f", {round(pos)}% through your day")
             + f". Evening starts at {_clock(cfg.evening_starts)}, lights out at {_clock(cfg.lights_out)}.")
    return (f'<figure class=dayline role=img aria-label="{html.escape(label)}" style="--now:{pos:.1f}%;--eve:{ev:.1f}%">'
            '<div class=track><i class=done></i><i class=eve></i><b class=dot></b></div>'
            f'<figcaption><span>{_clock(cfg.morning_starts)}</span><span class=ev>{_clock(cfg.evening_starts)} evening</span>'
            f'<span>{_clock(cfg.lights_out)}</span></figcaption></figure>')


THEME_COLOR = {DAY: "#F6F7F9", EVENING: "#0D111C"}

CSS = """
:root{--bg:#F5F6F8;--card:#FFFFFF;--line:#E3E6EC;--soft:#EDEFF3;--ink:#101828;--muted:#566072;--link:#2847D8;
--accent:#101828;--on-accent:#FFFFFF;--accent-text:#2847D8;--accent-soft:#E8ECFC;--info:#1D62D6;--info-soft:#E6EEFC;
--good:#12A25F;--good-text:#0A7A4A;--good-soft:#E3F5EC;--danger:#B42318;--danger-line:#F1C9C4;--danger-soft:#FDECEA;
--warn:#B54708;--flash:#FFF6E0;--field:#FFFFFF;--shadow:0 1px 2px rgba(16,24,40,.05),0 4px 14px -8px rgba(16,24,40,.12);
--money:#0A7A4A;--money-fill:#12A25F;--money-soft:#E3F5EC;--health:#1D62D6;--health-fill:#2F7BF0;--health-soft:#E6EEFC;
--people:#C23A20;--people-fill:#F0603F;--people-soft:#FDECE8;--journal:#6B3FD4;--journal-fill:#8A5CF0;
--journal-soft:#F0EAFD;--other:#4B5668;--other-fill:#7A8599;--other-soft:#EDEFF3;
--hero:var(--card);--hero-ink:var(--ink);--hero-muted:var(--muted);--hero-chip:var(--soft);--band:var(--money-fill);
--band-ink:#FFFFFF;--lbl:var(--money-fill);--lbl-ink:#FFFFFF;--chip:var(--soft);--r:14px;--lh:1.55;
--display:ui-rounded,"SF Pro Rounded",-apple-system,BlinkMacSystemFont,system-ui,sans-serif}
body.evening{--bg:#0C1020;--card:#141A2E;--line:#252D45;--soft:#1C2338;--ink:#E8ECF5;--muted:#9CA6BA;--link:#8FA8FF;
--accent:#E8ECF5;--on-accent:#0C1020;--accent-text:#8FA8FF;--accent-soft:#1E2747;--info:#7AB0FF;--info-soft:#1A2744;
--good:#4CD69A;--good-text:#4CD69A;--good-soft:#14302A;--danger:#FDA29B;--danger-line:#5B2C33;--danger-soft:#33191E;
--warn:#FDB022;--flash:#2A2516;--field:#0C1020;--shadow:none;
--money:#4CD69A;--money-fill:#4CD69A;--money-soft:#14302A;--health:#7AB0FF;--health-fill:#7AB0FF;--health-soft:#1A2744;
--people:#FF8F78;--people-fill:#FF8F78;--people-soft:#36201E;--journal:#B9A2FF;--journal-fill:#B9A2FF;
--journal-soft:#262046;--other:#A8B3C7;--other-fill:#A8B3C7;--other-soft:#1C2338;--band-ink:#0C1020;--lbl-ink:#0C1020;
--lh:1.6}
*{box-sizing:border-box}
html{background:var(--bg)}
body{margin:0;min-height:100vh;background:var(--bg);color:var(--ink);overflow-x:hidden;
font:15px/var(--lh) -apple-system,BlinkMacSystemFont,"Segoe UI",system-ui,sans-serif;-webkit-text-size-adjust:100%;
-webkit-font-smoothing:antialiased;font-variant-numeric:tabular-nums}
::selection{background:var(--accent-soft)}
h1,h2,h3,p{margin:0}h1{font:700 30px/1.15 var(--display);letter-spacing:-.02em}
h2{font:650 18px/1.25 var(--display);letter-spacing:-.01em}h3{font-size:15px;font-weight:600;letter-spacing:-.005em}
a{color:var(--link);font-weight:500;text-decoration:none}
a:hover{text-decoration:underline;text-underline-offset:3px;text-decoration-thickness:1.5px}
:focus-visible{outline:2px solid var(--link);outline-offset:2px;border-radius:6px}
.wrap{max-width:1680px;margin:0 auto;padding:0 24px 64px;display:flex;flex-direction:column;gap:28px}
.a-money{--a:var(--money);--af:var(--money-fill);--as:var(--money-soft)}
.a-health{--a:var(--health);--af:var(--health-fill);--as:var(--health-soft)}
.a-people{--a:var(--people);--af:var(--people-fill);--as:var(--people-soft)}
.a-journal{--a:var(--journal);--af:var(--journal-fill);--as:var(--journal-soft)}
.a-other{--a:var(--other);--af:var(--other-fill);--as:var(--other-soft)}
svg.mk{flex:none;fill:var(--af)}
.tile{flex:none;width:40px;height:40px;border-radius:12px;display:grid;place-items:center;background:var(--as);color:var(--a)}
.tile svg{width:20px;height:20px}.tile.sm{width:34px;height:34px;border-radius:10px}
.tile.sm svg{width:17px;height:17px}
.top{display:flex;align-items:center;gap:8px 24px;padding:14px 0 0;flex-wrap:wrap}
.brand{display:inline-flex;align-items:center;gap:10px;font:750 19px/1 var(--display);letter-spacing:-.02em;color:var(--ink)}
.brand:hover{text-decoration:none}.brand .signs{display:inline-flex;gap:3px}
.nav{display:flex;align-items:center;gap:4px}
.nav a{min-height:40px;display:inline-flex;align-items:center;gap:7px;padding:0 12px;border-radius:999px;color:var(--muted);
font-weight:550;font-size:14.5px}
.nav a svg{width:18px;height:18px}
.nav a:hover{color:var(--ink);background:var(--soft);text-decoration:none}
.nav a[aria-current]{color:var(--ink);background:var(--card);box-shadow:var(--shadow);outline:1px solid var(--line)}
.nav a[aria-current] svg{color:var(--a,var(--ink))}
.tools{margin-left:auto;display:flex;align-items:center;gap:6px}
.iconbtn{width:40px;height:40px;border-radius:999px;display:grid;place-items:center;color:var(--muted)}
.iconbtn:hover{background:var(--soft);color:var(--ink);text-decoration:none}.iconbtn svg{width:19px;height:19px}
.iconbtn[aria-current]{color:var(--ink);background:var(--soft)}
form.asklog{flex:1 1 260px;max-width:420px;display:flex;align-items:center;gap:4px;background:var(--card);
border:1px solid var(--line);border-radius:999px;padding:4px 4px 4px 14px;box-shadow:var(--shadow)}
form.asklog:focus-within{border-color:var(--link);box-shadow:0 0 0 3px var(--accent-soft)}
form.asklog input{flex:1;min-width:0;border:0;background:none;box-shadow:none;padding:6px 0;min-height:32px;font-size:15px}
form.asklog input:focus{box-shadow:none;border:0}
form.asklog button{min-height:32px;padding:0 12px;border-radius:999px;font-size:13.5px}
form.asklog button.log{background:none;border-color:transparent;color:var(--journal)}
form.asklog button.log:hover{background:var(--journal-soft)}
.tabbar{display:none}
.hello{display:flex;flex-direction:column;gap:14px;padding-top:8px}
.hello h1 .greet{color:var(--muted);font-weight:600}
.lede{font-size:16px;color:var(--muted);max-width:640px}
.dayline{margin:0;display:flex;flex-direction:column;gap:6px;max-width:none}
.dayline .track{position:relative;height:12px;border-radius:999px;background:var(--soft);overflow:visible}
.dayline .done{position:absolute;inset:0 calc(100% - var(--now)) 0 0;border-radius:999px;
background:linear-gradient(90deg,var(--money-fill),var(--health-fill))}
.evening .dayline .done{background:var(--journal-fill);opacity:.55}
.dayline .eve{position:absolute;top:0;bottom:0;left:var(--eve);right:0;border-radius:0 999px 999px 0;
background:repeating-linear-gradient(135deg,transparent 0 5px,rgba(107,63,212,.16) 5px 7px)}
.dayline .dot{position:absolute;top:50%;left:var(--now);width:20px;height:20px;margin:-10px 0 0 -10px;border-radius:50%;
background:var(--card);border:4px solid var(--ink);box-shadow:var(--shadow);animation:pop .6s cubic-bezier(.2,1.4,.4,1) both}
.dayline figcaption{position:relative;display:flex;justify-content:space-between;font-size:12.5px;color:var(--muted)}
.dayline figcaption .ev{position:absolute;left:var(--eve);transform:translateX(-50%);color:var(--journal);white-space:nowrap}
@keyframes pop{from{transform:scale(.3);opacity:0}to{transform:scale(1);opacity:1}}
@media (prefers-reduced-motion:reduce){.dayline .dot{animation:none}}
.chips{display:flex;flex-wrap:wrap;gap:6px}
.chip{display:inline-flex;align-items:center;gap:7px;padding:5px 12px 5px 10px;border-radius:999px;background:var(--card);
border:1px solid var(--line);font-size:13.5px;font-weight:550}.chip svg{width:15px;height:15px;color:var(--a,var(--muted))}
.prompt{padding:18px 20px;border-radius:var(--r);background:var(--journal-soft);display:flex;flex-wrap:wrap;align-items:center;
justify-content:space-between;gap:12px 20px}.prompt p{font:600 18px/1.35 var(--display)}
.prompt .small{font:500 13px/1.4 -apple-system,system-ui,sans-serif;color:var(--journal)}
.cols{display:flex;flex-wrap:wrap;gap:28px;align-items:flex-start}
.cols>.main{flex:999 1 560px;min-width:0;display:flex;flex-direction:column;gap:32px}
.cols>.side{flex:1 1 340px;max-width:420px;min-width:0;display:flex;flex-direction:column;gap:24px}
.sec{display:flex;flex-direction:column;gap:10px}
.sec-head{display:flex;flex-wrap:wrap;align-items:baseline;justify-content:space-between;gap:4px 12px}
.sec-head span{font-size:13px;color:var(--muted)}
.card{background:var(--card);border:1px solid var(--line);border-radius:var(--r);padding:18px;box-shadow:var(--shadow)}
.task{display:grid;grid-template-columns:auto minmax(0,1fr) auto;align-items:center;gap:6px 14px}
.task .grow{min-width:0;display:flex;flex-direction:column;gap:3px}
.task .acts{display:flex;align-items:center;gap:6px}.task .acts:empty{display:none}
.meta{display:flex;flex-wrap:wrap;align-items:center;gap:4px 8px;font-size:13px;color:var(--muted)}
.meta .area{display:inline-flex;align-items:center;gap:5px;font-weight:600;color:var(--a)}
.ico{flex:none;width:40px;height:40px;border-radius:12px;display:grid;place-items:center;background:var(--soft);color:var(--muted)}
.ico svg{width:20px;height:20px}.ico.sm{width:34px;height:34px;border-radius:10px}.ico.sm svg{width:17px;height:17px}
.label{font-size:12.5px;font-weight:600;color:var(--muted)}
.muted{color:var(--muted);font-size:14px}
.btn,button{min-height:38px;padding:0 15px;border-radius:999px;border:1px solid var(--line);background:var(--card);
color:var(--ink);font:550 14px -apple-system,system-ui,sans-serif;cursor:pointer;display:inline-flex;align-items:center;
justify-content:center;gap:6px;text-decoration:none;transition:background .15s,border-color .15s,transform .12s}
.btn:hover,button:hover{border-color:var(--muted);text-decoration:none}
.btn:active,button:active{transform:scale(.97)}
.ok,.btn.primary{background:var(--accent);border-color:var(--accent);color:var(--on-accent);font-weight:600}
.ok:hover,.btn.primary:hover{filter:brightness(1.15);border-color:var(--accent)}
.btn.quiet,button.quiet{border-color:transparent;background:none;color:var(--muted);padding:0 10px}
.btn.quiet:hover,button.quiet:hover{color:var(--ink);background:var(--soft)}
.btn.danger,button.danger{color:var(--danger);border-color:var(--danger-line)}
button:disabled{opacity:.5;cursor:default}
.list{list-style:none;margin:0;padding:0;background:var(--card);border:1px solid var(--line);border-radius:var(--r);
box-shadow:var(--shadow)}
.list>li{display:flex;gap:12px;padding:14px 18px;border-top:1px solid var(--line);align-items:flex-start}
.list>li:first-child{border-top:0}.list .grow{flex:1;min-width:0;display:flex;flex-direction:column;gap:3px}
.list.quiet>li{padding:12px 18px;align-items:center}
.list.quiet svg{color:var(--muted);flex:none;width:17px;height:17px}
.list .when{flex:none;width:84px;color:var(--muted);font-weight:500;font-size:14px}
.bar{height:8px;border-radius:999px;background:var(--soft);overflow:hidden}
.bar i{display:block;height:100%;border-radius:999px;background:var(--af,var(--good))}
.dots{display:flex;gap:4px}.dots i{flex:1;height:8px;border-radius:999px;background:var(--soft)}
.dots i.on{background:var(--af,var(--good))}
.prog{display:flex;flex-direction:column;gap:7px}
.prog .row{display:flex;justify-content:space-between;align-items:center;gap:8px;font-size:14px}
.prog .row b{font-weight:600;display:inline-flex;align-items:center;gap:7px}
.panel{display:flex;flex-direction:column;gap:14px}.panel h2{font-size:17px}
dl.glance{margin:0;display:flex;flex-direction:column;gap:9px;font-size:14px}
dl.glance div{display:grid;grid-template-columns:96px 1fr;gap:12px}
dl.glance dt{color:var(--muted);display:flex;align-items:center;gap:6px}dl.glance dd{margin:0;font-weight:500}
.links{display:flex;flex-wrap:wrap;gap:4px 16px;padding-top:12px;border-top:1px solid var(--line);font-size:14px}
.status{display:flex;flex-direction:column;gap:6px;font-size:13px;color:var(--muted)}
.status p{display:flex;align-items:center;gap:8px}.status svg{color:var(--good);width:15px;height:15px}
.big{font:700 34px/1 var(--display);color:var(--ink);letter-spacing:-.02em}
.later{border:1px solid var(--line);border-radius:var(--r);padding:2px 18px;background:var(--card)}
.later>summary{min-height:46px;display:flex;align-items:center;cursor:pointer;font-weight:550}
.reading blockquote{margin:8px 0 10px;font:500 17px/1.5 var(--display);color:var(--ink)}
.ask{font-size:13.5px;font-weight:550;color:var(--link);text-decoration:none;padding:8px 10px;white-space:nowrap;
border-radius:999px}
.ask:hover{background:var(--accent-soft);text-decoration:none}
.later[open]{padding-bottom:16px}.later .card{margin-top:12px}
.approval{display:flex;flex-direction:column;gap:12px}
.approval form{display:flex;flex-wrap:wrap;align-items:center;gap:8px}
.actions{display:flex;flex-wrap:wrap;align-items:center;gap:8px}
.untrusted{border:1px dashed var(--line);border-radius:10px;padding:8px 10px}
input[type=text],input:not([type]),input[type=number],input[type=date],input[type=search],textarea,select{
font:inherit;font-size:15px;
color:var(--ink);background:var(--field);border:1px solid var(--line);border-radius:10px;padding:8px 11px;min-height:38px;
caret-color:var(--link)}
select:not([multiple]){-webkit-appearance:none;appearance:none;padding-right:34px;background-repeat:no-repeat;
background-image:linear-gradient(45deg,transparent 50%,var(--muted) 50%),linear-gradient(135deg,var(--muted) 50%,transparent 50%);
background-position:right 18px top 55%,right 13px top 55%;background-size:5px 5px,5px 5px}
input:focus,textarea:focus,select:focus{outline:none;border-color:var(--link);box-shadow:0 0 0 3px var(--accent-soft)}
input[name=code]{width:8.5em;letter-spacing:.2em;font-size:17px}
textarea{width:100%;min-height:160px;resize:vertical;line-height:1.6}
pre{background:var(--soft);color:var(--ink);padding:12px;border-radius:10px;white-space:pre-wrap;word-break:break-all;
font:12px ui-monospace,Menlo,monospace;margin:8px 0 0}
.pill.in{background:var(--good-soft);color:var(--good-text)}.pill.bad{background:var(--danger-soft);color:var(--danger)}
.pill.warn{background:var(--health-soft);color:var(--health)}.pill.muted{background:var(--soft);color:var(--muted)}
.health .pill{font-size:12px;white-space:nowrap}
.health .tscroll{overflow-x:auto}.health table.htable{width:100%;border-collapse:collapse;font-size:14px}
.health table.htable th,.health table.htable td{padding:9px 8px;border-top:1px solid var(--line);text-align:left;
vertical-align:top;font-weight:400}
.health table.htable thead th{border-top:0;color:var(--muted);font-size:12px;padding-top:0}
.health table.htable th[scope=row]{font-weight:600}
.health table.htable .a{text-align:right;white-space:nowrap}
.health table.htable .d{white-space:nowrap;color:var(--muted)}
.health table.htable td.sp{width:68px}.health table.htable td.rng{white-space:nowrap}
.health .spark{width:60px;height:20px;color:var(--health-fill)}
.health ul.hlist li{display:flex;justify-content:space-between;align-items:flex-start;gap:12px;padding:10px 0;
border-top:1px solid var(--line)}
.health ul.hlist li:first-child{border-top:0;padding-top:0}
.health .medgrid{display:grid;grid-template-columns:repeat(auto-fill,minmax(380px,1fr));gap:24px;align-items:start}
.health form.hupload{display:grid;gap:12px}
.health form.hupload label{display:flex;flex-direction:column;gap:4px;font-size:13px;color:var(--muted)}
.health form.hupload button{justify-self:start}
@media (max-width:560px){.health table.htable td.sp,.health table.htable th:nth-child(5){display:none}
.health table.flags thead{display:none}.health table.flags tr{display:grid;grid-template-columns:1fr auto;
border-top:1px solid var(--line);padding:8px 0}.health table.flags tr:first-child{border-top:0}
.health table.flags th,.health table.flags td{border:0;padding:2px 0}.health table.flags td.d{display:none}
.health table.flags td.why{grid-column:1/-1}
.health .medgrid{grid-template-columns:1fr}}
.skin fieldset.rate{border:0;padding:6px 0;margin:0;background:none;display:flex;align-items:center;gap:8px 16px;
flex-wrap:wrap;border-top:1px solid var(--line)}
.skin fieldset.rate legend{float:left;font-size:14px;padding:0;margin:0;width:min(260px,100%)}
.skin fieldset.rate label.opt{margin:0;padding:4px 12px 4px 8px}
.skin .ratewrap{display:flex;gap:2px}
.skin h3{margin:18px 0 4px;font-size:15px}
.skin .pics{display:grid;grid-template-columns:repeat(auto-fill,minmax(200px,1fr));gap:12px}
.skin label.pic{display:flex;flex-direction:column;gap:6px;font-size:14px;padding:12px;border:1px dashed var(--line);
border-radius:var(--r)}
.skin label.pic input{font-size:13px;max-width:100%}
.skin ol.steps{margin:4px 0 8px;padding-left:22px}
.skin ol.steps li{display:flex;justify-content:space-between;gap:10px;align-items:baseline;padding:4px 0}
.skin ol.steps li{display:list-item}.skin ol.steps li>span{display:inline}.skin ol.steps form{float:right;margin:0}
.skin button.link{background:none;border:0;padding:0 4px;min-height:0;color:var(--muted);font-size:13px;cursor:pointer;
text-decoration:underline}
.skin button.link:hover{color:var(--ink)}
.skin form.addstep{display:grid;gap:10px;margin-top:14px;padding-top:14px;border-top:1px solid var(--line)}
.skin form.addstep label{display:flex;flex-direction:column;gap:4px;font-size:13px;color:var(--muted)}
.skin form.addstep button{justify-self:start}
.skin .seg{margin:0 8px 12px 0;flex-wrap:wrap}
.skin .compare{display:grid;grid-template-columns:repeat(auto-fill,minmax(180px,280px));gap:16px}
.skin .compare figure{margin:0}
.skin .compare img{width:100%;aspect-ratio:3/4;object-fit:cover;border-radius:var(--r);background:var(--soft);display:block}
.skin .compare figcaption{font-size:13px;color:var(--muted);margin-top:6px}
.skin table.trend{width:100%;border-collapse:collapse;font-size:14px}
.skin table.trend th,.skin table.trend td{padding:7px 6px;border-top:1px solid var(--line);text-align:left;font-weight:400}
.skin table.trend thead th{border-top:0;color:var(--muted);font-size:12px}
.skin table.trend .a{text-align:right;white-space:nowrap}.skin table.trend td:last-child{white-space:nowrap}
.vault .vlist>li{display:flex;justify-content:space-between;gap:12px;align-items:flex-start;padding:10px 0;
border-top:1px solid var(--line)}.vault .vlist>li:first-child{border-top:0}
.mail .mailpage{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,520px),1fr));gap:18px;align-items:start}
.mail .mailgroup{margin:0}.mail .mailgroup h2{display:flex;align-items:baseline;gap:8px}
.mail .vlist>li{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:10px 14px;
padding:12px 0;border-top:1px solid var(--line)}
.mail .vlist>li:first-child{border-top:0;padding-top:4px}.mail .vlist .grow{flex:1 1 260px;min-width:0}
.mail .vlist .grow b{font-weight:600;overflow-wrap:anywhere}
.mail .vlist .end{display:flex;flex-wrap:wrap;align-items:center;gap:6px}
.mail b.untrusted{border:0;padding:0;border-radius:0}form.inline{display:inline}
.mail .mailgroup.attention{border-left:3px solid var(--danger)}.vault .end{display:flex;gap:10px;
align-items:center;flex-shrink:0;white-space:nowrap}.vault form.inline{display:inline;margin:0}
.vault nav.seg{overflow-x:auto;flex-wrap:nowrap;scrollbar-width:none}.vault nav.seg a{white-space:nowrap}
@media (max-width:760px){.vault .cols{display:flex;flex-direction:column;align-items:stretch;gap:18px}
.vault .cols>.main>section,.vault .cols>.side>section{min-width:0;width:100%;max-width:100%;box-sizing:border-box}
.vault .cols>.main,.vault .cols>.side{display:contents}
.vault .drop{order:1}
.vault #expiring{order:2}
.vault .filed{order:3}
.vault #folders{order:4}
.vault .family{order:5}
.vault .dropzone>span{display:none}}
.vault .vlist.stacked>li{display:block}.vault .vlist.stacked .end{margin-top:6px}
.vault .vlist.docs>li{flex-wrap:wrap}.vault .vlist.docs .dmain{flex:1 1 260px;min-width:0}
.vault details.edit{flex-basis:100%}.vault details summary{cursor:pointer;color:var(--muted);font-size:14px}
.vault form.stack{display:grid;gap:10px;margin:10px 0;max-width:420px}
.vault .dropform{display:flex;flex-wrap:wrap;gap:12px;align-items:end}
.vault .dropzone{flex:1 1 260px;display:flex;gap:10px;align-items:center;justify-content:center;min-height:88px;
border:1.5px dashed var(--line);border-radius:14px;cursor:pointer;color:var(--muted)}
.vault .dropzone:hover,.vault .dropzone:focus-within{border-color:var(--ink);color:var(--ink)}
.vault .dropzone input{font-size:14px;max-width:220px}
.vault .ftiles{display:grid;grid-template-columns:repeat(auto-fill,minmax(170px,1fr));gap:10px;margin:12px 0}
.vault .ftile{display:flex;justify-content:space-between;align-items:center;padding:12px 14px;border:1px solid var(--line);
border-radius:12px;text-decoration:none;color:var(--ink)}
.vault .ftile.on{border-color:var(--ink);background:var(--surface-2,transparent)}
.vault .ftile b{font-weight:600;font-size:14px}
.skin .reading{display:block;margin-top:6px;font-size:13px;line-height:1.45;color:var(--ink)}
.skin table.trend td.in{color:var(--good-text);white-space:nowrap}
.skin table.trend td.bad{color:var(--danger);white-space:nowrap}
.skin textarea{width:100%;min-height:64px}
pre.report{font-size:13px;word-break:normal;background:var(--card);border:1px solid var(--line);padding:18px}
details>summary{cursor:pointer}
.flash{padding:12px 16px;border-radius:12px;background:var(--flash);font-size:14px}
.foot{display:flex;flex-wrap:wrap;align-items:center;gap:4px 8px;font-size:12.5px;color:var(--muted)}
.foot svg{width:14px;height:14px}.foot b{font-weight:600}
.nowplaying{display:inline-flex;flex-wrap:wrap;align-items:center;gap:6px 10px;font-size:14px;align-self:flex-start;
padding:6px 8px 6px 14px;border-radius:999px;background:var(--card);border:1px solid var(--line);max-width:100%}
.nowplaying .np{display:flex;align-items:center;gap:8px;min-width:0}
.nowplaying .np svg{color:var(--journal)}
.nowplaying .np span{min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.nowplaying form{display:inline-flex;gap:4px}.nowplaying button{min-height:30px;padding:0 10px;font-size:13px}
.nowplaying .src{font-size:12px;color:var(--muted)}
fieldset{border:1px solid var(--line);border-radius:var(--r);padding:16px 18px;margin:12px 0;background:var(--card)}
legend{font-weight:600;padding:0 6px;font-size:14px}
label.opt{display:inline-flex;align-items:center;gap:6px;padding:6px 12px 6px 8px;margin:4px 6px 0 0;border:1px solid var(--line);
border-radius:999px;font-size:14px;cursor:pointer;min-height:36px;white-space:nowrap}label.opt:has(input:checked){border-color:var(--ink);
background:var(--soft);font-weight:600}label.opt input{margin:0;accent-color:var(--ink)}
label.num{display:block;margin:10px 0}label.num input{width:6em;margin-left:6px}label.num input[type=text]{width:100%}
.prose{display:flex;flex-direction:column;gap:14px;max-width:760px}
.prose h1,main>h1{font:700 30px/1.15 var(--display);letter-spacing:-.02em}
table{border-collapse:collapse}
::-webkit-scrollbar{width:10px;height:10px}::-webkit-scrollbar-thumb{background:var(--line);border-radius:999px}
.sr{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0);white-space:nowrap}
.prose.finance{max-width:none;gap:20px}
.pagehead{display:flex;align-items:center;gap:12px}.pagehead h1{font-size:28px}
.subnav{display:flex;flex-wrap:wrap;align-items:center;gap:4px;padding:4px;background:var(--soft);border-radius:999px;
align-self:flex-start;max-width:100%}
.subnav a,.subnav summary{min-height:36px;padding:0 14px;display:inline-flex;align-items:center;gap:6px;border-radius:999px;
color:var(--muted);font-size:14px;font-weight:550;white-space:nowrap}
.subnav a:hover,.subnav summary:hover{text-decoration:none;color:var(--ink);background:var(--card)}
.subnav a[aria-current]{background:var(--card);color:var(--ink);font-weight:650;box-shadow:var(--shadow)}
.subnav details{position:relative}.subnav summary{list-style:none;cursor:pointer}
.subnav summary::-webkit-details-marker{display:none}.subnav summary::after{content:"";width:7px;height:7px;margin:-3px 0 0 2px;
border:solid currentColor;border-width:0 1.5px 1.5px 0;transform:rotate(45deg)}
.subnav details[open] summary,.subnav details.cur summary{background:var(--card);color:var(--ink)}
.subnav .menu{position:absolute;z-index:5;top:calc(100% + 6px);left:0;min-width:170px;display:flex;flex-direction:column;
padding:6px;background:var(--card);border:1px solid var(--line);border-radius:14px;box-shadow:0 12px 30px -12px rgba(16,24,40,.3)}
.subnav .menu a{border-radius:10px}.subnav .more-inline{display:none}
.count{min-width:20px;height:20px;padding:0 6px;border-radius:999px;background:var(--people-fill);color:#fff;
font-size:12px;font-weight:700;display:inline-grid;place-items:center}
.evening .count{color:#0C1020}
.hero{background:var(--card);border:1px solid var(--line);border-radius:18px;padding:24px 26px;display:flex;flex-wrap:wrap;
align-items:center;gap:20px 40px;box-shadow:var(--shadow)}
.hero .txt{flex:1 1 300px;min-width:0;display:flex;flex-direction:column;gap:10px}
.hero h1{font-size:24px}.hero .lede{font-size:15px}
.hero.nw{align-items:stretch}.hero.nw .txt{flex:1 1 300px;gap:10px}
.nwchart{flex:2 1 340px;margin:0;display:flex;flex-direction:column;gap:6px;min-height:140px}
.nwchart svg{width:100%;height:120px;display:block}
.nwchart rect.pos{fill:var(--money-fill);opacity:.28}.nwchart rect.neg{fill:var(--danger);opacity:.55}
.nwchart rect.last{fill:var(--money-fill);opacity:1}
.nwchart figcaption{display:flex;justify-content:space-between;font-size:12px;color:var(--muted)}
.nwcard{display:flex;flex-direction:column;gap:14px;padding:22px 24px}
.nwhead{display:flex;flex-wrap:wrap;align-items:flex-start;justify-content:space-between;gap:12px 20px}
.nwfig{display:flex;flex-direction:column;gap:2px;min-width:0}.nwfig .lede{margin:0;color:var(--muted);font-size:14px}
.nwbig{margin:0;font-family:var(--display);font-size:34px;font-weight:700;letter-spacing:-.02em;
font-variant-numeric:tabular-nums;line-height:1.15}
.nwchg{margin:0;font-size:15px;display:flex;flex-wrap:wrap;gap:4px 8px;align-items:baseline}
.nwchg b{font-weight:650;font-variant-numeric:tabular-nums}.nwchg span{color:var(--muted)}
.nwchg.up b{color:var(--good-text)}.nwchg.down b{color:var(--danger)}
.nwline{margin:8px 0 0;padding-left:58px;color:var(--money-fill)}
.nwplot{position:relative;height:240px;outline:none;touch-action:pan-y;cursor:crosshair}
.nwplot:focus-visible{box-shadow:0 0 0 2px var(--card),0 0 0 4px var(--link);border-radius:6px}
.nwplot svg{position:absolute;inset:0;width:100%;height:100%;overflow:visible}
.nwplot .grid line{stroke:var(--line);stroke-width:1;vector-effect:non-scaling-stroke}
.nwplot path.area{fill:url(#nwfill)}
.nwplot path.ln{fill:none;stroke:currentColor;stroke-width:2.5;stroke-linejoin:round;stroke-linecap:round}
.nwplot .yax{position:absolute;right:calc(100% + 10px);top:0;bottom:0;margin:0;padding:0;list-style:none;
width:56px;font-size:12px;color:var(--muted);font-variant-numeric:tabular-nums}
.nwplot .yax li{position:absolute;right:0;transform:translateY(-50%);white-space:nowrap}
.nwplot .guide{position:absolute;bottom:0;width:0;border-left:1.5px dashed var(--muted);transform:translateX(-.75px);
pointer-events:none}
.nwplot .dot{position:absolute;width:14px;height:14px;margin:-7px 0 0 -7px;border-radius:50%;background:var(--card);
border:3px solid currentColor;box-shadow:0 0 0 3px var(--card);pointer-events:none}
.nwplot [hidden]{display:none!important}
.nwplot .tip{position:absolute;top:6px;z-index:3;min-width:250px;max-width:300px;
padding:12px 14px;border-radius:12px;background:var(--card);color:var(--ink);border:1px solid var(--line);
box-shadow:0 14px 34px -14px rgba(16,24,40,.35);display:flex;flex-direction:column;gap:6px}

.nwplot .tip p{margin:0}.nwplot .tip .range{font-size:13px;color:var(--muted)}
.nwplot .tip .vals{display:flex;flex-wrap:wrap;justify-content:space-between;align-items:baseline;gap:2px 12px;
font-variant-numeric:tabular-nums}.nwplot .tip .vals b{font-size:17px}.nwplot .tip .vals span{white-space:nowrap}
.nwplot .tip .up{color:var(--good-text);font-size:13.5px;font-weight:600}
.nwplot .tip .down{color:var(--danger);font-size:13.5px;font-weight:600}
.nwplot .tip .flat{color:var(--muted);font-size:13.5px}
.nwplot .tip .explain{margin-top:2px;display:flex;align-items:center;justify-content:space-between;gap:8px;
min-height:36px;padding:0 12px;border-radius:10px;background:var(--money-soft);color:var(--money);font-weight:600;
font-size:14px;text-decoration:none}
.nwplot .tip .explain::after{content:"›";font-size:18px;line-height:1}
.nwplot .tip .explain:hover{filter:brightness(.97)}
.nwline .xax{position:relative;height:22px;margin:8px 0 0;padding:0;list-style:none;font-size:12px;color:var(--muted)}
.nwline .xax li{position:absolute;transform:translateX(-50%);white-space:nowrap}
.nwline .xax li:first-child{transform:none}.nwline .xax li:last-child{transform:translateX(-100%)}
.nwfoot{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:10px 20px;
padding-top:12px;border-top:1px solid var(--line)}
.moved{display:flex;flex-wrap:wrap;gap:8px 28px;margin:0}
.moved div{display:flex;flex-direction:column;gap:1px}.moved dt{font-size:12.5px;color:var(--muted)}
.moved dd{margin:0;font-weight:600;font-variant-numeric:tabular-nums}
@media (max-width:760px){.nwcard{padding:18px 16px}.nwbig{font-size:28px}.nwline{padding-left:46px}
.nwplot{height:190px}.nwplot .yax{width:44px;font-size:11px}.nwplot .tip{min-width:190px;max-width:230px}
.nwline .xax li:nth-child(2),.nwline .xax li:nth-child(4),.nwline .xax li:nth-child(5){display:none}
.nwhead .seg{width:100%;justify-content:space-between}.nwhead .seg a{padding:0 9px;flex:1;justify-content:center}}
.avd{display:flex;height:10px;border-radius:999px;overflow:hidden;background:var(--soft);margin-top:4px}
.avd i{display:block;height:100%}.avd i.a,.avd-legend i.a{background:var(--money-fill)}
.avd i.d,.avd-legend i.d{background:var(--people-fill)}
.avd-legend{display:flex;flex-wrap:wrap;gap:4px 16px;font-size:13px;color:var(--muted)}
.avd-legend span{display:inline-flex;align-items:center;gap:6px}.avd-legend i{width:10px;height:10px;border-radius:3px;
display:inline-block}
.grp{border-top:1px solid var(--line);padding:2px 0}.grp:first-of-type{border-top:0}
.grp>summary{min-height:42px;display:flex;align-items:center;justify-content:space-between;gap:12px;list-style:none}
.grp>summary::-webkit-details-marker{display:none}
.grp>summary span::before{content:"";display:inline-block;width:6px;height:6px;margin:0 9px 2px 1px;border:solid var(--muted);
border-width:0 1.5px 1.5px 0;transform:rotate(-45deg);transition:transform .15s}
.grp[open]>summary span::before{transform:rotate(45deg)}
.grp ul,.cats,.rec{list-style:none;margin:0;padding:0;display:flex;flex-direction:column;gap:8px;font-size:14px}
.grp ul{padding:0 0 10px 16px}.grp li,.rec li{display:flex;justify-content:space-between;gap:12px}
.grp li span:first-child{color:var(--muted)}
.cats li{display:grid;grid-template-columns:1fr auto;gap:4px 12px}.cats .bar{grid-column:1/-1;height:6px}
.cats .bar i{background:var(--money-fill)}
.rec .when{flex:none;width:52px;color:var(--muted)}.rec .grow{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;
white-space:nowrap}
.bar.over i,.cats .bar.over i{background:var(--danger)}.bar.at_risk i,.cats .bar.at_risk i{background:var(--warn)}
.review-cta{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:10px;
background:var(--accent-soft);border-color:transparent;box-shadow:none}
.review{list-style:none;margin:0;padding:0;display:flex;flex-direction:column;gap:10px}
.reviewform{display:flex;flex-wrap:wrap;align-items:center;gap:8px 10px}
.reviewform .grow{flex:1 1 240px;min-width:0;display:flex;flex-direction:column;gap:2px}
.reviewform .merchant{overflow-wrap:anywhere;font-weight:600}
.reviewform select{max-width:100%;flex:1 1 200px}
.reviewform label.opt{margin:0}
.newcat>summary{font-size:14px;color:var(--muted);min-height:36px;display:flex;align-items:center}
.newcat form{display:flex;flex-wrap:wrap;gap:8px;margin-top:6px}.newcat input{flex:1 1 220px}
.monthnav{display:flex;align-items:center;justify-content:space-between;gap:12px;font-size:14px}
.monthnav b{font:650 18px/1 var(--display)}
.filters{display:flex;flex-wrap:wrap;gap:8px}.filters select{flex:1 1 180px}.filters input{flex:2 1 200px}
table.txns{width:100%;background:var(--card);border:1px solid var(--line);border-radius:var(--r);border-collapse:separate;
border-spacing:0;font-size:14px;overflow:hidden;box-shadow:var(--shadow)}
.txns th{text-align:left;font-size:12.5px;font-weight:600;color:var(--muted);padding:10px 14px;
border-bottom:1px solid var(--line)}
.txns td{padding:11px 14px;border-top:1px solid var(--line);vertical-align:top}.txns tr:first-child td{border-top:0}
.txns .d{white-space:nowrap;color:var(--muted);width:64px}.txns .m{overflow-wrap:anywhere}
.txns .c{color:var(--muted)}.txns .a,.txns th.a{text-align:right;white-space:nowrap;font-weight:600}
.txns .a.in{color:var(--good-text)}.txns .a.xfer{color:var(--muted);font-weight:400}
.tag{display:inline-block;margin-left:6px;padding:1px 8px;border-radius:999px;background:var(--accent-soft);
color:var(--accent-text);font-size:11.5px;font-weight:600;vertical-align:1px}
.debt{display:flex;flex-direction:column;gap:6px}.debt .row{display:flex;flex-wrap:wrap;align-items:baseline;
justify-content:space-between;gap:6px 16px}.debt h3{font-size:17px}.debt .big{font-size:28px}
.debt form{margin-top:8px}.debt label.num{margin:0}
.sec>.card.debt+.card.debt{margin-top:2px}
.tag.plain{background:var(--soft);color:var(--muted)}
.rules{list-style:none;margin:0;padding:0;display:flex;flex-direction:column;gap:6px;font-size:14px}
.rules li{display:flex;justify-content:space-between;align-items:center;gap:10px}
.splitform{display:flex;flex-direction:column;gap:8px;align-items:flex-start}
.splitrow{display:flex;flex-wrap:wrap;gap:8px;width:100%}.splitrow select{flex:2 1 220px}.splitrow input{flex:1 1 110px}
form.inline{display:inline-flex;gap:4px;align-items:center}form.inline select{min-height:32px;padding:4px 8px;font-size:13px}
.chips a{padding:6px 12px;border:1px solid var(--line);border-radius:999px;font-size:13px;
  text-decoration:none;color:var(--ink)}
.chips a[aria-current=page]{background:var(--ink);color:var(--bg);border-color:var(--ink)}
.sankey{margin:0}.sankey svg{width:100%;height:auto;overflow:visible}
.sankey path{fill:var(--health-fill);opacity:.22}.sankey path.saved{fill:var(--money-fill);opacity:.35}
.sankey path.over{fill:var(--danger);opacity:.3}
.sankey path:hover{opacity:.5}.sankey rect.in{fill:var(--money-fill)}.sankey rect.out{fill:var(--health-fill)}
.sankey rect.saved{fill:var(--money-fill)}
.sankey text{font-size:12px;fill:var(--ink)}.sankey .v{fill:var(--muted)}
.sec .nwchart{flex:none;min-height:0}
.nwchart.months rect.in{fill:var(--money-fill)}.nwchart.months rect.out{fill:var(--health-fill)}
.nwchart .key i{display:inline-block;width:9px;height:9px;border-radius:2px;margin:0 3px 0 8px}
.nwchart .key i.in{background:var(--money-fill)}.nwchart .key i.out{background:var(--health-fill)}
.cats.report li{display:grid;grid-template-columns:minmax(0,1.6fr) minmax(60px,1fr) auto 56px;gap:10px;align-items:center}
.cats.report .bar{height:6px;background:var(--soft);border-radius:4px;overflow:hidden}
.cats.report .bar i{display:block;height:100%;background:var(--health-fill)}
.chg .up{color:var(--danger)}.chg .down{color:var(--good-text)}
@media (max-width:560px){.sankey{overflow-x:auto;-webkit-overflow-scrolling:touch}.sankey svg{min-width:600px}
  .cats.report li{grid-template-columns:minmax(0,1fr) auto 48px}.cats.report .bar{display:none}}
table.txns td.acct{color:var(--muted);font-size:13px;white-space:nowrap}
@media (max-width:560px){table.txns .acct{display:none}}
.askbar{margin:-2px 0 10px;font-size:14px}
.cardform{display:flex;flex-wrap:wrap;gap:10px;align-items:flex-end}
.cardform .rules-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:10px;width:100%}
.cardform fieldset.rule{border:1px solid var(--line);border-radius:var(--r);padding:8px 10px;display:flex;flex-wrap:wrap;gap:8px}
.cardform fieldset.rule select[multiple]{min-width:180px}
.rwd{display:block;font-size:12px;color:var(--good-text);font-weight:550}
.finance label.opt{padding:0;margin:0 16px 0 0;border:0;border-radius:0;background:none;font-weight:450;gap:8px;
color:var(--ink)}.finance label.opt:has(input:checked){background:none;font-weight:450}
.finance label.opt input{width:16px;height:16px;accent-color:var(--ink)}
.seg label{min-height:34px;padding:0 14px;border-radius:999px;display:inline-flex;align-items:center;color:var(--muted);
font-size:14px;cursor:pointer;position:relative}.seg label:hover{color:var(--ink)}
.seg label input{position:absolute;opacity:0;pointer-events:none}
.seg label:has(input:checked){background:var(--card);color:var(--ink);font-weight:650;box-shadow:var(--shadow)}
.seg label:has(input:focus-visible){box-shadow:0 0 0 2px var(--link)}
:where(.finance details:not([class]))>summary{list-style:none;display:inline-flex;align-items:center;gap:8px;
min-height:34px;font-size:14px;font-weight:550;color:var(--link)}
:where(.finance details:not([class]))>summary::-webkit-details-marker{display:none}
:where(.finance details:not([class]))>summary::before{content:"";width:6px;height:6px;border:solid currentColor;
border-width:0 1.6px 1.6px 0;transform:rotate(-45deg);transition:transform .15s}
:where(.finance details:not([class]))[open]>summary::before{transform:rotate(45deg)}
:where(.finance details:not([class]))[open]>summary{margin-bottom:8px}
.subrow{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:8px 16px}
.subrow .ask{display:inline-flex;align-items:center;gap:6px}
.subrow .ask::before{content:"✦";font-size:12px}
label.num input[type=date]{width:auto;min-width:10.5em}
.budgetform button{min-height:34px}
.budgetform{display:flex;flex-wrap:wrap;align-items:center;gap:8px 12px}
.budgetform .grow{flex:1 1 280px;min-width:0}
.budgetform label.num{margin:0;font-size:13px;color:var(--muted)}.budgetform label.num input{width:6.5em}
.debtform{display:grid;grid-template-columns:repeat(auto-fill,minmax(180px,1fr));gap:4px 12px;align-items:end}
.debtform label.num{margin:0;font-size:13px;color:var(--muted)}.debtform label.num input,.debtform label.num select{
width:100%;margin:4px 0 0}.debtform button{min-height:40px}
.settings{display:flex;flex-direction:column;gap:12px}
.settings .card{display:flex;flex-wrap:wrap;align-items:center;gap:12px 16px}
.settings .card .grow{flex:1 1 260px;min-width:0;display:flex;flex-direction:column;gap:3px}
.seg{display:inline-flex;gap:2px;padding:3px;border-radius:999px;background:var(--soft)}
.seg a{min-height:34px;padding:0 13px;border-radius:999px;display:inline-flex;align-items:center;gap:6px;color:var(--muted);
font-size:14px}.seg a:hover{text-decoration:none;color:var(--ink)}
.seg a[aria-current]{background:var(--card);color:var(--ink);font-weight:650;box-shadow:var(--shadow)}
@media (max-width:760px){
.wrap{padding:0 16px calc(96px + env(safe-area-inset-bottom));gap:22px}
.top{padding-top:10px;gap:10px}.top .nav{display:none}
form.asklog{order:3;flex-basis:100%;max-width:none}
.tabbar{display:flex;position:fixed;z-index:20;left:0;right:0;bottom:0;padding:6px 8px calc(6px + env(safe-area-inset-bottom));
background:color-mix(in srgb,var(--card) 92%,transparent);-webkit-backdrop-filter:blur(14px);backdrop-filter:blur(14px);
border-top:1px solid var(--line)}
.tabbar a{flex:1;min-height:52px;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:3px;
color:var(--muted);font-size:11.5px;font-weight:600;border-radius:12px}
.tabbar a svg{width:23px;height:23px}.tabbar a:hover{text-decoration:none}
.tabbar a[aria-current]{color:var(--ink)}.tabbar a[aria-current] svg{color:var(--a,var(--ink))}
h1,.prose h1,main>h1{font-size:26px}.hero{padding:20px}
.task{grid-template-columns:auto minmax(0,1fr);align-items:start}.task .acts{grid-column:2;margin-left:-10px}
.dayline figcaption{padding-bottom:20px}.dayline figcaption .ev{top:20px}
.subnav{flex-wrap:nowrap;overflow-x:auto;scrollbar-width:none;border-radius:14px}.subnav::-webkit-scrollbar{display:none}
.subnav details{display:none}.subnav .more-inline{display:contents}
.txns .c{display:none}.txns td,.txns th{padding:10px}.hero.nw .nwchart{min-height:110px}}
/* ---- Money: sidebar layout (Monarch-style) ---- */
.prose.finance:has(.mlayout){max-width:none}
.wrap:has(.mlayout){max-width:1680px}
.mlayout{display:grid;grid-template-columns:212px minmax(0,1fr);gap:24px;align-items:start}
.moneynav{position:sticky;top:12px;display:flex;flex-direction:column;gap:2px}
.moneynav a{display:flex;align-items:center;gap:11px;min-height:40px;padding:0 12px;border-radius:10px;color:var(--muted);
font-size:15px}.moneynav a:hover{text-decoration:none;background:var(--soft);color:var(--ink)}
.moneynav a[aria-current]{background:var(--card);color:var(--ink);font-weight:650;box-shadow:var(--shadow)}
.moneynav a[aria-current] .ic{color:var(--money-fill)}.moneynav .count{margin-left:auto}
.mbody{display:flex;flex-direction:column;gap:24px;min-width:0}
.mhead{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:10px 16px}
.mtitle{display:flex;flex-wrap:wrap;align-items:baseline;gap:6px 18px}.mtitle h2{margin:0;font-size:24px}
.mtitle>span{color:var(--muted)}.mact{display:flex;flex-wrap:wrap;align-items:center;gap:8px}
.mtabs{display:flex;gap:24px}.mtabs a{padding:6px 0;color:var(--muted);border-bottom:2px solid transparent;font-weight:550}
.mtabs a:hover{text-decoration:none;color:var(--ink)}.mtabs a[aria-current]{color:var(--ink);border-color:var(--money-fill)}
.subrow{display:flex;justify-content:flex-end}
.ask.mini{font-size:13.5px}
.mcard{background:var(--card);border:1px solid var(--line);border-radius:var(--r);box-shadow:var(--shadow);padding:18px 20px;
margin:0;min-width:0}
.mcard>header{display:flex;flex-wrap:wrap;align-items:center;gap:6px 12px;margin-bottom:12px}
.mcard>header h3{margin:0;font-size:16.5px}.mcard>header h3 .muted{font-weight:450;margin-left:6px;font-size:14px}
.mcard>header .grow{flex:1}.mcard .more{font-size:14px}.mcbody>:last-child{margin-bottom:0}
.dash{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:24px;align-items:start}
.dash>.nwcard,.dash>.review-cta{grid-column:1/-1}
.review-cta{display:flex;align-items:center;justify-content:space-between;gap:12px;background:var(--money-soft)!important}
.btn.primary{background:var(--money-fill);color:#fff;border-color:transparent}
.twocol{display:grid;grid-template-columns:minmax(0,1fr) 300px;gap:24px;align-items:start}
.colmain{display:flex;flex-direction:column;gap:24px;min-width:0}.colside{position:sticky;top:12px;display:flex;flex-direction:column;gap:24px}
.row{display:flex;justify-content:space-between;align-items:baseline;gap:10px;font-size:14px}
.brow{display:flex;flex-direction:column;gap:6px;padding:10px 0;border-top:1px solid var(--line)}
.brow:first-child{border-top:0;padding-top:0}
.pos{color:var(--good-text)}.neg{color:var(--danger)}
.chg{font-variant-numeric:tabular-nums;font-weight:600;white-space:nowrap}.chg.up{color:var(--good-text)}
.chg.down{color:var(--danger)}.chg.flat{color:var(--muted)}
.meter{position:relative;display:block;height:8px;border-radius:999px;background:var(--soft);overflow:visible}
.meter i{display:block;height:100%;border-radius:999px;background:var(--money-fill)}
.meter.over i,.meter.at_risk i{background:var(--danger)}.meter.good i{background:var(--good)}
.meter b{position:absolute;top:-3px;bottom:-3px;width:2px;margin-left:-1px;background:var(--ink);opacity:.45;border-radius:1px}
.tlist{list-style:none;margin:0;padding:0}
.tlist li,.tlist li>a{display:flex;align-items:center;gap:12px;min-height:46px}
.tlist li{border-top:1px solid var(--line)}.tlist li:first-child{border-top:0}
.tlist li>a{flex:1;color:inherit}.tlist li>a:hover{text-decoration:none}.tlist li>a:hover .nm{text-decoration:underline}
.tlist .nm{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;display:flex;flex-direction:column}
.tlist small,.alist small{color:var(--muted);font-size:12.5px;font-weight:400}
.tlist .cat{color:var(--muted);font-size:13.5px;max-width:38%;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.tlist .amt,.alist .amt{text-align:right;font-variant-numeric:tabular-nums;font-weight:600;display:flex;flex-direction:column;
white-space:nowrap}.amt.in,.a.in{color:var(--good-text)}
.tlist .tick{font-size:13px;min-width:52px}
.av{flex:none;width:30px;height:30px;border-radius:50%;display:inline-grid;place-items:center;font-style:normal;
font-size:13px;font-weight:700;color:#fff;background:var(--other-fill)}
.av.c0{background:#2F7BF0}.av.c1{background:#12A25F}.av.c2{background:#F0603F}.av.c3{background:#8A5CF0}
.av.c4{background:#D9A400}.av.c5{background:#0E9DAF}.av.c6{background:#D6457C}.av.c7{background:#5F6B80}
.lede{margin:0;color:var(--muted);font-size:14px}
/* charts */
.mline{margin:0;padding-left:52px}.mline .plot{position:relative}
.mline svg{position:absolute;inset:0;width:100%;height:100%;overflow:visible}
.mline .grid line{stroke:var(--line);vector-effect:non-scaling-stroke}.mline .grid line.zero{stroke:var(--muted);opacity:.5}
.mline .ln{fill:none;stroke-width:2.5;stroke-linejoin:round;stroke-linecap:round}
.mline .ln.now{stroke:var(--people-fill)}.mline .ln.before{stroke:var(--other-fill);stroke-dasharray:5 5;opacity:.8}
.mline .area{fill:var(--people-fill);opacity:.08}.mline circle.end{fill:var(--card);stroke:var(--people-fill);stroke-width:3}
.mline .ln.net{stroke:var(--ink);stroke-width:2}
.mline rect.in{fill:var(--money-fill);opacity:.55}.mline rect.out{fill:var(--danger);opacity:.45}
.mline rect.cur{opacity:1}.mline rect.hit{fill:transparent}.mline a:hover rect.in,.mline a:hover rect.out{opacity:.9}
.mline .yax{position:absolute;right:calc(100% + 8px);top:0;bottom:0;margin:0;padding:0;list-style:none;width:48px;font-size:12px;
color:var(--muted);font-variant-numeric:tabular-nums}.mline .yax li{position:absolute;right:0;transform:translateY(-50%)}
.mline .xax{position:relative;height:22px;margin:6px 0 0;padding:0;list-style:none;font-size:12px;color:var(--muted)}
.mline .xax li{position:absolute;transform:translateX(-50%);white-space:nowrap}
.mline .xax li.cur{color:var(--ink);font-weight:650}
.legend{display:flex;flex-wrap:wrap;gap:16px;margin:6px 0 0;font-size:13px;color:var(--muted)}
.legend span::before{content:"";display:inline-block;width:14px;height:3px;margin:0 6px 3px 0;border-radius:2px;
vertical-align:middle;background:var(--other-fill)}
.legend .now::before{background:var(--people-fill)}.legend .inc::before{background:var(--money-fill);height:9px}
.legend .exp::before{background:var(--danger);height:9px;opacity:.6}.legend .net::before{background:var(--ink)}
.legend .before::before{background:repeating-linear-gradient(90deg,var(--other-fill) 0 4px,transparent 4px 7px)}
.spark{width:96px;height:30px;flex:none;overflow:visible}.spark polyline{fill:none;stroke:var(--money-fill);stroke-width:2}
.spark.neg polyline{stroke:var(--danger)}.spark.flat polyline{stroke:var(--muted)}
.tiles{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:12px;margin:0}
.tiles>div{background:var(--card);border:1px solid var(--line);border-radius:var(--r);padding:14px 16px;text-align:center}
.mcard .tiles>div{background:var(--soft);border:0}
.tiles dd{margin:0;font-size:22px;font-weight:700;font-variant-numeric:tabular-nums}.tiles dt{color:var(--muted);font-size:13px}
.tiles dd.pos{color:var(--good-text)}.tiles dd.neg{color:var(--danger)}
.mcard .tiles{margin-bottom:14px}
.phead{display:flex;align-items:center;justify-content:space-between;gap:10px}.phead h2{margin:0;font-size:19px}
/* accounts */
.agroup{background:var(--card);border:1px solid var(--line);border-radius:var(--r);box-shadow:var(--shadow);overflow:hidden}
.agroup>summary{display:flex;align-items:center;gap:12px;padding:14px 18px;cursor:pointer;list-style:none}
.agroup>summary::-webkit-details-marker{display:none}
.agroup>summary::before{content:"";width:7px;height:7px;border-right:2px solid var(--muted);border-bottom:2px solid var(--muted);
transform:rotate(-45deg);transition:transform .15s}.agroup[open]>summary::before{transform:rotate(45deg)}
.agroup>summary .nm{font-weight:650;font-size:16px}.agroup>summary b{margin-left:auto;
font-size:16px;font-variant-numeric:tabular-nums}
.alist{list-style:none;margin:0;padding:0 18px}.alist li{display:flex;align-items:center;gap:14px;min-height:58px;
border-top:1px solid var(--line)}.alist .nm{flex:1;min-width:0;display:flex;flex-direction:column}
.stackbar{display:flex;height:14px;border-radius:999px;overflow:hidden;margin:8px 0}
.stackbar i{display:block;height:100%}
.slegend,.mlegend{list-style:none;margin:0 0 12px;padding:0;display:flex;flex-direction:column;gap:6px;font-size:14px}
.slegend li{display:flex;align-items:center;gap:8px}.slegend b{margin-left:auto;font-variant-numeric:tabular-nums}
.sw{flex:none;width:10px;height:10px;border-radius:3px;display:inline-block}
.srow{display:flex;justify-content:space-between;font-size:15px}.center{text-align:center}
.c0{--c:#2F7BF0}.c1{--c:#12A25F}.c2{--c:#F0603F}.c3{--c:#8A5CF0}.c4{--c:#D9A400}.c5{--c:#0E9DAF}.c6{--c:#D6457C}.c7{--c:#7A8599}
.sw,.stackbar i,.trend .stack i,.treemap .cell{background:var(--c)}
/* breakdowns */
.hbars{list-style:none;margin:0;padding:0;display:flex;flex-direction:column;gap:6px}
.hbars li{position:relative;display:flex;justify-content:space-between;gap:12px;padding:9px 12px;border-radius:8px;
font-size:14.5px;isolation:isolate}
.hbars li::before{content:"";position:absolute;inset:0 auto 0 0;width:var(--w);border-radius:8px;z-index:-1;
background:var(--danger-soft)}.hbars li.in::before{background:var(--money-soft)}
.hbars .v{font-variant-numeric:tabular-nums;font-weight:600;white-space:nowrap}.hbars small{color:var(--muted);font-weight:400}
.piewrap{display:grid;grid-template-columns:220px minmax(0,1fr);gap:24px;align-items:center}
.donut{position:relative;margin:0;width:220px;height:220px}.donut svg{width:100%;height:100%}
.donut .sl{fill:none;stroke:var(--c);stroke-width:30}
.donut figcaption{position:absolute;inset:0;display:flex;flex-direction:column;align-items:center;justify-content:center}
.donut figcaption b{font-size:20px}.donut figcaption span{color:var(--muted);font-size:13px}
.mlegend li{display:flex;align-items:center;gap:8px}.mlegend li>span{flex:1;display:flex;justify-content:space-between;gap:10px}
.mlegend b{font-variant-numeric:tabular-nums}.mlegend small{color:var(--muted);font-weight:400}
.treemap{position:relative;margin:0 0 14px;height:340px;border-radius:10px;overflow:hidden}
.treemap .cell{position:absolute;box-sizing:border-box;border:2px solid var(--card);padding:8px 10px;color:#fff;overflow:hidden;
display:flex;flex-direction:column;gap:2px;font-size:13.5px}.treemap .cell b{font-weight:600;font-size:12.5px;opacity:.9}
.treemap .cell.small span,.treemap .cell.small b{display:none}
.trend{margin:0 0 14px}.trend ol{display:flex;align-items:flex-end;gap:10px;height:220px;margin:0;padding:0;list-style:none}
.trend li{flex:1;height:100%;display:flex;flex-direction:column;align-items:center;justify-content:flex-end;gap:6px}
.trend .stack{flex:1;width:100%;max-width:46px;display:flex;flex-direction:column-reverse;justify-content:flex-start}
.trend .stack i{display:block;width:100%}.trend .stack i:last-child{border-radius:5px 5px 0 0}
.trend small{color:var(--muted);font-size:12px}
.rangebar{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:10px}
.chips{display:flex;flex-wrap:wrap;gap:6px}.chips a{padding:5px 12px;border-radius:999px;border:1px solid var(--line);
color:var(--muted);font-size:13.5px}.chips a[aria-current]{background:var(--ink);color:var(--card);border-color:var(--ink)}
.chips a:hover{text-decoration:none;color:var(--ink)}
/* budget and recurring tables */
table.btable,table.rtable{width:100%;border-collapse:collapse;font-size:14.5px}
.btable th,.btable td,.rtable th,.rtable td{padding:10px 8px;border-top:1px solid var(--line);text-align:left;font-weight:450;
vertical-align:middle}.btable thead th,.rtable thead th{border-top:0;color:var(--muted);font-size:12.5px;font-weight:600}
.btable .a,.rtable .a{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}
.btable td.prog{width:28%}.btable tr.ghead th,.btable tr.ghead td{font-weight:650;background:var(--soft)}
.btable tfoot th,.btable tfoot td{font-weight:700;border-top:2px solid var(--line)}
.btable th small{display:block;color:var(--muted);font-size:12px}
.btable form.cell{display:flex;justify-content:flex-end;gap:4px}
.btable form.cell input{width:88px;text-align:right;min-height:32px;padding:4px 8px}
.sr-btn{position:absolute!important;width:1px;height:1px;overflow:hidden;clip:rect(0 0 0 0)}
.pill{display:inline-block;padding:2px 9px;border-radius:999px;font-weight:600}
.pill.pos{background:var(--good-soft);color:var(--good-text)}.pill.neg{background:var(--danger-soft);color:var(--danger)}
.ltb{text-align:center;padding:10px 0 14px}.ltb b{display:block;font-size:30px}.ltb span{color:var(--muted)}
.ltb.pos b{color:var(--good-text)}.ltb.neg b{color:var(--danger)}
details.unb>summary{cursor:pointer;color:var(--muted);padding:10px 0;font-size:14px}
.monthnav{display:flex;align-items:center;gap:6px}nav.monthnav>a:not(.btn){width:34px;height:34px;display:grid;place-items:center;
border-radius:999px;border:1px solid var(--line);color:var(--ink)}.monthnav>a:hover{text-decoration:none;background:var(--soft)}
.rtable th[scope=row]{display:flex;align-items:center;gap:10px}.rtable .nm{display:flex;flex-direction:column}
.rtable .nm small{color:var(--muted);font-size:12.5px}.rtable td.a small{display:block;font-size:12px}
.st{font-size:13.5px;white-space:nowrap}.st.paid{color:var(--good-text)}.st.part{color:var(--info)}.st.late{color:var(--danger)}
.st.due{color:var(--muted)}
.hist{display:inline-flex;align-items:flex-end;gap:2px;height:24px}.hist i{display:block;width:5px;border-radius:2px;
background:var(--other-fill);opacity:.55}.hist i:last-child{opacity:1;background:var(--money-fill)}
.calhead,.cal{list-style:none;margin:0;padding:0;display:grid;grid-template-columns:repeat(7,minmax(0,1fr));gap:4px}
.calhead li{font-size:12px;color:var(--muted);text-align:center;padding:4px 0}
.cal li{min-height:84px;border:1px solid var(--line);border-radius:8px;padding:5px;font-size:12px;display:flex;
flex-direction:column;gap:3px;min-width:0}.cal li.pad{border:0}.cal li.today{border-color:var(--money-fill);border-width:2px}
.cal .dn{color:var(--muted);font-weight:600}.cal ul{list-style:none;margin:0;padding:0;display:flex;flex-direction:column;gap:2px}
.cal ul li{min-height:0;border:0;padding:2px 5px;border-radius:5px;background:var(--danger-soft);display:block;overflow:hidden;
text-overflow:ellipsis;white-space:nowrap}.cal ul li.income{background:var(--money-soft)}.cal ul li.done{opacity:.6}
/* goals */
.goals{display:grid;grid-template-columns:repeat(auto-fill,minmax(280px,1fr));gap:24px}
.gbig{font-size:24px;font-weight:700;margin:0 0 10px}.gbig .muted{font-size:15px;font-weight:450}
/* transactions by day */
table.txns.byday tr.dayhead th,table.txns.byday tr.dayhead td{background:var(--soft);font-size:13px;font-weight:650;
color:var(--muted);padding:8px 14px}
table.txns.byday tbody:first-of-type tr.dayhead th{border-top-left-radius:var(--r)}
table.txns.byday tbody:first-of-type tr.dayhead td{border-top-right-radius:var(--r)}
table.txns.byday .m a{display:inline-flex;align-items:center;gap:10px;color:inherit}
table.txns .go{width:20px;color:var(--muted)}table.txns .go a{color:var(--muted)}
dl.kv{margin:0;display:flex;flex-direction:column}dl.kv>div{display:flex;justify-content:space-between;gap:10px;padding:9px 0;
border-top:1px solid var(--line);font-size:14.5px}dl.kv>div:first-child{border-top:0}dl.kv dt{color:var(--muted)}
dl.kv dd{margin:0;font-weight:600;font-variant-numeric:tabular-nums}
/* customize */
details.customize{position:relative}details.customize>summary{list-style:none;display:inline-flex;align-items:center;gap:6px;
cursor:pointer}details.customize>summary::-webkit-details-marker{display:none}
.dashform{position:absolute;right:0;z-index:6;top:calc(100% + 6px);width:min(360px,90vw);background:var(--card);
border:1px solid var(--line);border-radius:var(--r);box-shadow:0 18px 40px -18px rgba(16,24,40,.4);padding:16px;
display:flex;flex-direction:column;gap:10px}
.dashform .boxes{display:flex;flex-direction:column;gap:4px}.dashform .opt{display:flex;align-items:center;gap:8px}
.dashform .opt span{flex:1}.dashform .ord{width:56px;min-height:32px;padding:2px 6px}
.dashform form{display:flex;flex-wrap:wrap;align-items:flex-end;gap:8px}
@media (max-width:1100px){.twocol{grid-template-columns:minmax(0,1fr)}.colside{position:static}}
@media (max-width:900px){.mlayout{grid-template-columns:minmax(0,1fr)}
.moneynav{position:static;flex-direction:row;overflow-x:auto;scrollbar-width:none;gap:4px;padding:4px;background:var(--soft);
border-radius:14px}.moneynav::-webkit-scrollbar{display:none}.moneynav a{flex:none;min-height:36px;font-size:14px;padding:0 12px}
.moneynav .ic{display:none}.dash{grid-template-columns:minmax(0,1fr)}
.piewrap{grid-template-columns:minmax(0,1fr);justify-items:center}}
@media (max-width:560px){.tiles{grid-template-columns:repeat(2,minmax(0,1fr))}.mline{padding-left:40px}
.btable td.prog{display:none}.btable thead th:nth-child(2){display:none}.cal li{min-height:56px}.cal ul li b{display:none}
.spark{width:60px}.tlist .cat{display:none}.mtitle h2{font-size:21px}}
.bttiles{display:grid;grid-template-columns:repeat(auto-fill,minmax(180px,1fr));gap:12px;margin-bottom:14px}
.bttiles .bt{border:1px solid var(--line);border-radius:12px;padding:12px 14px;display:flex;flex-direction:column;gap:2px}
.bttiles .bt p{margin:0;display:flex;align-items:center;gap:8px;font-weight:600}
.bttiles .bt p i{width:14px;height:3px;border-radius:2px;background:var(--health-fill)}
.bttiles .bt.cmp0 p i{background:var(--people-fill)}.bttiles .bt.cmp1 p i{background:var(--journal-fill)}
.bttiles .bt.cmp2 p i{background:#D9A400}.bttiles .bt b{font-size:22px}.bttiles .bt small{color:var(--muted)}
.bttiles .bt a{font-size:13px}
.mline .ln.port{stroke:var(--health-fill)}.mline .ln.cmp0{stroke:var(--people-fill)}
.mline .ln.cmp1{stroke:var(--journal-fill)}.mline .ln.cmp2{stroke:#D9A400}
.btable.holdings th .nm{display:flex;flex-direction:column}.btable.holdings th small{color:var(--muted);font-size:12.5px}
.mline .ln.proj{stroke:#E08A2E;stroke-dasharray:8 6;stroke-width:3}
.mline.future .area{fill:#E08A2E;opacity:.07}
.mline.future .pin{position:absolute;top:0;bottom:0;width:0;border-left:1.5px solid var(--line);pointer-events:none}
.mline.future .pin span{position:absolute;top:calc(var(--top) - 46px - var(--lift));left:0;transform:translateX(-50%);
display:inline-flex;align-items:center;gap:5px;white-space:nowrap;padding:4px 9px;border-radius:8px;background:var(--card);
border:1px solid var(--line);box-shadow:var(--shadow);font-size:12.5px}
.pin.home span .ic{color:var(--health-fill)}
.pin.kid span .ic{color:var(--journal-fill)}.pin.income span .ic{color:var(--money-fill)}
.pin.expense span .ic{color:var(--danger)}.pin.retire span .ic{color:#E08A2E}.pin.windfall span .ic{color:var(--money-fill)}
.fcards{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:24px}
form.slider{display:flex;flex-direction:column;gap:10px}
form.slider label{display:flex;justify-content:space-between;font-weight:600}
form.slider output{font-size:22px}form.slider input[type=range]{width:100%;accent-color:var(--health-fill)}
.eventform{display:flex;flex-wrap:wrap;align-items:flex-end;gap:10px}
@media (max-width:900px){.fcards{grid-template-columns:minmax(0,1fr)}}

.dash{display:flex!important;flex-direction:column;align-items:stretch!important;gap:24px}
.dash>*{width:100%;max-width:none;box-sizing:border-box}
.dflow{column-count:2;column-gap:24px}
.dflow>*{break-inside:avoid;display:block;width:100%;margin:0 0 24px!important}
.dflow>*:last-child{margin-bottom:0!important}
@media (max-width:900px){.dflow{column-count:1}}
.btable td.prog{display:table-cell}
table.txns td,table.txns th{vertical-align:middle}
p.monthnav{display:flex;align-items:center;justify-content:space-between}
p.monthnav a{display:inline-flex;align-items:center;gap:6px;padding:6px 14px;border:1px solid var(--line);border-radius:999px;
color:var(--ink);font-weight:550;background:var(--card)}p.monthnav a:hover{text-decoration:none;background:var(--soft)}
.sankey{display:flex;justify-content:center}.sankey svg{width:min(100%,980px);height:auto}
img.av.logo{object-fit:contain;background:#fff;border:1px solid var(--line);padding:3px;box-sizing:border-box}
img.alogo{width:18px;height:18px;object-fit:contain;border-radius:4px;vertical-align:-4px;margin-right:6px;background:#fff}
.prose.journal{max-width:none}
.jgrid{display:grid;grid-template-columns:minmax(0,1fr) 340px;gap:24px;align-items:start}
.jmain{display:flex;flex-direction:column;gap:14px;min-width:0}.jmain textarea{min-height:320px;font-size:16.5px;line-height:1.6}
.jside{display:flex;flex-direction:column;gap:24px}.jprompts{margin:0;padding-left:18px;display:flex;flex-direction:column;gap:8px}
@media (max-width:900px){.jgrid{grid-template-columns:minmax(0,1fr)}}

.flowlist{display:none}
.mbody{min-width:0}
@media (max-width:560px){
.mbody .mcard{overflow-x:auto}
.btable .prog,.rtable .hist,.btable .opt{display:none}
.sankey svg{display:none}
.flowlist{display:grid;gap:18px;width:100%}
.flowlist h4{margin:0 0 6px;font-size:.85rem;color:var(--muted);font-weight:600}
.flowlist ul{list-style:none;margin:0;padding:0}
.flowlist li{display:flex;justify-content:space-between;gap:12px;padding:8px 0;border-bottom:1px solid var(--line)}
.flowlist li:last-child{border-bottom:0}
form.filters{display:grid;grid-template-columns:1fr 1fr;gap:10px;align-items:end}
form.filters label{display:flex;flex-direction:column;gap:4px;min-width:0}
form.filters input,form.filters select{width:100%;min-width:0}
form.filters button{grid-column:1/-1;width:100%;border-radius:12px}
.customize .dashform{position:fixed;left:12px;right:12px;top:auto;bottom:calc(84px + env(safe-area-inset-bottom));
max-height:70vh;overflow:auto;z-index:40;width:auto}
}

/* Setup page */
.setup ol.steps{list-style:none;margin:6px 0 0;padding:0}
.setup .step{display:flex;align-items:flex-start;gap:12px;padding:12px 0;border-bottom:1px solid var(--line)}
.setup .step:last-child{border-bottom:0}
.setup .step .meta{margin:2px 0 0}
.setup .chk{flex:none;width:22px;height:22px;border-radius:50%;border:2px solid var(--line);display:inline-flex;
align-items:center;justify-content:center;font-size:.8rem;line-height:1;margin-top:2px}
.setup .chk.on{background:var(--money-fill,#2f7d5b);border-color:transparent;color:#fff}
.setup .step.done b{color:var(--muted)}
code.cmd{font-size:.8rem;padding:4px 8px;border-radius:8px;background:var(--line);white-space:nowrap;
overflow:auto;max-width:46%;align-self:center}
.setup form.upload{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1fr) auto;gap:12px;align-items:end;margin-top:12px}
.setup form.upload label{display:flex;flex-direction:column;gap:4px;min-width:0}
.setup ul.sugg{list-style:none;margin:8px 0 0;padding:0}
.setup ul.sugg li{display:flex;gap:12px;align-items:center;padding:10px 0;border-bottom:1px solid var(--line)}
.setup ul.sugg li:last-child{border-bottom:0}
.setup ul.sugg form{display:flex;gap:6px;flex:none}
.setup .card.warn{border-left:4px solid #c0782a}
table.review select{width:100%;max-width:340px}
table.review th small{display:block}
@media (max-width:560px){
.setup form.upload{grid-template-columns:1fr}
.setup .step{flex-wrap:wrap}
code.cmd{max-width:100%;white-space:normal;word-break:break-all}
.setup ul.sugg li{flex-wrap:wrap}
}
@media (pointer:coarse){
.meta a,.links a,.acts a{display:inline-flex;align-items:center;min-height:36px;padding:0 6px}
.links{display:flex;flex-wrap:wrap;gap:4px 10px}
}
/* intelligence layer: log, brief, goals, noticed, review, recap, me */
.qlog .qlform textarea{width:100%;font-size:17px}
.qlog .qrow{display:flex;gap:10px;align-items:center;margin-top:10px;flex-wrap:wrap}
.qlog .qcard h2{margin:6px 0 10px}
.qlog .qgrid{display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:12px}
.qlog .qgrid label{display:flex;flex-direction:column;gap:4px}
.qlog .retype{margin-top:12px;display:flex;flex-wrap:wrap;gap:6px;align-items:center}
.qlog ul.warn li{color:var(--warn,#b05a1a)}
.brief .btext p{margin:0 0 6px;font-size:16.5px;line-height:1.55}
.visitpack .vtable{width:100%;border-collapse:collapse;font-size:14px}
.visitpack .vtable th,.visitpack .vtable td{text-align:left;padding:7px 8px;
border-bottom:1px solid var(--line)}
.visitpack .vtable .num,.visitpack .vtable td:nth-child(3){text-align:right;white-space:nowrap}
.visitpack .qlines{padding-left:20px}.visitpack .qline{height:30px;border-bottom:1px solid var(--line)}
.visitpack .noprint{display:flex;gap:8px;margin:0 0 14px}
@media print{.top,.nav,.tabbar,.noprint,header,footer{display:none!important}
body{background:#fff;color:#000}.visitpack{max-width:none}}
.linked .lgrid{display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:18px;align-items:start}
.linked .lgrid2{display:grid;grid-template-columns:minmax(0,2fr) minmax(240px,1fr);gap:18px;align-items:start}
.linked .lgrid2>div{display:grid;gap:18px}
@media(max-width:760px){.linked .lgrid2{grid-template-columns:1fr}}
.linked h1{display:flex;align-items:center;gap:10px}.linked .crumbs{margin:0 0 4px;font-size:13.5px}
.linklist li{padding:6px 0;border-bottom:1px solid var(--line)}.linklist li:last-child{border-bottom:0}
.lfacts li{padding:4px 0}.lfacts li:first-child{font-size:17px;font-weight:600}
.llinks li{display:grid;grid-template-columns:92px minmax(0,1fr) auto;gap:4px 12px;padding:8px 0;
border-bottom:1px solid var(--line);align-items:baseline}.llinks li:last-child{border-bottom:0}
.llinks .lsrc{font-size:12px;font-weight:600;color:var(--muted);text-transform:uppercase;letter-spacing:.04em}
.llinks .lrule{grid-column:2/-1}.llinks .lwhen{white-space:nowrap;font-size:13.5px}
.maybe li{display:flex;flex-wrap:wrap;align-items:center;gap:8px;padding:6px 0}.maybe strong{flex:1 1 140px}
form.inline{display:inline}.prep .more{margin:4px 0 0}.prep .preplist li:last-child{padding-bottom:0}
.wgoals .gtext{display:flex;flex-direction:column;gap:1px;min-width:0}
.gprog{font-size:13px;color:var(--muted)}.gprog.auto{color:var(--good-text)}.gprog.missed{color:var(--warn)}
.xlist li{padding:6px 0}.xlist p{margin:4px 0 0}
.xform{display:grid;grid-template-columns:minmax(0,2fr) minmax(0,1fr) minmax(0,1fr) auto;gap:10px;align-items:end}
.xform label{display:flex;flex-direction:column;gap:4px;font-size:13.5px}
@media(max-width:700px){.xform{grid-template-columns:1fr}}
ul.plain{list-style:none;margin:0;padding:0;background:none;color:inherit;display:flex;flex-direction:column;gap:6px}
main.prose:not(.wide){margin-inline:auto;width:100%}main.prose.wide{max-width:none}
.uplist{container-type:inline-size}
@container (max-width:560px){.up{grid-template-columns:1fr auto}.up .what{grid-column:1/-1;order:-1}}
.tray{display:grid;grid-template-columns:repeat(auto-fill,minmax(300px,1fr));gap:24px;align-items:start}
.brief details{margin-top:6px;font-size:13.5px}
.brief .changed{margin:0 0 10px;padding:0 0 10px;border-bottom:1px solid var(--line)}
.brief .changed h3{margin:0 0 4px;font-size:12px;letter-spacing:.06em;text-transform:uppercase;color:var(--muted)}
.brief .changed ul{margin:0;padding:0;display:flex;flex-wrap:wrap;gap:6px 14px;font-size:14px}
.wgoals li form{display:flex;gap:10px;align-items:center}
.wgoals .gtick{width:26px;height:26px;min-height:26px;padding:0;border-radius:50%;flex:none}
.wgoals .gtick.on{background:var(--money-fill,#2f7d5b);color:#fff;border-color:transparent}
.wgoals span.done{text-decoration:line-through;color:var(--muted)}
.noticed .insight{padding:8px 0;border-bottom:1px solid var(--line)}
.noticed .insight:last-of-type{border-bottom:0}
.noticed .insight p{margin:0 0 4px}
button.small{min-height:28px;padding:0 10px;font-size:12.5px}
.trip h3{display:flex;gap:8px;align-items:center;flex-wrap:wrap}
.rgrid{display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:24px;margin:16px 0}
.goalform{display:grid;gap:10px}.goalform label{display:flex;flex-direction:column;gap:4px}
.recap .story p{font-size:17px;line-height:1.6}
.me .melist li{display:flex;gap:12px;align-items:center;padding:8px 0;border-bottom:1px solid var(--line)}
.me .melist li:last-child{border-bottom:0}
@media (max-width:560px){.qlog .qgrid{grid-template-columns:1fr}.me .melist li{flex-wrap:wrap}}
/* Today: Mac problems strip, shorter lists */
.sparkask{display:inline-grid;place-items:center;width:34px;height:34px;flex:none;border-radius:999px;
color:var(--accent);background:transparent;border:1px solid transparent}
.sparkask:hover,.sparkask:focus-visible{background:var(--accent-soft);border-color:var(--line);text-decoration:none}
.sparkask svg{width:18px;height:18px;fill:none;stroke:currentColor;stroke-width:1.8}
@media (pointer:coarse){.sparkask{width:44px;height:44px}}
.asklog button.find{background:none;border-color:transparent;color:var(--muted);padding:0 8px}
.asklog button.find svg{width:17px;height:17px;fill:none;stroke:currentColor;stroke-width:1.8}
.searchbar{display:flex;gap:8px;margin:0 0 8px}.searchbar input{flex:1;min-width:0}
.slist{list-style:none;margin:0;padding:0}.slist li{padding:10px 0;border-bottom:1px solid var(--line)}
.slist li p{margin:4px 0 0}
.preplist{list-style:none;margin:0;padding:0}.preplist li{padding:8px 0;border-bottom:1px solid var(--line)}
.preplist li:last-child{border-bottom:0}.preplist p{margin:2px 0}.ihead{display:flex;align-items:center;gap:8px}
.ihead strong,.ihead a{flex:1;min-width:0}.ihead a.sparkask{flex:none}.preplist .links{display:flex;gap:14px}
.uplist{list-style:none;margin:0 0 10px;padding:0;display:flex;flex-direction:column}
.up{display:grid;grid-template-columns:7.5em 1fr auto;gap:6px 12px;align-items:center;padding:9px 0;
border-bottom:1px solid var(--line)}
.up:last-child{border-bottom:0}.up .when{font-weight:600;font-size:.9rem}
.up.late .when{color:var(--alert,#b4232c)}.up .what{display:flex;gap:8px;align-items:baseline;min-width:0}
.upact{display:flex;gap:6px;margin:0}
@media (max-width:640px){.up{grid-template-columns:1fr auto}.up .what{grid-column:1/-1;order:-1}}
.wlist{list-style:none;margin:0;padding:0;display:flex;flex-direction:column;gap:10px}
.wcard{display:flex;align-items:center;justify-content:space-between;gap:12px 16px;flex-wrap:wrap;
background:var(--card);border:1px solid var(--line);border-radius:14px;padding:12px 16px}
.wtxt{display:flex;gap:10px;align-items:baseline;min-width:0;flex:1 1 260px}.wtxt p{margin:0}
.wact{display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin:0}.wact select{max-width:220px}
.btn.sm{padding:6px 12px;font-size:.9rem;min-height:34px}
.sysstrip{margin:0 0 24px;border:1px solid var(--line);border-radius:14px;background:var(--card);padding:0 16px}
.sysstrip summary{display:flex;align-items:center;gap:10px;min-height:44px;cursor:pointer;color:var(--muted);font-size:14px}
.sysstrip summary span{flex:1}.sysstrip summary a{font-size:13.5px}
.sysstrip.urgent{border-color:var(--danger-line)}.sysstrip.urgent summary{color:var(--danger)}
.sysstrip ul{margin:0 0 12px;font-size:14px}.sysstrip li{padding:4px 0}
div.flash.withacts{display:flex;align-items:center;gap:10px;flex-wrap:wrap}
div.flash.withacts span{flex:1}
details.more summary{cursor:pointer;color:var(--link);font-size:14px;padding:8px 0}
/* first run: welcome cards and the tour */
.welcome{display:flex;gap:16px;align-items:center;justify-content:space-between;flex-wrap:wrap;margin:0 0 24px}
.welcome h2{margin:0 0 4px}.welcome p{margin:0}
.welcome-list{margin:0 0 24px}.wlist li{display:flex;gap:12px;align-items:center;padding:10px 0;
border-bottom:1px solid var(--line)}
.wlist li:last-child{border-bottom:0}.wlist p{margin:2px 0 0}
.tour{max-width:880px;margin:0 auto}
.tour .track{display:flex;overflow-x:auto;scroll-snap-type:x mandatory;gap:0;border-radius:22px;outline-offset:4px;
scrollbar-width:none}.tour .track::-webkit-scrollbar{display:none}
.tour .slide{flex:0 0 100%;scroll-snap-align:start;display:grid;grid-template-columns:1.1fr 1fr;gap:32px;align-items:center;
padding:40px 36px;background:var(--card);border:1px solid var(--line);box-sizing:border-box;min-height:380px}
.tour .copy h2{font-size:30px;line-height:1.15;margin:6px 0 12px}.tour .copy p{font-size:17px;line-height:1.55;color:var(--muted)}
.tour .eyebrow{font-size:13px;letter-spacing:.04em;text-transform:uppercase;color:var(--muted);margin:0}
.tournav{display:flex;align-items:center;gap:12px;justify-content:space-between;margin:18px 4px 0}
.tournav .dots{display:flex;gap:8px}.tournav .dots a{width:9px;height:9px;border-radius:50%;background:var(--line);display:block}
.tournav .dots a[aria-current=step]{background:var(--ink);width:22px;border-radius:6px}
.tour .skip{text-align:center;font-size:14px}
.art{position:relative;background:var(--soft);border-radius:18px;padding:20px;min-height:240px;display:flex;flex-direction:column;
gap:10px;justify-content:center;overflow:hidden}
.art .c{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:12px 14px;display:flex;
flex-direction:column;
gap:4px;font-size:14px;box-shadow:var(--shadow)}
.art .c span{color:var(--muted)}.art .tag{display:inline-block;width:8px;height:8px;border-radius:50%;background:var(--a);
margin-right:8px}
.art-today .ln{height:4px;border-radius:2px;background:var(--line);position:relative;margin-bottom:6px}
.art-today .dot{position:absolute;top:-4px;width:12px;height:12px;border-radius:50%;background:var(--link);left:0}
.slide.on .art-today .dot{animation:tour-walk 3s ease-in-out infinite alternate}
.slide.on .art-today .c{animation:tour-rise .5s both}.slide.on .art-today .c2{animation-delay:.25s}
.slide.on .art-today .c3{animation-delay:.5s}
.art-log .field{background:var(--card);border:1px solid var(--line);border-radius:999px;padding:10px 16px;font-size:15px}
.art-log .typed{display:inline-block;overflow:hidden;white-space:nowrap;border-right:2px solid var(--link);max-width:100%}
.slide.on .art-log .typed{animation:tour-type 2.2s steps(25) both,tour-caret .8s step-end infinite}
.art-log em{align-self:flex-end;font-style:normal;background:var(--ink);color:var(--on-accent);border-radius:999px;
padding:4px 14px;font-size:13px}
.slide.on .art-log .card-pop{animation:tour-rise .5s 2.3s both}
.art-money svg{width:100%;height:auto;overflow:visible}
.art-money .line{fill:none;stroke:var(--money);stroke-width:3;stroke-linecap:round;stroke-dasharray:420;stroke-dashoffset:0}
.art-money .area{fill:var(--money);opacity:.12}.art-money .cursor{stroke:var(--muted);stroke-dasharray:3 3}
.art-money .pt{fill:var(--card);stroke:var(--money);stroke-width:3}
.art-money .tip{position:absolute;left:52%;top:22px;background:var(--ink);color:var(--on-accent);border-radius:8px;
padding:4px 10px;font-size:13px}
.slide.on .art-money .line{animation:tour-draw 1.6s ease-out both}
.slide.on .art-money .cursor,.slide.on .art-money .pt,.slide.on .art-money .tip{animation:tour-fade .4s 1.5s both}
.art-ask .b{max-width:85%;border-radius:16px;padding:10px 14px;font-size:14px}
.art-ask .me{align-self:flex-end;background:var(--ink);color:var(--on-accent)}
.art-ask .ai{background:var(--card);border:1px solid var(--line);display:flex;flex-direction:column;gap:6px}
.art-ask small{color:var(--muted)}
.slide.on .art-ask .me{animation:tour-rise .4s both}.slide.on .art-ask .ai{animation:tour-rise .5s .8s both}
.art-journal .week{display:flex;align-items:flex-end;gap:8px;height:110px}
.art-journal .week i{flex:1;background:var(--journal);border-radius:6px 6px 2px 2px;height:var(--h);opacity:.8}
.slide.on .art-journal .week i{animation:tour-grow .6s var(--d) both}
@keyframes tour-walk{to{left:calc(100% - 12px)}}
@keyframes tour-rise{from{opacity:0;transform:translateY(10px)}to{opacity:1;transform:none}}
@keyframes tour-type{from{width:0}to{width:25ch}}
@keyframes tour-caret{50%{border-color:transparent}}
@keyframes tour-draw{from{stroke-dashoffset:420}to{stroke-dashoffset:0}}
@keyframes tour-fade{from{opacity:0}to{opacity:1}}
@keyframes tour-grow{from{height:0}}
@media (max-width:720px){.tour .slide{grid-template-columns:1fr;padding:22px 18px;gap:18px;min-height:0}
.tour .copy h2{font-size:24px}}
@media (prefers-reduced-motion:reduce){.tour .slide *,.tour .slide.on *{animation:none!important}}
/* charts: hover, tap and arrow keys (charts.js) */
.ctip{position:fixed;z-index:60;pointer-events:none;background:var(--ink);color:var(--bg);border-radius:10px;
padding:8px 12px;font-size:13px;line-height:1.35;box-shadow:0 6px 24px rgba(0,0,0,.18);max-width:280px}
.ctip p{margin:0;display:flex;align-items:center;gap:8px}.ctip p+p{margin-top:3px}
.ctip .h{font-weight:600;margin-bottom:4px}.ctip span{flex:1;opacity:.8}.ctip b{font-variant-numeric:tabular-nums}
.ctip i{width:9px;height:9px;border-radius:3px;flex:none}
.cguide{position:absolute;top:0;bottom:0;width:0;border-left:1px dashed var(--muted);pointer-events:none}
figure[data-trace],figure[data-traced]{cursor:crosshair}
figure[data-trace]:focus-visible,figure[data-traced]:focus-visible{
outline:2px solid var(--link);outline-offset:4px;border-radius:10px}
figure.tracing [data-tip]{transition:opacity .12s}figure.tracing [data-tip]:not(.hot){opacity:.4}
svg.spark[data-vals]{cursor:crosshair}
/* accessibility: easier targets, clearer focus, stronger evening text */
.gtick{width:32px!important;height:32px!important;min-height:32px!important}
a:focus-visible,button:focus-visible,summary:focus-visible,input:focus-visible,select:focus-visible,textarea:focus-visible{
outline:2px solid var(--link);outline-offset:2px}
body.evening{--muted:#AEB7C9}
@media (prefers-reduced-motion:reduce){*{scroll-behavior:auto!important}}
@media (pointer:coarse){.btn,button,input[type=text],input:not([type]),input[type=number],select{min-height:44px}
form.asklog button{min-height:36px}.iconbtn{width:44px;height:44px}}
"""


# Sign-in: one centred card, a large code field, full-width buttons (thumb-friendly on the phone).
CSS += (".signin{min-height:86vh;display:grid;place-items:center;padding:24px 0}"
        ".signin>.card{display:block;width:100%;max-width:380px;padding:28px 26px;text-align:center}"
        ".signin h1{display:flex;gap:10px;align-items:center;justify-content:center;font-size:1.45rem;margin:0 0 6px}"
        ".signin .muted{margin:6px 0}.signin .flash{margin:10px 0}"
        ".signin #faceid{width:100%;min-height:48px;font-size:16px;margin:16px 0 6px}"
        ".signin .codeform{display:grid;gap:12px;margin:14px 0 10px}"
        ".signin .codeform label{display:grid;gap:8px;font-size:13px;color:var(--muted)}"
        ".signin .codeform input[name=code]{max-width:none;width:100%;box-sizing:border-box;font-size:26px;"
        "letter-spacing:.35em;text-align:center;padding:10px 0 10px .35em;min-height:54px;border:1px solid var(--line);"
        "border-radius:12px;background:transparent;font-variant-numeric:tabular-nums}"
        ".signin .codeform input[name=code]:focus{outline:2px solid var(--link);outline-offset:1px}"
        ".signin .codeform button{width:100%;min-height:46px;font-size:15px;justify-self:stretch}")

def shell(title: str, body: str, mode: str = DAY, session: bool = True) -> str:
    mode = mode if mode in (DAY, EVENING) else DAY
    scheme = "dark" if mode == EVENING else "light"
    return ("<!doctype html><html lang=en><head><meta charset=utf-8>"
            "<meta name=viewport content='width=device-width,initial-scale=1,viewport-fit=cover'>"
            f"<meta name=color-scheme content={scheme}><meta name=theme-color content='{THEME_COLOR[mode]}'>"
            "<meta name=apple-mobile-web-app-capable content=yes><meta name=apple-mobile-web-app-title content=Lares>"
            "<link rel=manifest href=/manifest.webmanifest><link rel=apple-touch-icon href=/static/icon-180.png>"
            f"<title>{html.escape(title)}</title><style>{CSS}</style></head>"
            f"<body class={mode}><div class=wrap>{body}</div>"
            + ("<script src=/static/charts.js defer></script>"
               if "<figure" in body or "data-vals" in body else "")
            + ("<script src=/static/session.js defer></script>" if session else "")
            + "</body></html>")


# Four destinations, the same on every page. Paths stay as they were, so old links keep working.
NAV = (("/", "Today", "today", "other"), ("/finance", "Money", "wallet", "money"),
       ("/health", "Health", "heart", "health"), ("/vault", "Vault", "doc", "other"), ("chat", "Ask", "chat", "people"),
       ("/journal", "Journal", "book", "journal"))
# Pages that live under a destination: (path prefix, destination).
UNDER = (("/finance", "/finance"), ("/splits", "/finance"), ("/journal", "/journal"), ("/checkin", "/journal"),
         ("/reports", "/journal"), ("/health", "/health"), ("/vault", "/vault"), ("/mail", "/"))


def _dest(active: str) -> str:
    if active in ("chat", "/settings", "/passkeys"):
        return active
    for prefix, dest in UNDER:
        if active.startswith(prefix):
            return dest
    return "/" if active == "/" else ""


def signs(size: int = 9) -> str:
    """The brand: the four area signs side by side."""
    four = "".join(mark(k, size) for k in ("money", "health", "people", "journal"))
    return f"<span class=signs aria-hidden=true>{four}</span>"


def header(mode: str, active: str, now: datetime, cfg, home: str = "", chat_url: str = "/chat/") -> str:
    """The top bar on every page, plus the tab bar a phone shows at the bottom.

    home: where the Today app lives ("" = this address); chat_url: where Lares chat (Ask) lives."""
    dest = _dest(active)
    on_chat = active == "chat"
    items = []
    for href, label, ico, area in NAV:
        url = chat_url if href == "chat" else home + href
        cur = " aria-current=page" if href == dest else ""
        items.append((url, label, ico, area, cur))
    nav = "".join(f'<a class=a-{area} href="{html.escape(url)}"{cur}>{icon(ico, 18)}{label}</a>'
                  for url, label, ico, area, cur in items)
    tabs = "".join(f'<a class=a-{area} href="{html.escape(url)}"{cur}>{icon(ico, 23)}<span>{label}</span></a>'
                   for url, label, ico, area, cur in items)
    if mode == DAY:
        flip = (f'<a class=iconbtn href="{html.escape(home)}/?mode=evening" '
                f'title="Day mode until {_clock(cfg.evening_starts)}. Switch to evening now" '
                f'aria-label="Switch to evening mode">{icon("moon", 19)}</a>')
    else:
        flip = (f'<a class=iconbtn href="{html.escape(home)}/?mode=day" '
                f'title="Evening mode until {_clock(cfg.morning_starts)}. Switch to day now" '
                f'aria-label="Switch to day mode">{icon("sun", 19)}</a>')
    gear_cur = " aria-current=page" if dest in ("/settings", "/passkeys") else ""
    gear = (f'<a class=iconbtn href="{html.escape(home)}/settings"{gear_cur} title=Settings aria-label=Settings>'
            f'{icon("gear", 19)}</a>')
    own = chat_url.rstrip("/") if on_chat else home
    asklog = "" if on_chat else (
        f'<form class=asklog id=asklog role=search data-ask="{html.escape(chat_url)}" '
        f'data-log="{html.escape(home)}/log" action="">'
        '<label class=sr for=asklog-q>Ask Lares a question, or log a note</label>'
        '<input id=asklog-q type=text autocomplete=off maxlength=2000 placeholder="Ask or log anything">'
        f'<button type=submit value=find class=find data-find="{html.escape(home)}/search" title="Search everything (⌘K)" '
        f'aria-label="Search everything">{icon("search", 17)}</button>'
        '<button type=submit value=log class=log title="Turn it into a card you can save">Log</button>'
        f'<button type=submit value=ask class=ok title="Open it in Ask, ready to send">Ask</button></form>')
    return (f'<header class=top><a class=brand href="{html.escape(home)}/">{signs()}Lares</a>'
            f'<nav class=nav aria-label=Main>{nav}</nav>{asklog}<div class=tools>{flip}{gear}</div></header>'
            f'<nav class=tabbar aria-label=Main>{tabs}</nav>'
            f'<script src="{html.escape(own)}/static/shell.js" defer></script>')


JOURNAL_TABS = (("/journal", "Write"), ("/checkin", "Check-in"), ("/reports", "Weekly reviews"))
HEALTH_TABS = (("/health", "Checkups"), ("/health/medicines", "Medicines"), ("/health/skin", "Skin &amp; hair"))


def journal_nav(active: str) -> str:
    """The sub-tabs of Journal (Write, Check-in, Weekly reviews) and Health (Checkups, Medicines, Skin & hair)."""
    dest = _dest(active)
    tabs, name = {"/journal": (JOURNAL_TABS, "Journal"), "/health": (HEALTH_TABS, "Health")}.get(dest, ((), ""))
    if not tabs:
        return ""
    links = "".join(f'<a href="{h}"{" aria-current=page" if active == h else ""}>{lbl}</a>' for h, lbl in tabs)
    return f"<nav class=subnav aria-label={name}>{links}</nav>"


# Served by both apps at /static/shell.js (the pages allow only same-origin scripts). The question or note
# travels after "#", so it never reaches a server or its logs, and nothing is sent until you press a button.
SHELL_JS = r"""(function(){
document.querySelectorAll('[data-print]').forEach(function(b){b.addEventListener('click',function(){window.print();});});
(function(){var cols=document.querySelector('.cols');if(!cols)return;
var m=cols.querySelector(':scope>.main'),s=cols.querySelector(':scope>.side');
if(!m||!s)return;var tray=document.createElement('div');tray.className='tray';var home=[];
function bal(){home.slice().reverse().forEach(function(h){
s.insertBefore(h[0],h[1]&&h[1].parentNode===s?h[1]:null);});home=[];if(tray.parentNode)tray.remove();
if(s.offsetTop>m.offsetTop+20)return;m.appendChild(tray);
while(s.offsetHeight>m.offsetHeight+160){var ps=s.querySelectorAll(':scope>section');if(ps.length<3)break;
var p=ps[ps.length-1];home.unshift([p,p.nextSibling]);tray.insertBefore(p,tray.firstChild);}
if(!home.length)tray.remove();}
bal();var t;window.addEventListener('resize',function(){clearTimeout(t);t=setTimeout(bal,150);});})();
var f=document.getElementById('asklog');
if(f){var i=f.querySelector('input');
document.addEventListener('keydown',function(e){if((e.metaKey||e.ctrlKey)&&(e.key==='k'||e.key==='K')){e.preventDefault();i.focus();i.select();}});
f.addEventListener('submit',function(e){e.preventDefault();var t=i.value.trim();
if(e.submitter&&e.submitter.value==='find'){location.href=e.submitter.getAttribute('data-find')+(t?'#s='+encodeURIComponent(t.slice(0,200)):'');return;}
var log=(e.submitter&&e.submitter.value==='log');var m=t.match(/^log[:\s]\s*/i);
if(m){log=true;t=t.slice(m[0].length);}
var base=log?f.getAttribute('data-log'):f.getAttribute('data-ask');
location.href=base+(t?'#'+(log?'t':'q')+'='+encodeURIComponent(t.slice(0,2000)):'');});}
var cur=document.querySelector('.moneynav [aria-current]');
if(cur&&cur.parentElement.scrollWidth>cur.parentElement.clientWidth){var n=cur.parentElement;
n.scrollLeft=cur.offsetLeft-(n.clientWidth-cur.offsetWidth)/2;}
var h=location.hash.match(/^#t=(.*)$/),ta=document.getElementById('jtext');
if(h&&ta){try{ta.value=decodeURIComponent(h[1]);}catch(_){}
history.replaceState(null,'',location.pathname+location.search);ta.focus();}
})();
"""


def _clock(hm: str) -> str:
    t = _hm(hm)
    h = t.hour % 12 or 12
    return f"{h}:{t.minute:02d} {'am' if t.hour < 12 else 'pm'}"


def clock(hm: str) -> str:
    return _clock(hm)


FOOT = (f'<footer class=foot>{icon("shield", 16)}Worked out on your Mac by Lares code, not the model. '
        "Nothing on this page was sent anywhere.</footer>")


def foot(cfg) -> str:
    """The privacy footer, with a short tagline when personality is on."""
    tag = say(cfg, "foot", "")
    return FOOT.replace("</footer>", f" <b>{tag}</b></footer>") if tag else FOOT
