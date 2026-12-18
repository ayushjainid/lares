"""A short written brief at the top of Today: a morning one, and an evening reflection with one prompt.

Code first compares today's numbers with the last snapshot (changes.py) so the brief leads with what
changed; then it gathers the facts (what needs you, your momentum, this week's goals, today's calendar, one thing
Lares noticed); the local model writes three or four sentences from them, checked by `narrate.checked`.
Each fact keeps a link, so every line on the page goes back to where it came from. Saved per day on this
Mac (data/brief/), written once in the morning by launchd and otherwise on first view.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from datetime import date, timedelta

from . import goals as G
from . import narrate
from .config import Settings
from .localmodel import Asker
from .textsafe import clean_untrusted

MORNING, EVENING = "morning", "evening"
SENSITIVE = ("Health", "Wellbeing", "People")


@dataclass
class Fact:
    text: str
    link: str = ""


@dataclass
class Brief:
    day: str
    kind: str
    sentences: list[str]
    facts: list[Fact] = field(default_factory=list)
    question: str = ""
    via: str = "code"  # model | code
    changes: list[Fact] = field(default_factory=list)  # what changed since the last snapshot, shown first


def _calendar_today(settings: Settings, day: date) -> list[str]:
    try:
        from .lifestyle.trips import read_events

        evs = [e for e in read_events(settings, day) if e.start <= day <= e.end]
    except Exception:  # noqa: BLE001 - no calendar is fine
        return []
    return [clean_untrusted(e.title, 60) for e in evs[:4] if e.title]


def changed(settings: Settings, day: date, t=None, keep: bool = True) -> list[Fact]:
    """What changed since the last snapshot (see changes.py), as facts with links."""
    from . import changes as CH

    try:
        return [Fact(clean_untrusted(c.text, 200), c.link) for c in CH.since_last(settings, day, t, keep)[:5]]
    except Exception:  # noqa: BLE001 - the brief still works without the comparison
        return []


def facts(settings: Settings, day: date, kind: str = MORNING, t=None) -> list[Fact]:
    from . import today as T

    t = t if t is not None else T.build(settings, day)
    out: list[Fact] = []
    now_items = [i for i in t.section(T.NOW) if i.area != "System"]  # Mac problems have their own strip

    def name(i) -> str:  # health and wellbeing items are named only by area, never quoted, in the brief
        return f"a {i.area.lower()} item" if i.area in SENSITIVE else i.title

    if now_items:
        first = name(now_items[0]).split(":")[0][:70]
        more = f" and {len(now_items) - 1} more" if len(now_items) > 1 else ""
        out.append(Fact(f"Needs you today: {first}{more}", now_items[0].link or "/"))
    else:
        out.append(Fact("Nothing urgent needs you today", "/"))
    if kind == MORNING:
        week = [i for i in t.section(T.WEEK) if i.area != "System"]
        if week:
            out.append(Fact(f"Later this week: {name(week[0]).split(':')[0][:70]}"
                            + (f" and {len(week) - 1} more" if len(week) > 1 else ""), week[0].link or "/"))
        for title in _calendar_today(settings, day):
            out.append(Fact(f"On your calendar today: {title}", "/"))
    for p in T.momentum(settings, day)[:5]:
        out.append(Fact(f"{p.area}: {p.label} {p.value}" + (f" ({p.note})" if p.note else ""), ""))
    gs = G.week(settings, G.active(settings, day))
    if gs:
        done = sum(g["done"] for g in gs)
        out.append(Fact(f"Weekly goals: {done} of {len(gs)} done; open: " + "; ".join(g["text"] for g in gs
                                                                                     if not g["done"])[:200],
                        "/review/week"))
    try:
        from . import insights

        top = insights.ranked(settings, day)[:1]
        if top:
            out.append(Fact(f"Noticed: {top[0].title}", "/noticed"))
    except Exception:  # noqa: BLE001, S110 - insights are optional
        pass
    return [Fact(clean_untrusted(f.text, 280), f.link) for f in out]


def _fallback(fs: list[Fact], kind: str, ch: list[Fact] | None = None) -> list[str]:
    lines = [f.text.rstrip(".") + "." for f in ((ch or [])[:2] + fs)[:2]]
    return lines or (["A quiet morning. Nothing needs you yet."] if kind == MORNING else ["A quiet day."])


QUESTIONS = ("What gave you energy today?", "What's one thing worth remembering from today?",
             "What would make tomorrow a little easier?", "Who did you enjoy time with today?")


def write(settings: Settings, day: date, kind: str, ask: Asker | None, save: bool = True) -> Brief:
    from . import today as T

    t = T.build(settings, day)
    ch = changed(settings, day, t, keep=save)
    fs = facts(settings, day, kind, t)
    texts = [f"Changed: {f.text}" for f in ch] + [f.text for f in fs]
    lead = ("Start with what changed (the 'Changed:' facts), then what's ahead. " if ch else "")
    if kind == MORNING:
        out = narrate.narrate(ask, lead + "Write a 3-4 sentence morning brief for the owner's day.", texts, 4)
    else:
        out = narrate.narrate(ask, lead + "Write 2-3 sentences looking back on the owner's day, then one short "
                              "reflection question for their journal.", texts, 3,
                              {"question": {"type": "string"}})
    b = Brief(day.isoformat(), kind, _fallback(fs, kind, ch), fs, changes=ch)
    if out:
        b.sentences, b.via = out["sentences"], "model"
        q = clean_untrusted(str(out.get("question") or ""), 160).strip()
        if kind == EVENING and q.endswith("?") and narrate.checked([q], texts, 1, 140):
            b.question = q
    if kind == EVENING and not b.question:
        b.question = QUESTIONS[day.toordinal() % len(QUESTIONS)]
    if save:
        _save(settings, b)
    return b


def _path(settings: Settings, day: date, kind: str):
    return settings.data_dir / "brief" / f"{day.isoformat()}-{kind}.json"


def _save(settings: Settings, b: Brief) -> None:
    p = _path(settings, date.fromisoformat(b.day), b.kind)
    p.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    p.write_text(json.dumps(asdict(b), indent=1), encoding="utf-8")
    for old in p.parent.glob("*.json"):  # keep two weeks
        try:
            if date.fromisoformat(old.name[:10]) < date.fromisoformat(b.day) - timedelta(days=14):
                old.unlink()
        except ValueError:
            continue


def cached(settings: Settings, day: date, kind: str) -> Brief | None:
    try:
        raw = json.loads(_path(settings, day, kind).read_text(encoding="utf-8"))
        raw["facts"] = [Fact(**f) for f in raw.get("facts", [])]
        raw["changes"] = [Fact(**f) for f in raw.get("changes", [])]
        return Brief(**raw)
    except (OSError, ValueError, TypeError):
        return None


_WRITING: set[str] = set()


def ensure(settings: Settings, day: date, kind: str, ask: Asker | None) -> tuple[Brief, bool]:
    """(brief to show now, whether a fuller one is being written). Writes in a background thread once a day."""
    b = cached(settings, day, kind)
    if b is not None:
        return b, False
    quick = write(settings, day, kind, None, save=False)
    key = f"{day}-{kind}"
    if ask is None:
        return quick, False
    if key not in _WRITING:
        import threading

        _WRITING.add(key)

        def run():
            try:
                write(settings, day, kind, ask)
                from . import insights

                insights.reworded(settings, insights.ranked(settings, day)[:3], ask)
            except Exception:  # noqa: BLE001, S110 - the code-written brief stays on the page
                pass
            finally:
                _WRITING.discard(key)

        threading.Thread(target=run, name="lares-brief", daemon=True).start()
    return quick, True
