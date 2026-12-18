"""Local models through Ollama on this Mac: list them, and stream replies with tool calls.

Loopback only. Cloud models (names ending in -cloud, or anything Ollama reports as remote) and
embedding-only models are left out of the list and refused if asked for by name.
"""

from __future__ import annotations

import json
import time
from collections.abc import AsyncIterator
from dataclasses import dataclass
from urllib.parse import urlparse

import httpx

from ..privacy import is_cloud_model_name

LOOPBACK = {"127.0.0.1", "localhost", "::1"}


class ChatModelError(RuntimeError):
    pass


@dataclass(frozen=True)
class ModelInfo:
    name: str
    tools: bool
    vision: bool
    size_gb: float
    family: str
    thinking: bool = False  # the model can reason before answering (Ollama's "thinking" capability)

    def public(self) -> dict:
        return {"name": self.name, "tools": self.tools, "vision": self.vision, "size_gb": self.size_gb,
                "family": self.family}


@dataclass(frozen=True)
class RequestOptions:
    """What Lares sends with every chat request, so nothing falls back to Ollama's own defaults.

    num_ctx: without it Ollama may size the context (and its memory) to the model's maximum.
    keep_alive: keep the model loaded between turns, so a reply doesn't wait for a reload.
    """
    num_ctx: int = 16384
    keep_alive: str = "30m"

    def body(self, model: ModelInfo, think: bool | None) -> dict:
        out: dict = {"options": {"num_ctx": self.num_ctx}, "keep_alive": self.keep_alive}
        if model.thinking and think is not None:  # only thinking models accept the flag
            out["think"] = think
        return out


class Ollama:
    def __init__(self, base_url: str = "http://127.0.0.1:11434", transport: httpx.BaseTransport | None = None,
                 async_transport: httpx.AsyncBaseTransport | None = None):
        u = urlparse(base_url)
        if u.scheme != "http" or u.hostname not in LOOPBACK or u.username:
            raise ChatModelError("Lares chat only talks to Ollama on this Mac (http://127.0.0.1:11434)")
        self.base = base_url.rstrip("/")
        self.http = httpx.Client(transport=transport, timeout=30, follow_redirects=False)
        self.slow = httpx.Client(transport=transport, timeout=300, follow_redirects=False)
        self.async_transport = async_transport if async_transport is not None else transport
        self._cache: tuple[float, list[ModelInfo]] | None = None

    def _post(self, path: str, body: dict) -> dict:
        try:
            r = self.http.post(f"{self.base}{path}", json=body)
        except httpx.HTTPError:
            raise ChatModelError("couldn't reach Ollama on this Mac (is it running?)") from None
        if r.status_code != 200:
            raise ChatModelError(f"Ollama returned HTTP {r.status_code}")
        return r.json()

    def models(self, refresh: bool = False) -> list[ModelInfo]:
        if self._cache and not refresh and time.monotonic() - self._cache[0] < 60:
            return self._cache[1]
        try:
            r = self.http.get(f"{self.base}/api/tags")
        except httpx.HTTPError:
            raise ChatModelError("couldn't reach Ollama on this Mac (is it running?)") from None
        if r.status_code != 200:
            raise ChatModelError(f"Ollama returned HTTP {r.status_code}")
        out = []
        for m in r.json().get("models") or []:
            name = str(m.get("name") or m.get("model") or "")
            if not name or is_cloud_model_name(name) or m.get("remote_host") or m.get("remote_model"):
                continue
            show = self._post("/api/show", {"model": name})
            if show.get("remote_host") or show.get("remote_model"):
                continue
            caps = set(show.get("capabilities") or ["completion"])
            if "completion" not in caps:  # embedding models
                continue
            out.append(ModelInfo(name.removesuffix(":latest"),
                                 "tools" in caps, "vision" in caps, round(int(m.get("size") or 0) / 1e9, 1),
                                 str((m.get("details") or {}).get("family") or ""), "thinking" in caps))
        out.sort(key=lambda x: x.name)
        self._cache = (time.monotonic(), out)
        return out

    def get(self, name: str) -> ModelInfo:
        for m in self.models():
            if m.name == name:
                return m
        raise ChatModelError(f"{name!r} isn't a local model on this Mac")

    def complete_json(self, model: str, messages: list[dict], schema: dict,
                      opts: RequestOptions | None = None) -> dict:
        """One non-streamed reply constrained to a JSON schema (Ollama structured output). No tools, no thinking."""
        info = self.get(model)  # local models only
        body = {"model": model, "messages": messages, "stream": False, "format": schema,
                **(opts or RequestOptions()).body(info, False)}
        body["options"]["temperature"] = 0
        try:
            r = self.slow.post(f"{self.base}/api/chat", json=body)
        except httpx.HTTPError:
            raise ChatModelError("couldn't reach Ollama on this Mac (is it running?)") from None
        if r.status_code != 200:
            raise ChatModelError(f"Ollama returned HTTP {r.status_code} for {model!r}")
        try:
            out = json.loads((r.json().get("message") or {}).get("content") or "{}")
        except ValueError:
            raise ChatModelError("the model didn't return valid JSON") from None
        return out if isinstance(out, dict) else {}

    async def stream(self, model: str | ModelInfo, messages: list[dict], tools: list[dict],
                     think: bool | None = None, opts: RequestOptions | None = None) -> AsyncIterator[dict]:
        """Yields {"delta": text}, {"thinking": True} and finally {"tool_calls": [...], "content": text}."""
        info = model if isinstance(model, ModelInfo) else ModelInfo(model, True, False, 0, "")
        model = info.name
        body = {"model": model, "messages": messages, "stream": True, **(opts or RequestOptions()).body(info, think)}
        if tools:
            body["tools"] = [{"type": "function", "function": t} for t in tools]
        content, calls, usage = [], [], {}
        async with httpx.AsyncClient(transport=self.async_transport, timeout=httpx.Timeout(600, connect=10),
                                     follow_redirects=False) as client:
            try:
                async with client.stream("POST", f"{self.base}/api/chat", json=body) as r:
                    if r.status_code != 200:
                        raise ChatModelError(f"Ollama returned HTTP {r.status_code} for {model!r}")
                    async for line in r.aiter_lines():
                        if not line.strip():
                            continue
                        try:
                            chunk = json.loads(line)
                        except ValueError:
                            continue
                        if chunk.get("error"):
                            raise ChatModelError(f"Ollama: {str(chunk['error'])[:160]}")
                        msg = chunk.get("message") or {}
                        if msg.get("thinking"):
                            yield {"thinking": True}
                        if msg.get("content"):
                            content.append(msg["content"])
                            yield {"delta": msg["content"]}
                        for c in msg.get("tool_calls") or []:
                            fn = c.get("function") or {}
                            if fn.get("name"):
                                args = fn.get("arguments") or {}
                                if isinstance(args, str):
                                    try:
                                        args = json.loads(args)
                                    except ValueError:
                                        args = {}
                                calls.append({"name": str(fn["name"]), "arguments": args if isinstance(args, dict) else {}})
                        if chunk.get("done"):
                            usage = {k: int(chunk.get(k) or 0) for k in
                                     ("eval_count", "eval_duration", "prompt_eval_count", "prompt_eval_duration")}
                            break
            except httpx.HTTPError:
                raise ChatModelError("lost the connection to Ollama on this Mac") from None
        yield {"tool_calls": calls, "content": "".join(content), "usage": usage}
