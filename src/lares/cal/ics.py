"""A small .ics reader (no dependency): events with local times, repeating events expanded in a window.

Handles what Google Calendar, Apple Calendar and email invites produce: folded lines, all-day and timed
events, TZID / UTC / floating times (shown in the Mac's time zone), RRULE with FREQ DAILY/WEEKLY/MONTHLY/
YEARLY, INTERVAL, COUNT, UNTIL, BYDAY (incl. "2TU" / "-1FR" for monthly), BYMONTHDAY, EXDATE, and moved
or cancelled instances (RECURRENCE-ID). Titles and places are untrusted text (anyone can invite you), so
they're cleaned and capped; nothing here acts on them.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta, tzinfo
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from ..textsafe import clean_untrusted

MAX_INSTANCES = 400
DAYS = ("MO", "TU", "WE", "TH", "FR", "SA", "SU")


@dataclass
class Event:
    title: str
    start: date
    end: date  # inclusive
    location: str = ""
    all_day: bool = False
    time: str = ""  # "09:30" local start time for timed events
    end_time: str = ""
    uid: str = ""  # hashed by callers before it's stored anywhere
    status: str = ""  # "", "tentative" or "cancelled"
    method: str = ""  # REQUEST / CANCEL for invites in email
    organizer: str = ""  # display name only (cleaned), never an address


def unfold(text: str) -> list[str]:
    out: list[str] = []
    for line in text.replace("\r\n", "\n").split("\n"):
        if line[:1] in (" ", "\t") and out:
            out[-1] += line[1:]
        else:
            out.append(line)
    return out


def _text(v: str) -> str:
    return v.replace("\\n", " ").replace("\\N", " ").replace("\\,", ",").replace("\\;", ";").replace("\\\\", "\\")


def local_tz() -> tzinfo:
    return datetime.now().astimezone().tzinfo or UTC


def _when(value: str, params: str, tz: tzinfo) -> tuple[datetime, bool]:
    """(local naive datetime, all-day) from a DTSTART/DTEND value and its parameters."""
    v = value.strip()
    if re.fullmatch(r"\d{8}", v) or "VALUE=DATE" in params.upper() and len(v) == 8:
        return datetime.strptime(v, "%Y%m%d"), True
    dt = datetime.strptime(v[:15], "%Y%m%dT%H%M%S")
    if v.endswith("Z"):
        return dt.replace(tzinfo=UTC).astimezone(tz).replace(tzinfo=None), False
    m = re.search(r"TZID=([^;:]+)", params)
    if m:
        try:
            return dt.replace(tzinfo=ZoneInfo(m.group(1).strip('"'))).astimezone(tz).replace(tzinfo=None), False
        except (ZoneInfoNotFoundError, ValueError):
            pass
    return dt, False  # floating: wall-clock time as written


def _rule(v: str) -> dict[str, str]:
    return dict(p.split("=", 1) for p in v.split(";") if "=" in p)


def _nth_weekday(year: int, month: int, wd: int, n: int) -> date | None:
    first = date(year, month, 1)
    nxt = date(year + (month == 12), month % 12 + 1, 1)
    days = [first + timedelta(days=i) for i in range((nxt - first).days) if (first + timedelta(days=i)).weekday() == wd]
    if not days or abs(n) > len(days) or n == 0:
        return None
    return days[n - 1] if n > 0 else days[n]


def _starts(first: datetime, rule: dict[str, str], tz: tzinfo, until_window: date):
    """Start datetimes of a repeating event, in order, from its first one."""
    freq = rule.get("FREQ", "").upper()
    step = max(1, int(rule.get("INTERVAL", "1") or 1)) if rule.get("INTERVAL", "1").isdigit() else 1
    count = int(rule["COUNT"]) if rule.get("COUNT", "").isdigit() else None
    until = None
    if rule.get("UNTIL"):
        try:
            until = _when(rule["UNTIL"], "", tz)[0]
        except ValueError:
            until = None
    byday = [d.strip().upper() for d in rule.get("BYDAY", "").split(",") if d.strip()]
    bymd = [int(x) for x in rule.get("BYMONTHDAY", "").split(",") if re.fullmatch(r"-?\d{1,2}", x.strip())]
    made = 0

    def ok(dt: datetime) -> bool:
        return (until is None or dt <= until) and (count is None or made < count)

    t = first.time()
    if freq == "DAILY":
        d = first
        while ok(d) and d.date() <= until_window and made < MAX_INSTANCES:
            yield d
            made += 1
            d += timedelta(days=step)
    elif freq == "WEEKLY":
        wds = sorted({DAYS.index(x[-2:]) for x in byday if x[-2:] in DAYS}) or [first.weekday()]
        week = first.date() - timedelta(days=first.weekday())
        while week <= until_window and made < MAX_INSTANCES:
            for wd in wds:
                d = datetime.combine(week + timedelta(days=wd), t)
                if d < first:
                    continue
                if not ok(d) or d.date() > until_window:
                    return
                yield d
                made += 1
            week += timedelta(weeks=step)
    elif freq in ("MONTHLY", "YEARLY"):
        y, mo = first.year, first.month
        while date(y, mo, 1) <= until_window and made < MAX_INSTANCES:
            cands: list[date] = []
            if freq == "YEARLY" and mo != first.month:
                pass
            elif byday and freq == "MONTHLY":
                for x in byday:
                    m = re.fullmatch(r"([+-]?\d)?(MO|TU|WE|TH|FR|SA|SU)", x)
                    if m:
                        n = int(m.group(1) or 1)
                        d0 = _nth_weekday(y, mo, DAYS.index(m.group(2)), n)
                        if d0:
                            cands.append(d0)
            else:
                for md in bymd or [first.day]:
                    try:
                        nxt = date(y + (mo == 12), mo % 12 + 1, 1)
                        cands.append(date(y, mo, md) if md > 0 else nxt + timedelta(days=md))
                    except ValueError:
                        continue
            for d0 in sorted(cands):
                d = datetime.combine(d0, t)
                if d < first:
                    continue
                if not ok(d) or d0 > until_window:
                    return
                yield d
                made += 1
            if freq == "YEARLY":
                y += step
            else:
                mo += step
                while mo > 12:
                    y, mo = y + 1, mo - 12
    else:
        yield first


def parse(text: str, start: date | None = None, end: date | None = None, tz: tzinfo | None = None) -> list[Event]:
    """Events overlapping [start, end] (all events when no window is given), repeating ones expanded."""
    tz = tz or local_tz()
    lo, hi = start or date.min, end or date.max
    raw: list[dict[str, tuple[str, str]]] = []
    method, cur = "", None
    for line in unfold(text):
        up = line.upper()
        if up.startswith("METHOD:") and cur is None:
            method = line.split(":", 1)[1].strip().upper()[:10]
        if up == "BEGIN:VEVENT":
            cur = {"EXDATE": ("", "")}
        elif up == "END:VEVENT" and cur is not None:
            raw.append(cur)
            cur = None
        elif cur is not None and ":" in line:
            head, value = line.split(":", 1)
            name, _, params = head.partition(";")
            name = name.upper()
            if name == "EXDATE":
                cur["EXDATE"] = (cur["EXDATE"][0] + "," + value, params)
            else:
                cur.setdefault(name, (value, params))
    moved = {(e.get("UID", ("", ""))[0], e["RECURRENCE-ID"][0][:8]) for e in raw if "RECURRENCE-ID" in e}
    out: list[Event] = []
    for e in raw:
        if "DTSTART" not in e:
            continue
        try:
            s, all_day = _when(e["DTSTART"][0], e["DTSTART"][1], tz)
            if "DTEND" in e:
                en = _when(e["DTEND"][0], e["DTEND"][1], tz)[0]
            elif "DURATION" in e:
                m = re.fullmatch(r"P(?:(\d+)W)?(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?)?", e["DURATION"][0].strip())
                g = [int(x or 0) for x in (m.groups() if m else ())] or [0, 0, 0, 0]
                en = s + timedelta(weeks=g[0], days=g[1], hours=g[2], minutes=g[3])
            else:
                en = s + (timedelta(days=1) if all_day else timedelta())
        except ValueError:
            continue
        length = en - s
        uid = e.get("UID", ("", ""))[0][:200]
        status = e.get("STATUS", ("", ""))[0].strip().lower()
        title = clean_untrusted(_text(e.get("SUMMARY", ("", ""))[0]), 120)
        place = clean_untrusted(_text(e.get("LOCATION", ("", ""))[0]), 120)
        org = e.get("ORGANIZER", ("", ""))
        org_name = clean_untrusted(re.search(r'CN="?([^";:]+)', org[1]).group(1), 60) if "CN=" in org[1] else ""
        ex = {x.strip()[:8] for x in e["EXDATE"][0].split(",") if x.strip()}
        if "RRULE" in e and "RECURRENCE-ID" not in e:
            starts = _starts(s, _rule(e["RRULE"][0]), tz, hi)
        else:
            starts = iter([s])
        for st in starts:
            key = st.strftime("%Y%m%d")
            if key in ex or ("RRULE" in e and (uid, key) in moved and st != s):
                continue
            fin = st + length
            last = fin.date() - timedelta(days=1) if all_day and fin.date() > st.date() else fin.date()
            if fin.date() > st.date() and not all_day and fin.time() == datetime.min.time():
                last = fin.date() - timedelta(days=1)
            last = max(last, st.date())
            if last < lo or st.date() > hi:
                continue
            out.append(Event(title, st.date(), last, place, all_day,
                             "" if all_day else st.strftime("%H:%M"), "" if all_day else fin.strftime("%H:%M"),
                             uid, "cancelled" if status == "cancelled" else "tentative" if status == "tentative" else "",
                             method, org_name))
    out.sort(key=lambda x: (x.start, x.time, x.title))
    return out
