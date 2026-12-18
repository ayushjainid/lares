"""Receiver for Health Auto Export (iOS) REST automations.

Health Auto Export on the iPhone POSTs JSON to https://<mac>.<tailnet>.ts.net:8444/ingest
(via `tailscale serve`), with an `Authorization: Bearer <token>` header you configure in
the app. The token lives in the Keychain ("health_ingest_token").

Least information: only the metrics Lares actually uses are kept, as one value per day.
Everything else in the payload (heart-rate samples, location routes, ECGs, cycle data,
symptoms...) is counted and discarded, never written to disk.
"""

from __future__ import annotations

import json
import secrets
from collections import defaultdict
from dataclasses import dataclass, field

from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse
from starlette.routing import Route

from ..audit import AuditLog
from ..config import Settings
from .store import HealthStore

INGEST_TOKEN = "health_ingest_token"  # noqa: S105 (Keychain item name, not a secret)

# HAE metric name -> (stored metric, how to combine samples within a day)
KEEP = {
    "resting_heart_rate": ("resting_heart_rate", "mean"),
    "heart_rate_variability": ("heart_rate_variability", "mean"),
    "step_count": ("steps", "sum"),
    "weight_body_mass": ("body_mass_kg", "last"),
    "body_mass": ("body_mass_kg", "last"),
    "vo2_max": ("vo2_max", "last"),
    "sleep_analysis": ("sleep_hours", "sum"),
}
LB_TO_KG = 0.45359237


@dataclass
class IngestResult:
    stored: int = 0
    ignored_metrics: dict[str, int] = field(default_factory=dict)
    skipped_samples: int = 0


def _sample_value(name: str, sample: dict, units: str | None) -> float | None:
    if name == "sleep_analysis":
        for k in ("totalSleep", "asleep"):
            if isinstance(sample.get(k), (int, float)):
                return float(sample[k])
        parts = [sample.get(k) for k in ("core", "deep", "rem")]
        return float(sum(parts)) if all(isinstance(p, (int, float)) for p in parts) else None
    for k in ("qty", "Avg", "avg"):
        if isinstance(sample.get(k), (int, float)):
            v = float(sample[k])
            if name in ("weight_body_mass", "body_mass") and (units or "").lower() in ("lb", "lbs"):
                v *= LB_TO_KG
            return v
    return None


def parse_payload(payload: dict) -> tuple[dict[tuple[str, str], float], IngestResult]:
    res = IngestResult()
    buckets: dict[tuple[str, str], list[float]] = defaultdict(list)
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, dict):
        raise ValueError("expected a Health Auto Export JSON payload with a top-level 'data' object")
    for section, items in data.items():
        if section != "metrics":
            res.ignored_metrics[section] = len(items) if isinstance(items, list) else 1
            continue
        for m in items or []:
            name = str(m.get("name", ""))
            if name not in KEEP:
                res.ignored_metrics[name] = len(m.get("data") or [])
                continue
            for sample in m.get("data") or []:
                day = str(sample.get("date", ""))[:10]
                v = _sample_value(name, sample, m.get("units"))
                if len(day) != 10 or v is None:
                    res.skipped_samples += 1
                    continue
                buckets[(day, KEEP[name][0])].append(v)
    combine = {metric: how for metric, how in KEEP.values()}
    daily = {}
    for (day, metric), vals in buckets.items():
        how = combine[metric]
        daily[(day, metric)] = sum(vals) if how == "sum" else vals[-1] if how == "last" else sum(vals) / len(vals)
    return daily, res


def ingest(store: HealthStore, payload: dict) -> IngestResult:
    daily, res = parse_payload(payload)
    for (day, metric), value in daily.items():
        store.upsert_metric(day, metric, round(value, 2), None, "health_auto_export")
        res.stored += 1
    return res


def create_receiver(settings: Settings, token: str, store: HealthStore | None = None) -> Starlette:
    if len(token) < 24:
        raise ValueError("ingest token too short; run `lares health set-token`")
    store = store or HealthStore(settings.health_db_path)
    audit = AuditLog(settings.audit_log_path)
    limit = settings.health.max_payload_mb * 1024 * 1024

    async def ingest_route(request: Request):
        auth = request.headers.get("authorization", "")
        if not secrets.compare_digest(auth.encode(), f"Bearer {token}".encode()):
            audit.append("health-receiver", "ingest_refused", reason="bad token")
            return PlainTextResponse("unauthorized", status_code=401)
        if int(request.headers.get("content-length") or 0) > limit:
            return PlainTextResponse("payload too large", status_code=413)
        body = await request.body()
        if len(body) > limit:
            return PlainTextResponse("payload too large", status_code=413)
        try:
            res = ingest(store, json.loads(body))
        except (ValueError, json.JSONDecodeError) as exc:
            return PlainTextResponse(f"bad payload: {exc}", status_code=400)
        audit.append("health-receiver", "ingest", stored=res.stored, skipped=res.skipped_samples,
                     ignored=sum(res.ignored_metrics.values()))
        return JSONResponse({"stored": res.stored, "ignored": res.ignored_metrics})

    async def healthz(request: Request):
        return PlainTextResponse("ok")

    return Starlette(routes=[Route("/ingest", ingest_route, methods=["POST"]), Route("/healthz", healthz)],
                     middleware=[Middleware(TrustedHostMiddleware, allowed_hosts=settings.approval.allowed_hosts)])
