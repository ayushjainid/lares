"""A tiny offline stand-in for Ollama's /api/embed and /api/show, for tests and development.

Embeddings are hashed bags of words with a few synonym groups folded together, so "plane seat"
lands near "aisle seats on flights". Good enough to test ranking and plumbing; not a real model.
"""

from __future__ import annotations

import hashlib
import json
import re

import httpx
import numpy as np

DIM = 96
SYNONYMS = [
    {"flight", "flights", "plane", "airline", "fly", "flying", "aisle"},
    {"seat", "seats", "seating"},
    {"electricity", "electric", "power", "energy", "utility", "kwh"},
    {"bill", "invoice", "due", "payment", "amount"},
    {"insurance", "policy", "coverage", "deductible", "premium", "renters"},
    {"lease", "rent", "landlord", "apartment", "renew", "renewal"},
    {"car", "auto", "oil", "tire", "brake", "service"},
    {"sad", "low", "down", "tired", "exhausted", "drained", "lonely"},
    {"happy", "great", "joy", "good", "calm", "grateful"},
    {"food", "eat", "meal", "dinner", "lunch", "shellfish", "allergic", "allergy"},
    {"passport", "travel", "trip", "visa"},
    {"doctor", "hospital", "clinic", "discharge", "pneumonia", "medical"},
]
WORD = re.compile(r"[a-z0-9]+")


def _bucket(word: str) -> int:
    for i, group in enumerate(SYNONYMS):
        if word in group:
            return i
    return len(SYNONYMS) + int(hashlib.sha256(word.encode()).hexdigest(), 16) % (DIM - len(SYNONYMS))


def fake_embed(text: str) -> list[float]:
    v = np.zeros(DIM, dtype=np.float32)
    for w in WORD.findall(text.lower()):
        if len(w) > 2:
            v[_bucket(w)] += 1.0
    n = float(np.linalg.norm(v)) or 1.0
    return (v / n).tolist()


def fake_ollama_transport(remote: bool = False, calls: list | None = None) -> httpx.MockTransport:
    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.host not in ("127.0.0.1", "localhost"):
            raise AssertionError("embeddings must stay on this Mac")
        body = json.loads(req.content or b"{}")
        if calls is not None:
            calls.append((req.url.path, body))
        if req.url.path == "/api/show":
            return httpx.Response(200, json={"remote_host": "cloud-host"} if remote else
                                  {"details": {"family": "fake"}})
        if req.url.path == "/api/embed":
            inputs = body["input"] if isinstance(body["input"], list) else [body["input"]]
            return httpx.Response(200, json={"model": body["model"], "embeddings": [fake_embed(t) for t in inputs]})
        return httpx.Response(404)
    return httpx.MockTransport(handler)
