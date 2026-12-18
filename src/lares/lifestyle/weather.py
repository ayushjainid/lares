"""Daily weather for a trip from Open-Meteo (no API key, no account).

Least information: only a validated place name (to geocode it, cached forever after) and
coordinates rounded to 0.1° (about 11 km) plus the dates ever leave the Mac. Because the
model can trigger this, the place name is a potential exfiltration channel, so it must be a
short, plain place name (letters, spaces, hyphens, commas, apostrophes, periods; at most 4
words), new place names are capped per day, and every request is audited.

Trips within 15 days use the forecast; later trips use the same dates last year from the
historical archive as a stand-in for typical weather.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

import httpx

from ..audit import AuditLog
from .store import LifestyleStore

GEOCODE = "https://geocoding-api.open-meteo.com/v1/search"
FORECAST = "https://api.open-meteo.com/v1/forecast"
ARCHIVE = "https://archive-api.open-meteo.com/v1/archive"
PLACE = re.compile(r"^[A-Za-zÀ-ÖØ-öø-ÿ][A-Za-zÀ-ÖØ-öø-ÿ .,'\-]{0,58}$")
MAX_NEW_PLACES_PER_DAY = 10


class WeatherError(RuntimeError):
    pass


@dataclass(frozen=True)
class Place:
    name: str
    country: str
    lat: float
    lon: float


@dataclass(frozen=True)
class Day:
    day: date
    t_max: float
    t_min: float
    precip_mm: float


@dataclass(frozen=True)
class Forecast:
    place: Place
    source: str  # "forecast" | "last_year"
    days: list[Day]

    @property
    def t_min(self) -> float:
        return min(d.t_min for d in self.days)

    @property
    def t_max(self) -> float:
        return max(d.t_max for d in self.days)

    @property
    def wet_days(self) -> int:
        return sum(1 for d in self.days if d.precip_mm >= 1.0)


def normalise_place(raw: str) -> str:
    q = " ".join((raw or "").split())
    if not PLACE.match(q) or len(q.split()) > 4:
        raise WeatherError("destination must be a plain place name like 'Lisbon' or 'Kyoto, Japan'")
    return q.lower()


class WeatherClient:
    def __init__(self, store: LifestyleStore, audit: AuditLog, transport: httpx.BaseTransport | None = None,
                 now=lambda: datetime.now(UTC)):
        self.store, self.audit, self.now = store, audit, now
        self.http = httpx.Client(transport=transport, timeout=15, follow_redirects=False)

    def _get(self, url: str, params: dict) -> dict:
        host = httpx.URL(url).host
        r = self.http.get(url, params=params)
        self.audit.append("weather", "egress", host=host, params=sorted(params))
        r.raise_for_status()
        return r.json()

    def geocode(self, destination: str) -> Place:
        q = normalise_place(destination)
        hit = self.store.cached_geocode(q)
        if hit:
            return Place(hit["name"], hit["country"], hit["lat"], hit["lon"])
        today = self.now().date().isoformat()
        if self.store.count_egress(today, "geocoding") > MAX_NEW_PLACES_PER_DAY:
            raise WeatherError("too many new destinations today; try again tomorrow")
        data = self._get(GEOCODE, {"name": q.split(",")[0].strip(), "count": 5, "language": "en", "format": "json"})
        results = data.get("results") or []
        if "," in q:  # "kyoto, japan": prefer a result in the named country
            want = q.split(",", 1)[1].strip()
            results = [r for r in results if want in str(r.get("country", "")).lower()] or results
        if not results:
            raise WeatherError(f"couldn't find {destination!r}")
        r = results[0]
        place = Place(str(r.get("name")), str(r.get("country", "")), round(float(r["latitude"]), 1),
                      round(float(r["longitude"]), 1))
        self.store.cache_geocode(q, place.name, place.country, place.lat, place.lon, self.now().isoformat())
        return place

    def trip(self, destination: str, start: date, end: date) -> Forecast:
        if end < start or (end - start).days > 60:
            raise WeatherError("trip dates must be in order and at most 60 days long")
        place = self.geocode(destination)
        today = self.now().date()
        daily = "temperature_2m_max,temperature_2m_min,precipitation_sum"
        common = {"latitude": place.lat, "longitude": place.lon, "daily": daily, "timezone": "auto"}
        if start >= today and end <= today + timedelta(days=15):
            data = self._get(FORECAST, {**common, "start_date": start.isoformat(), "end_date": end.isoformat()})
            source = "forecast"
        else:
            ly_start, ly_end = _last_year(start, today), _last_year(end, today)
            data = self._get(ARCHIVE, {**common, "start_date": ly_start.isoformat(), "end_date": ly_end.isoformat()})
            source = "last_year"
        d = data.get("daily") or {}
        days = []
        for i, t in enumerate(d.get("time", [])):
            hi, lo, p = d["temperature_2m_max"][i], d["temperature_2m_min"][i], d["precipitation_sum"][i]
            if hi is None or lo is None:
                continue
            days.append(Day(date.fromisoformat(t), float(hi), float(lo), float(p or 0)))
        if not days:
            raise WeatherError("no weather data for those dates")
        return Forecast(place, source, days)


def _last_year(d: date, today: date) -> date:
    y = d.year - 1
    while date(y, 12, 31) >= today - timedelta(days=5):
        y -= 1
    try:
        return d.replace(year=y)
    except ValueError:  # 29 Feb
        return d.replace(year=y, day=28)
