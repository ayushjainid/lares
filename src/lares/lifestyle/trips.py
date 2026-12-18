"""Find upcoming trips in your calendar, locally, and prepare a packing list a few days ahead.

Calendar sources (read on the Mac only; nothing about your calendar leaves it):
- macOS Calendar via EventKit (`[trips] use_macos_calendar = true`; macOS asks once for access);
- .ics files you export or sync to disk (`[trips] ics_paths = [...]`).

A trip is an event that looks like travel: a flight/train/hotel-style title ("Flight to Lisbon",
"UA 123 SFO-LIS", "Hotel: ..."), or an all-day event of 2+ days with a location outside your
home city. The destination comes from the location field or "to <Place>" in the title, and is
checked to look like a plain place name before it's used for the weather lookup (the only thing
sent anywhere is that place name, rounded coordinates and dates, as with `lares life pack`).

Event titles are untrusted text (invites from others can contain anything): they are cleaned,
never shown to the model as instructions, and never sent out.
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta
from pathlib import Path

from ..cal import ics
from ..cal.ics import Event
from ..textsafe import clean_untrusted
from .weather import WeatherError, normalise_place

TRAVEL = re.compile(r"\b(flight|fly(ing)? to|train to|trip|travel|vacation|holiday|hotel|airbnb|check[- ]in|"
                    r"layover|depart(ure)?|boarding)\b|✈|🛫|\b[A-Z0-9]{2} ?\d{2,4}\b(?= .*[A-Z]{3}\b)", re.IGNORECASE)
TO_PLACE = re.compile(r"\b(?:to|in|at)\s+([A-Z][\w .'-]{1,40}?)(?:\s*[(\-–—,|]|$)")
VIRTUAL = re.compile(r"zoom|meet\.|google meet|teams|webex|facetime|online|virtual|remote|https?://|\bcall\b|"
                     r"\boffice\b|\bhome\b|\bwfh\b", re.IGNORECASE)
IATA_PAIR = re.compile(r"\b[A-Z]{3}\s*[-–>→]\s*([A-Z]{3})\b")


@dataclass
class Trip:
    destination: str
    start: date
    end: date
    source_title: str  # cleaned, untrusted

    def key(self) -> str:
        slug = re.sub(r"[^a-z0-9]+", "-", self.destination.lower()).strip("-")[:40]
        return f"{self.start.isoformat()}-{slug}"


# ---------------------------------------------------------------- .ics reading
def read_ics(path: Path, start: date | None = None, end: date | None = None) -> list[Event]:
    return [e for e in ics.parse(Path(path).read_text(encoding="utf-8", errors="replace"), start, end)
            if e.status != "cancelled"]


# ---------------------------------------------------------------- macOS Calendar (EventKit)
def read_macos_calendar(start: date, end: date, calendars: list[str] | None = None) -> list[Event]:  # pragma: no cover
    """Read events through EventKit. macOS asks for Calendar access the first time."""
    import threading

    import EventKit  # pyobjc-framework-EventKit; macOS only
    from Foundation import NSDate

    store = EventKit.EKEventStore.alloc().init()
    done, granted = threading.Event(), []

    def cb(ok, _err):
        granted.append(bool(ok))
        done.set()

    if hasattr(store, "requestFullAccessToEventsWithCompletion_"):
        store.requestFullAccessToEventsWithCompletion_(cb)
    else:
        store.requestAccessToEntityType_completion_(EventKit.EKEntityTypeEvent, cb)
    done.wait(60)
    if not (granted and granted[0]):
        raise PermissionError("Calendar access not granted (System Settings > Privacy & Security > Calendars)")
    cals = [c for c in store.calendarsForEntityType_(EventKit.EKEntityTypeEvent)
            if not calendars or c.title() in calendars]

    def to_ns(d: date):
        return NSDate.dateWithTimeIntervalSince1970_(datetime.combine(d, datetime.min.time()).timestamp())

    pred = store.predicateForEventsWithStartDate_endDate_calendars_(to_ns(start), to_ns(end + timedelta(days=1)), cals)
    out = []
    for e in store.eventsMatchingPredicate_(pred) or []:
        s = datetime.fromtimestamp(e.startDate().timeIntervalSince1970()).date()
        en = datetime.fromtimestamp(e.endDate().timeIntervalSince1970()).date()
        if e.isAllDay() and en > s:
            en -= timedelta(days=1)
        out.append(Event(clean_untrusted(str(e.title() or ""), 120), s, max(en, s),
                         clean_untrusted(str(e.location() or ""), 120), bool(e.isAllDay())))
    return out


# ---------------------------------------------------------------- detection
def _place(text: str) -> str | None:
    text = text.split("\n")[0]
    text = re.sub(r"\b\d+[\w-]*\b", " ", text)  # street numbers, flight numbers, postcodes
    text = text.split(",")
    candidates = [t.strip() for t in text if t.strip()]
    if not candidates:
        return None
    # "Hotel Avenida, Rua X 12, Lisbon, Portugal" -> prefer the last two parts that look like a city/country
    guess = ", ".join(candidates[-2:]) if len(candidates) >= 2 else candidates[0]
    for g in (guess, candidates[-1]):
        try:
            return normalise_place(g).title()
        except WeatherError:
            continue
    return None


def _city(dest: str) -> str:
    return dest.split(",")[0].strip().lower()


def destination(e: Event) -> str | None:
    if e.location and not VIRTUAL.search(e.location):
        p = _place(e.location)
        if p:
            return p
    m = TO_PLACE.search(e.title)
    if m:
        try:
            return normalise_place(m.group(1).strip()).title()
        except WeatherError:
            pass
    m = IATA_PAIR.search(e.title)
    if m:
        return m.group(1)  # airport code; the geocoder understands most
    return None


def detect(events: list[Event], home: str = "") -> list[Trip]:
    home_l = home.lower().strip()
    trips: list[Trip] = []
    for e in sorted(events, key=lambda e: e.start):
        travel_word = bool(TRAVEL.search(e.title))
        long_away = e.all_day and (e.end - e.start).days >= 1 and bool(e.location) and not VIRTUAL.search(e.location)
        if not (travel_word or long_away):
            continue
        dest = destination(e)
        if not dest or (home_l and home_l in dest.lower()):
            continue
        # merge with an overlapping/adjacent trip to the same place (flight + hotel events)
        for t in trips:
            if _city(t.destination) == _city(dest) and e.start <= t.end + timedelta(days=1):
                t.end = max(t.end, e.end)
                if len(dest) > len(t.destination):
                    t.destination = dest  # "Lisbon, Portugal" is a better weather query than "Lisbon"
                break
        else:
            trips.append(Trip(dest, e.start, e.end, e.title))
    # a return flight home ends the trip: extend each trip to the next "flight" event home
    for t in trips:
        for e in events:
            if e.start > t.start and e.start <= t.start + timedelta(days=30) and TRAVEL.search(e.title):
                d = destination(e)
                if d and home_l and home_l in d.lower():
                    t.end = max(t.end, e.start)
                    break
    return trips


def upcoming(trips: list[Trip], today: date, within_days: int) -> list[Trip]:
    return [t for t in trips if today <= t.start <= today + timedelta(days=within_days)]


# ---------------------------------------------------------------- prepared packing lists
def prepared_path(reports_dir: Path, trip: Trip) -> Path:
    return reports_dir / f"packing-{trip.key()}.md"


def seen_path(data_dir: Path) -> Path:
    return data_dir / "lifestyle" / "trips_seen.json"


def mark_prepared(data_dir: Path, trip: Trip) -> None:
    p = seen_path(data_dir)
    seen = json.loads(p.read_text()) if p.exists() else {}
    seen[trip.key()] = asdict(trip) | {"start": trip.start.isoformat(), "end": trip.end.isoformat()}
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(seen, indent=2, sort_keys=True))


def prepared(data_dir: Path) -> dict:
    p = seen_path(data_dir)
    return json.loads(p.read_text()) if p.exists() else {}


def prepare(settings, today: date, events: list[Event], weather, notify: bool = False) -> list[Trip]:
    """Write a packing list for each trip starting within `lead_days` that doesn't have one yet."""
    from ..audit import AuditLog
    from . import wardrobe as W

    cfg = settings.trips
    done = prepared(settings.data_dir)
    made = []
    for t in upcoming(detect(events, cfg.home), today, cfg.lead_days):
        if t.key() in done:
            continue
        fc = weather.trip(t.destination, t.start, t.end)
        plan = W.plan(W.load_items(settings.wardrobe_path), W.load_preferences(settings.preferences_path), fc,
                      t.start, t.end, [], cfg.level, cfg.bag)
        settings.reports_dir.mkdir(parents=True, exist_ok=True)
        prepared_path(settings.reports_dir, t).write_text(
            f"# Packing: {t.destination}, {t.start:%a %d %b} to {t.end:%a %d %b}\n\n"
            f"_Found in your calendar ({cfg.level} packing). Ask your assistant to adjust it, e.g. 'make it "
            f"carry-on only'._\n\n" + W.render_markdown(plan), encoding="utf-8")
        mark_prepared(settings.data_dir, t)
        made.append(t)
    AuditLog(settings.audit_log_path).append("lifestyle", "trips_checked", events=len(events), prepared=len(made))
    if notify and made:
        from ..notify import send

        send(settings, "trip_packing", len(made))
    return made


def read_events(settings, today: date) -> list[Event]:
    cfg = settings.trips
    events: list[Event] = []
    for raw in cfg.ics_paths:
        path = Path(raw).expanduser()
        if path.is_file():
            events += read_ics(path, today - timedelta(days=1), today + timedelta(days=400))
    from ..cal.google import synced_files

    for path in synced_files(settings.data_dir):  # Google Calendar (and invites accepted from email)
        events += read_ics(path, today - timedelta(days=1), today + timedelta(days=120))
    if cfg.use_macos_calendar:
        events += read_macos_calendar(today, today + timedelta(days=max(cfg.lead_days, 30)),
                                      list(cfg.calendars) or None)
    return events
