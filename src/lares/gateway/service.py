"""Cloud escalation: ask Claude a question the local model can't handle, with the least
information possible and the owner's approval for every request.

1. The local model calls propose_cloud_request(question, purpose). Code strips invisible
   characters and redacts identifiers, names and exact amounts (gateway/redact.py).
2. The owner reads the exact redacted text on the approvals page and approves it with the same
   6-digit code used for Splitwise. Nothing is sent before that.
3. The narrow client below sends only that text to api.anthropic.com (refusing any other host
   except loopback fakes), with a fixed system prompt and no tools.
4. Placeholders in the answer are mapped back locally; the answer is stored as untrusted text.

Audit entries record sizes, placeholder counts and token usage, never the question or answer.
"""

from __future__ import annotations

import json
import secrets
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from urllib.parse import urlparse

from ..audit import AuditLog
from ..config import Settings
from ..textsafe import clean_untrusted, strip_invisible
from .redact import redact
from .store import CloudRequest, GatewayStore

ANTHROPIC_KEY = "anthropic_api_key"
ALLOWED_HOST = "api.anthropic.com"
SYSTEM = (
    "You are helping the owner of a private, local-first personal assistant with one question their "
    "local model could not handle. Details were withheld before this reached you: placeholders such as "
    "[PERSON_1], [EMAIL_1], [NUMBER_1], [ID_1] and [TERM_1] stand for real values, and amounts are "
    "rounded. Refer to placeholders exactly as written and don't ask for the withheld details. Answer "
    "in plain text, concisely. You have no tools and cannot take actions."
)


class GatewayError(RuntimeError):
    pass


def check_base_url(url: str) -> str:
    u = urlparse(url)
    loopback = u.hostname in ("127.0.0.1", "localhost", "::1")
    if loopback and u.scheme in ("http", "https"):
        return url
    if u.scheme != "https" or u.hostname != ALLOWED_HOST:
        raise GatewayError(f"gateway.base_url must be https://{ALLOWED_HOST} (or loopback for a fake)")
    return url


class CloudClient:
    """The only code that talks to the Claude API. One request, no tools, fixed system prompt."""

    def __init__(self, base_url: str, model: str, effort: str, api_key: str | None = None, http_client=None):
        import anthropic

        kwargs: dict = {"base_url": check_base_url(base_url), "max_retries": 2, "timeout": 300.0}
        if api_key:
            kwargs["api_key"] = api_key
        if http_client is not None:
            kwargs["http_client"] = http_client
        self._client = anthropic.Anthropic(**kwargs)
        self.model, self.effort = model, effort

    def ask(self, prompt: str) -> tuple[str, dict]:
        import anthropic

        try:
            resp = self._client.beta.messages.create(
                model=self.model,
                max_tokens=16000,
                system=SYSTEM,
                messages=[{"role": "user", "content": prompt}],
                output_config={"effort": self.effort},
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",
            )
        except anthropic.AuthenticationError:
            raise GatewayError("Claude API sign-in failed: run `ant auth login` or `lares gateway set-key`") from None
        except anthropic.RateLimitError:
            raise GatewayError("Claude API rate limit; try again later") from None
        except anthropic.APIStatusError as exc:
            raise GatewayError(f"Claude API error {exc.status_code}") from None
        except anthropic.APIConnectionError:
            raise GatewayError("couldn't reach the Claude API") from None
        if resp.stop_reason == "refusal":
            raise GatewayError("Claude declined this request")
        text = "".join(b.text for b in resp.content if b.type == "text").strip()
        if not text:
            raise GatewayError(f"empty answer (stop reason {resp.stop_reason})")
        usage = {"input_tokens": resp.usage.input_tokens, "output_tokens": resp.usage.output_tokens,
                 "model": resp.model, "stop_reason": resp.stop_reason}
        return text, usage


def _now() -> datetime:
    return datetime.now(UTC)


class Gateway:
    def __init__(self, settings: Settings, client_factory: Callable[[], CloudClient] | None = None,
                 now: Callable[[], datetime] = _now):
        self.settings = settings
        self.cfg = settings.gateway
        self.store = GatewayStore(settings.data_dir / "gateway" / "gateway.db")
        self.audit = AuditLog(settings.audit_log_path)
        self.now = now
        self._client_factory = client_factory or self._default_client

    def _default_client(self) -> CloudClient:
        from ..broker.secrets import get_secret

        return CloudClient(self.cfg.base_url, self.cfg.model, self.cfg.effort,
                           api_key=get_secret(self.settings, ANTHROPIC_KEY))

    def hidden_names(self) -> list[str]:
        names: list[str] = list(self.cfg.hide_terms)
        if self.settings.people_path.exists():
            from ..lifestyle.wellbeing import load_people

            names += [p.alias for p in load_people(self.settings.people_path)]
        if self.settings.broker_db_path.exists():
            from ..broker.store import Store

            for f in Store(self.settings.broker_db_path).friends():
                names += [n for n in (f.display_name, getattr(f, "alias", None)) if n]
        return names

    def propose(self, question: str, purpose: str, requested_by: str = "mcp") -> CloudRequest:
        if not self.cfg.enabled:
            raise GatewayError("cloud requests are turned off (set [gateway] enabled = true in config.toml)")
        text = strip_invisible(question, self.cfg.max_chars + 1)
        if not text:
            raise GatewayError("question is empty")
        if len(text) > self.cfg.max_chars:
            raise GatewayError(f"question is longer than {self.cfg.max_chars} characters; summarise it first")
        self._refuse_journal_data(text, purpose)
        names = self.hidden_names()
        red = redact(text, names=[n for n in names if n not in self.cfg.hide_terms], terms=list(self.cfg.hide_terms))
        r = CloudRequest(id="c_" + secrets.token_hex(5), created_at=self.now().isoformat(timespec="seconds"),
                         requested_by=requested_by, purpose=clean_untrusted(purpose, 160), redacted=red.text,
                         mapping=json.dumps(red.mapping), counts=json.dumps(red.counts), status="pending")
        self.store.insert(r)
        self.audit.append("gateway", "cloud_proposed", id=r.id, chars=len(red.text), hidden=red.counts)
        return r

    def _refuse_journal_data(self, text: str, purpose: str = "", check_lockout: bool = True) -> None:
        """Journal text and anything derived from it never goes to the cloud (see lares.privacy)."""
        from .. import privacy

        now = self.now()
        until = privacy.lockout_until(self.settings, now if now.tzinfo else now.astimezone()) if check_lockout else None
        if until is not None:
            self.audit.append("gateway", "cloud_refused", reason="journal_lockout")
            raise GatewayError(
                "cloud requests are paused: a model read journal-derived data (journal, mood or private "
                f"memories) recently, so nothing goes to the cloud until {until.astimezone():%H:%M}. "
                "Answer with the local model instead.")
        if privacy.copied_from_local_only(self.settings, f"{text}\n{purpose}"):
            self.audit.append("gateway", "cloud_refused", reason="journal_text")
            raise GatewayError("this request repeats text from the journal or a private memory; "
                               "journal content never goes to the cloud")

    def reject(self, rid: str, approver: str) -> CloudRequest:
        if not self.store.transition(rid, "pending", "rejected", decided_at=self.now().isoformat(timespec="seconds"),
                                     approver=approver):
            raise GatewayError("request is not pending")
        self.audit.append("gateway", "cloud_rejected", id=rid)
        return self.store.get(rid)

    def approve(self, rid: str, verify_code: Callable[[], None], approver: str) -> CloudRequest:
        """verify_code raises if the owner's one-time code is wrong (shared with the broker)."""
        r = self.store.get(rid)
        if r is None or r.status != "pending":
            raise GatewayError("request is not pending")
        since = (self.now() - timedelta(days=1)).isoformat(timespec="seconds")
        if self.store.count_since(since, ("answered", "sending", "failed")) >= self.cfg.max_requests_per_day:
            raise GatewayError("daily limit of cloud requests reached")
        from .redact import Redaction

        self._refuse_journal_data(Redaction(r.redacted, json.loads(r.mapping)).restore(r.redacted), r.purpose,
                                  check_lockout=False)
        verify_code()
        decided = self.now().isoformat(timespec="seconds")
        if not self.store.transition(rid, "pending", "sending", decided_at=decided, approver=approver):
            raise GatewayError("request changed while approving")
        self.audit.append("gateway", "cloud_sending", id=rid, chars=len(r.redacted), host=ALLOWED_HOST)
        try:
            answer, usage = self._client_factory().ask(r.redacted)
        except GatewayError as exc:
            self.store.transition(rid, "sending", "failed", error=str(exc)[:200])
            self.audit.append("gateway", "cloud_failed", id=rid, error=str(exc)[:120])
            raise
        restored = Redaction(r.redacted, json.loads(r.mapping)).restore(answer)
        self.store.transition(rid, "sending", "answered", answer_redacted=answer, answer=restored,
                              usage=json.dumps(usage))
        self.audit.append("gateway", "cloud_answered", id=rid, answer_chars=len(answer), **{
            k: usage[k] for k in ("input_tokens", "output_tokens", "model")})
        return self.store.get(rid)
