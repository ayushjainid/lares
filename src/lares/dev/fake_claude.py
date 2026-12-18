"""Offline stand-in for the Claude Messages API, used by tests and `scripts/dev-up.sh`.

It records each request body and answers with a canned reply that echoes the placeholders it
received, so tests can check redaction on the way out and restoration on the way back.
"""

from __future__ import annotations

import json
import re


class FakeClaude:
    def __init__(self, reply: str | None = None, status: int = 200, stop_reason: str = "end_turn"):
        self.requests: list[dict] = []
        self.hosts: list[str] = []
        self.reply, self.status, self.stop_reason = reply, status, stop_reason

    def handler(self, request):
        import httpx2

        self.hosts.append(request.url.host)
        body = json.loads(request.content or b"{}")
        self.requests.append(body)
        if self.status != 200:
            return httpx2.Response(self.status, json={"type": "error", "error": {"type": "api_error", "message": "x"}})
        prompt = body["messages"][-1]["content"]
        placeholders = sorted(set(re.findall(r"\[[A-Z]+_\d+\]", prompt)))
        text = self.reply or ("Plan: talk to " + ", ".join(placeholders) + " first." if placeholders else "Plan ready.")
        return httpx2.Response(200, json={
            "id": "msg_fake", "type": "message", "role": "assistant", "model": body.get("model", "claude-opus-5-5"),
            "content": [] if self.stop_reason == "refusal" else [{"type": "text", "text": text}],
            "stop_reason": self.stop_reason, "stop_sequence": None,
            "usage": {"input_tokens": len(prompt) // 4, "output_tokens": len(text) // 4},
        })

    def http_client(self):
        import httpx2
        from anthropic import DefaultHttpxClient

        return DefaultHttpxClient(transport=httpx2.MockTransport(self.handler))
