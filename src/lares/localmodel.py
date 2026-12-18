"""One narrow way for background code to ask this Mac's local model for JSON.

Loopback Ollama only (the client refuses anything else, and cloud models by name). Callers pass a
JSON schema; replies that don't fit it (missing keys, wrong types, refusals) are retried once and then
raised as LocalModelError. The reply is still data that code must check before anything is written.
"""

from __future__ import annotations

from collections.abc import Callable

from .config import Settings

# ask(system, user, schema) -> dict
Asker = Callable[[str, str, dict], dict]


class LocalModelError(RuntimeError):
    pass


def asker(settings: Settings, model: str = "") -> Asker:
    from .chat.models import ChatModelError, Ollama, RequestOptions

    name = model or settings.finance.model or settings.chat.default_model
    ollama = Ollama(settings.chat.ollama_url)
    opts = RequestOptions(num_ctx=settings.chat.num_ctx, keep_alive=settings.chat.keep_alive)

    def ask(system: str, user: str, schema: dict) -> dict:
        from .joblog import OutputError, check_output

        problem = ""
        for _ in range(2):  # one retry: small models sometimes return a malformed or empty reply
            try:
                out = ollama.complete_json(name, [{"role": "system", "content": system},
                                                  {"role": "user", "content": user}], schema, opts)
            except ChatModelError as exc:
                raise LocalModelError(str(exc)) from None
            try:
                check_output(out, schema)
                return out
            except OutputError as exc:
                problem = str(exc)
        raise LocalModelError(f"the local model's answer didn't fit ({problem})")
    return ask
