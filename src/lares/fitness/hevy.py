"""Read-only Hevy sync: pulls workouts into the local health store.

Only GET requests are ever made, only to api.hevyapp.com (or a localhost fake). The
API key (Hevy Pro: hevy.com/settings?developer) lives in the Keychain as "hevy_api_key".
First run backfills every workout; later runs ask for events since the last sync.

The events endpoint path and response shape follow Hevy's published OpenAPI as described
by third-party clients; they were not verifiable against the official docs, so parsing is
deliberately tolerant and unknown event types are counted, not guessed at.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from urllib.parse import urlparse

import httpx

from ..audit import AuditLog
from ..config import Settings
from ..health.store import HealthStore

HEVY_API_KEY = "hevy_api_key"
STATE_KEY = "hevy_since"
ALLOWED = {"api.hevyapp.com"}
LOOPBACK = {"127.0.0.1", "localhost", "::1"}


class HevyError(RuntimeError):
    pass


def check_base_url(url: str) -> str:
    u = urlparse(url)
    if (u.scheme == "https" and u.hostname in ALLOWED) or (u.scheme == "http" and u.hostname in LOOPBACK):
        return url.rstrip("/")
    raise HevyError(f"refusing Hevy base URL {url!r}: only https://api.hevyapp.com or localhost")


class HevyClient:
    def __init__(self, base_url: str, api_key: str, transport: httpx.BaseTransport | None = None,
                 page_delay: float = 0.3):
        if not api_key:
            raise HevyError("no Hevy API key: run `lares fitness set-key`")
        self.base = check_base_url(base_url)
        self.client = httpx.Client(transport=transport, timeout=30, follow_redirects=False,
                                   headers={"api-key": api_key, "accept": "application/json"})
        self.page_delay = page_delay

    def _get(self, path: str, params: dict) -> dict:
        r = self.client.get(f"{self.base}{path}", params=params)
        if r.status_code == 401:
            raise HevyError("Hevy rejected the API key (is Hevy Pro active?)")
        if r.status_code == 429:
            raise HevyError("Hevy rate limit reached; will retry next sync")
        if r.status_code == 404 and params.get("page", 1) > 1:
            return {}
        r.raise_for_status()
        return r.json()

    def _pages(self, path: str, key: str, params: dict):
        page = 1
        while True:
            data = self._get(path, {**params, "page": page, "pageSize": 10})
            yield from data.get(key, []) or []
            if page >= int(data.get("page_count") or 1):
                return
            page += 1
            time.sleep(self.page_delay)

    def all_workouts(self):
        return self._pages("/v1/workouts", "workouts", {})

    def events_since(self, since: str):
        return self._pages("/v1/workouts/events", "events", {"since": since})


@dataclass
class SyncResult:
    mode: str
    upserted: int = 0
    deleted: int = 0
    unknown_events: int = 0
    since: str = ""
    errors: list[str] = field(default_factory=list)


def sync(settings: Settings, store: HealthStore | None = None, client: HevyClient | None = None,
         now: datetime | None = None) -> SyncResult:
    from ..broker.secrets import get_secret

    store = store or HealthStore(settings.health_db_path)
    client = client or HevyClient(settings.fitness.hevy_base_url, get_secret(settings, HEVY_API_KEY) or "")
    started = (now or datetime.now(UTC)).strftime("%Y-%m-%dT%H:%M:%SZ")
    since = store.get_state(STATE_KEY)
    res = SyncResult("events" if since else "backfill", since=since or "")
    try:
        if since:
            for ev in client.events_since(since):
                kind = ev.get("type")
                if kind == "updated" and isinstance(ev.get("workout"), dict):
                    store.upsert_workout(ev["workout"], "hevy")
                    res.upserted += 1
                elif kind == "deleted" and ev.get("id"):
                    store.delete_workout(str(ev["id"]))
                    res.deleted += 1
                else:
                    res.unknown_events += 1
        else:
            for w in client.all_workouts():
                store.upsert_workout(w, "hevy")
                res.upserted += 1
        store.set_state(STATE_KEY, started)
        store.set_state("hevy_synced_at", started)
    except (HevyError, httpx.HTTPError) as exc:
        res.errors.append(str(exc))
    AuditLog(settings.audit_log_path).append(
        "fitness", "hevy_sync", mode=res.mode, upserted=res.upserted, deleted=res.deleted,
        unknown_events=res.unknown_events, ok=not res.errors, destination="api.hevyapp.com")
    return res
