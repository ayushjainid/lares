"""A tiny fake Ollama chat server for development (`lares dev fake-ollama`, 127.0.0.1:11435).

Lets Lares chat run on the synthetic fixtures without a real model: two "models", replies streamed
word by word, and one tool call when you ask about money. Not a language model; it only echoes.
"""

from __future__ import annotations

import asyncio
import json

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, StreamingResponse
from starlette.routing import Route

MODELS = {
    "lares-qwen": {"capabilities": ["completion", "tools"], "size": 6_100_000_000, "family": "qwen3"},
    "llava-local": {"capabilities": ["completion", "vision"], "size": 4_700_000_000, "family": "llava"},
}
MONEY = ("money", "spend", "spent", "budget", "finance")


def reply_for(body: dict) -> tuple[str, list[dict]]:
    msgs = body.get("messages") or []
    idx = max((i for i, m in enumerate(msgs) if m.get("role") == "user"), default=-1)
    last_user = msgs[idx] if idx >= 0 else {}
    content = str(last_user.get("content") or "")
    question = content.split("\n\n[Attached file", 1)[0]
    tool_results = [m for m in msgs[idx + 1:] if m.get("role") == "tool"]
    if body.get("tools") and not tool_results and any(w in question.lower() for w in MONEY):
        return "", [{"function": {"name": "get_monthly_summary", "arguments": {}}}]
    parts = [f"(Fake dev model {body.get('model')}.) You asked: “{question[:120]}”."]
    if tool_results:
        parts.append(f"I looked at {', '.join(m.get('tool_name', '?') for m in tool_results)} "
                     f"({sum(len(m.get('content', '')) for m in tool_results)} characters of your data).")
    if "[Attached file" in content:
        parts.append("I can see the text of your attached file.")
    if last_user.get("images"):
        parts.append(f"I received {len(last_user['images'])} image(s).")
    parts.append("A real local model would answer properly here.\n\n- This is a list item\n- With **bold** text")
    return " ".join(parts), []


LASTING = ("prefer", "love", "always", "my ", "every ", "allergic", "usually")


def facts_for(body: dict) -> dict:
    """Structured-output requests (the memory learner): echo the owner's lines that sound lasting."""
    text = str((body.get("messages") or [{}])[-1].get("content") or "")
    lines = [ln[2:].strip() for ln in text.splitlines() if ln.startswith("- ")]
    return {"facts": [{"text": ln[:200], "category": "preference" if "prefer" in ln.lower() else "fact"}
                      for ln in lines if any(w in ln.lower() for w in LASTING)][:5]}


def create_fake_ollama() -> Starlette:
    async def tags(request: Request):
        return JSONResponse({"models": [{"name": n, "size": m["size"], "details": {"family": m["family"]}}
                                        for n, m in MODELS.items()]})

    async def show(request: Request):
        name = (await request.json()).get("model")
        if name not in MODELS:
            return JSONResponse({"error": "model not found"}, status_code=404)
        return JSONResponse({"capabilities": MODELS[name]["capabilities"]})

    async def chat(request: Request):
        body = await request.json()
        if body.get("format"):
            return JSONResponse({"message": {"role": "assistant", "content": json.dumps(facts_for(body))},
                                 "done": True})
        text, calls = reply_for(body)

        async def gen():
            for word in text.split(" "):
                yield json.dumps({"message": {"role": "assistant", "content": word + " "}, "done": False}) + "\n"
                await asyncio.sleep(0.02)
            yield json.dumps({"message": {"role": "assistant", "content": "", "tool_calls": calls}, "done": True}) + "\n"
        return StreamingResponse(gen(), media_type="application/x-ndjson")

    return Starlette(routes=[Route("/api/tags", tags), Route("/api/show", show, methods=["POST"]),
                             Route("/api/chat", chat, methods=["POST"])])
