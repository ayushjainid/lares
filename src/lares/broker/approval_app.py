"""Approval page for Splitwise proposals. Plain HTML, no JavaScript.

Binds to 127.0.0.1 only; reach it from the iPhone with `tailscale serve`, which adds a
`Tailscale-User-Login` header. Because any local process could forge that header,
approval additionally needs a 6-digit one-time code from your authenticator (iOS
Passwords can store it and fill it with Face ID). The model has no way to approve.
"""

from __future__ import annotations

import html
import json
import re
import secrets
import time as _time
from datetime import UTC, date, timedelta
from decimal import Decimal
from urllib.parse import quote, urlparse

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.middleware import Middleware
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.routing import Route

from ..textsafe import clean_untrusted
from .service import Broker, BrokerError

SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; script-src 'self'; "
                               "connect-src 'self'; img-src 'self'; form-action 'self'; "
                               "frame-ancestors 'none'; base-uri 'none'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "same-origin",
    "Cache-Control": "no-store",
}

def _page(title: str, body: str, status: int = 200, mode: str = "day", session: bool = True) -> HTMLResponse:
    from .. import ui

    return HTMLResponse(ui.shell(title, body, mode, session), status_code=status, headers=SECURITY_HEADERS)


_UNSET = object()
# Reachable without signing in: the sign-in flow, the app icon and manifest, a liveness check, and the
# iPhone endpoints, which carry their own key.
OPEN_PATHS = ("/signin", "/signin/options", "/signin/passkey", "/signin/code", "/static/signin.js",
              "/static/session.js", "/manifest.webmanifest", "/healthz", "/api/capture", "/api/shortcut/log",
              "/api/shortcut/file", "/api/shortcut/health")


def create_app(broker: Broker, vault=None, today=None, capture_token=_UNSET, gateway_factory=None,
               clock=None) -> Starlette:
    from datetime import datetime as _dt

    from .. import ui

    settings = broker.settings

    def now():
        return clock() if clock is not None else _dt.now().astimezone()

    def current_mode(request: Request) -> str:
        chosen = request.cookies.get("lares_mode")
        return chosen if chosen in (ui.DAY, ui.EVENING) else ui.mode_at(now(), settings.today)

    def page(request: Request, title: str, body: str, status: int = 200, active: str | None = None) -> HTMLResponse:
        mode = current_mode(request)
        if active == "/finance":
            from ..money_page import frame

            body = frame(body)
        if active is not None:
            body = (ui.header(mode, active, now(), settings.today, chat_url=settings.chat.url)
                    + ui.journal_nav(active) + body)
        return _page(title, body, status, mode)
    if vault is None and (settings.data_dir / "documents" / "recipients.txt").exists():
        from ..documents.vault import Vault

        vault = Vault(settings)
    csrf_token = secrets.token_urlsafe(32)
    from ..finance import logos as _logos

    _logos.configure(settings.finance_dir)
    allowed_hosts = settings.approval.allowed_hosts
    gateway = None
    if settings.gateway.enabled or (settings.data_dir / "gateway" / "gateway.db").exists():
        from ..gateway.service import Gateway

        gateway = gateway_factory() if gateway_factory else Gateway(settings)
    if capture_token is _UNSET:
        from ..capture import CAPTURE_TOKEN
        from .secrets import get_secret

        capture_token = get_secret(settings, CAPTURE_TOKEN)

    def owner(request: Request) -> str | None:
        expected = settings.approval.owner_login
        if expected is None:
            return "local-dev"
        login = request.headers.get("tailscale-user-login")
        return login if login and login.lower() == expected.lower() else None

    def same_origin(request: Request) -> bool:
        # Modern browsers say where a request came from; trust that first.
        site = request.headers.get("sec-fetch-site")
        if site is not None:
            return site in ("same-origin", "none")
        origin = request.headers.get("origin")
        if origin is None:
            return True  # non-browser client; CSRF token and approval code still apply
        if origin == "null":
            return False  # opaque/sandboxed origin
        return urlparse(origin).hostname in allowed_hosts

    from .passkeys import PasskeyError, Passkeys, rp_and_origin

    passkeys = Passkeys(settings.broker_db_path.with_name("passkeys.db"))
    action_re = re.compile(r"^[prg]:[A-Za-z0-9_.-]{1,80}:approve$")

    def pk_hook() -> str:
        has = "1" if passkeys.count() else "0"
        return f'<div id=pk data-csrf="{csrf_token}" data-has="{has}" hidden></div><script src="/static/passkey.js"></script>'

    def second_factor(request: Request, form, action: str, code: str):
        """A callable that checks the passkey if one was sent, else the 6-digit code."""
        assertion = str(form.get("passkey", "") or "")
        if not assertion:
            return lambda: broker.verify_code(code)

        def check() -> None:
            try:
                rp_id, origin = rp_and_origin(request.headers.get("origin"), allowed_hosts)
                passkeys.verify(assertion, rp_id, origin, action)
            except PasskeyError as exc:
                raise BrokerError(str(exc)) from None
        return check

    async def json_guard(request: Request):
        """Owner + same-origin + CSRF for the passkey JSON endpoints. Returns (who, body) or a Response."""
        who = owner(request)
        if who is None or not same_origin(request):
            return JSONResponse({"error": "forbidden"}, status_code=403, headers=SECURITY_HEADERS)
        try:
            body = await request.json()
        except ValueError:
            return JSONResponse({"error": "bad request"}, status_code=400, headers=SECURITY_HEADERS)
        if not isinstance(body, dict) or not secrets.compare_digest(str(body.get("csrf", "")), csrf_token):
            return JSONResponse({"error": "stale page; reload"}, status_code=403, headers=SECURITY_HEADERS)
        return who, body

    def jerr(msg: str, status: int = 400) -> Response:
        return JSONResponse({"error": msg}, status_code=status, headers=SECURITY_HEADERS)

    async def pk_challenge(request: Request) -> Response:
        g = await json_guard(request)
        if isinstance(g, Response):
            return g
        action = str(g[1].get("action", ""))
        if not action_re.match(action):
            return jerr("unknown action")
        try:
            rp_id, _ = rp_and_origin(request.headers.get("origin"), allowed_hosts)
            opts = passkeys.authentication_options(rp_id, action)
        except PasskeyError as exc:
            return jerr(str(exc))
        return Response(opts, media_type="application/json", headers=SECURITY_HEADERS)

    async def pk_register_options(request: Request) -> Response:
        g = await json_guard(request)
        if isinstance(g, Response):
            return g
        who, body = g
        code = str(body.get("code", "") or "").strip()
        fresh = sess.enabled and sess.recent(request.cookies.get(SS.COOKIE))
        try:
            if code or not fresh:  # a sign-in in the last 5 minutes counts as the fresh check
                broker.verify_code(code)
            rp_id, _ = rp_and_origin(request.headers.get("origin"), allowed_hosts)
            opts = passkeys.registration_options(rp_id)
        except (BrokerError, PasskeyError) as exc:
            broker.audit.append("approval", "passkey_enrol_denied", approver=who, reason=str(exc)[:80])
            hint = (" Codes change every 30 seconds: use the newest one, or sign in again and add the passkey within"
                    " 5 minutes, which needs no code." if "invalid approval code" in str(exc) else "")
            return jerr(str(exc) + hint)
        return Response(opts, media_type="application/json", headers=SECURITY_HEADERS)

    async def pk_register(request: Request) -> Response:
        g = await json_guard(request)
        if isinstance(g, Response):
            return g
        who, body = g
        try:
            rp_id, origin = rp_and_origin(request.headers.get("origin"), allowed_hosts)
            cid = passkeys.finish_registration(json.dumps(body.get("credential")), rp_id, origin,
                                               re.sub(r"[^\w .-]", "", str(body.get("label", "")))[:40])
        except PasskeyError as exc:
            return jerr(str(exc))
        broker.audit.append("approval", "passkey_added", approver=who, rp_id=rp_id, credential=cid[:12])
        return JSONResponse({"ok": True}, headers=SECURITY_HEADERS)

    async def pk_page(request: Request) -> Response:
        if owner(request) is None:
            return page(request, "Forbidden", "<h1>Forbidden</h1>", 403)
        flash = request.query_params.get("msg", "")
        fresh = sess.enabled and sess.recent(request.cookies.get(SS.COOKIE))
        rows = "".join(f"<li>{html.escape(k['label'])} · {html.escape(k['rp_id'])} · added {html.escape(k['created_at'][:10])}"
                       f" · last used {html.escape((k['last_used'] or 'never')[:10])}</li>" for k in passkeys.list())
        body = ("<main class=prose><h1>Face ID approvals</h1>"
                + (f"<div class=flash>{html.escape(flash)}</div>" if flash else "")
                + "<p>A passkey lets Face ID or Touch ID unlock Lares and approve requests. It belongs to the address "
                  "you add it on, so open Lares at your Tailscale https address on both iPhone and Mac. Saved to iCloud "
                  "Keychain, one passkey works on both. The 6-digit code keeps working as a fallback.</p>"
                + ("<p class=muted>You signed in a moment ago, so no code is needed.</p>" if fresh else "")
                + (f"<ul class=muted>{rows}</ul>" if rows else "<p class=muted>No passkeys yet.</p>")
                + '<form id=register class="card actions"><label>Name <input type=text name=label maxlength=40 placeholder="iPhone"></label> '
                + ("" if fresh else '<input type=text name=code inputmode=numeric autocomplete=one-time-code '
                   'pattern="[0-9]{6}" placeholder=123456 aria-label="6-digit code" required>')
                + ' <button class=ok type=submit>Add passkey</button></form>'
                + "<noscript><p>Adding a passkey needs JavaScript.</p></noscript></main>" + pk_hook())
        return page(request, "Face ID · Lares", body, active="/passkeys")

    def _take_new_key(request: Request) -> str:
        return getattr(request.state, "new_key", "")

    async def shortcut_key(request: Request) -> Response:
        from .. import shortcuts as SC

        form, bad = await _checked_form(request)
        if bad:
            return bad
        try:
            request.state.new_key = SC.create(settings, str(form.get("label", ""))[:30], now())
            broker.audit.append("approval-app", "shortcut_key_created")
        except ValueError as exc:
            return RedirectResponse("/settings?msg=" + quote(str(exc)[:120]) + "#shortcuts", 303, headers=SECURITY_HEADERS)
        resp = await settings_page(request)
        resp.headers["cache-control"] = "no-store"
        return resp

    async def shortcut_revoke(request: Request) -> Response:
        from .. import shortcuts as SC

        form, bad = await _checked_form(request)
        if bad:
            return bad
        gone = SC.revoke(settings, str(form.get("id", ""))[:8])
        broker.audit.append("approval-app", "shortcut_key_revoked", found=gone)
        return RedirectResponse("/settings?msg=" + quote("Key revoked" if gone else "No such key") + "#shortcuts", 303,
                                headers=SECURITY_HEADERS)

    def _shortcut_ok(request: Request) -> bool:
        from .. import shortcuts as SC

        return owner(request) is not None and SC.check(settings, request.headers.get("authorization"), now())

    async def shortcut_log(request: Request) -> Response:
        """A Shortcut sends spoken or typed text; the answer is the confirm card's address to open."""
        from .. import quicklog as QL

        if not _shortcut_ok(request):
            return jerr("forbidden", 403)
        raw = (await request.body())[:4000]
        try:
            body = json.loads(raw) if raw.strip().startswith(b"{") else {"text": raw.decode("utf-8", "replace")}
        except ValueError:
            return jerr("send text or {\"text\": \"...\"}")
        text = str(body.get("text", "")).strip()[:2000]
        if not text:
            return jerr("say or type something to log")
        d = await run_in_threadpool(QL.draft, settings, text, _ask(), now(), broker)
        broker.audit.append("approval-app", "shortcut_log", chars=len(text), kind=d.kind)
        url = str(request.base_url).rstrip("/") + f"/log/{d.id}"
        return JSONResponse({"open": url, "kind": d.kind, "say": "Open the card to check and save it."},
                            headers=SECURITY_HEADERS)

    async def shortcut_file(request: Request) -> Response:
        """A Shortcut from the share sheet sends one file; it goes to the drop folder for the 15-minute job."""
        from .. import onboard as OB
        from .. import shortcuts as SC

        if not _shortcut_ok(request):
            return jerr("forbidden", 403)
        name = (request.headers.get("x-filename") or "").strip()[:120]
        if not name:
            return jerr("add an X-Filename header, e.g. Insurance card.pdf")
        data = b""
        async for chunk in request.stream():
            data += chunk
            if len(data) > 25 * 1024 * 1024:
                return jerr("larger than 25 MB", 413)
        kind = SC.kind_for(name)
        try:
            saved = await run_in_threadpool(OB.save_upload, settings, kind, name, data)
        except ValueError as exc:
            return jerr(str(exc))
        broker.audit.append("approval-app", "shortcut_file", kind=kind, size=len(data))
        return JSONResponse({"saved": saved.name, "kind": kind, "say": f"Saved to Lares as a {kind}; it is filed "
                             "within 15 minutes."}, headers=SECURITY_HEADERS)

    async def shortcut_health(request: Request) -> Response:
        """A Shortcut reads sleep and steps from Apple Health on the iPhone (free, built in) and sends daily
        numbers. Only these two are accepted, one value per day; nothing else is kept."""
        from ..health.store import HealthStore

        if not _shortcut_ok(request):
            return jerr("forbidden", 403)
        try:
            body = json.loads((await request.body())[:20000])
        except ValueError:
            return jerr("send JSON")
        days = body if isinstance(body, list) else [body]
        store, stored = HealthStore(settings.health_db_path), 0
        for d in days[:31]:
            if not isinstance(d, dict):
                continue
            try:
                day = date.fromisoformat(str(d.get("date") or _today().isoformat())[:10])
            except ValueError:
                return jerr("date must be YYYY-MM-DD")
            if day > _today():
                continue
            for key, metric, top in (("sleep_hours", "sleep_hours", 24), ("steps", "steps", 150000)):
                if d.get(key) in (None, ""):
                    continue
                try:
                    v = float(d[key])
                except (TypeError, ValueError):
                    return jerr(f"{key} must be a number")
                if not 0 <= v <= top:
                    return jerr(f"{key} out of range")
                store.upsert_metric(day.isoformat(), metric, round(v, 2), None, "shortcut")
                stored += 1
        broker.audit.append("approval-app", "shortcut_health", values=stored)
        return JSONResponse({"stored": stored, "say": f"Saved {stored} value(s) to Lares."}, headers=SECURITY_HEADERS)

    def _signin_card() -> str:
        from ..config import IDLE_CHOICES
        from . import sessions as SS2

        if not settings.access.signin:
            return ("<section class=card><div class=grow><h3>Sign-in</h3><p class=muted>Off: anyone who can reach these "
                    "pages sees them. Set <code>[access] signin = true</code> in config.toml.</p></div></section>")
        cur = SS2.Sessions(settings).idle_minutes()

        def label(m: int) -> str:
            return f"{m} minutes" if m < 60 else f"{m // 60} hour{'s' if m >= 120 else ''}"
        opts = "".join(f"<option value={m}{' selected' if m == cur else ''}>{label(m)}</option>" for m in IDLE_CHOICES)
        tok = f"<input type=hidden name=csrf value='{csrf_token}'>"
        return (f"<section class=card><span class='tile a-health'>{ui.icon('shield', 20)}</span><div class=grow>"
                "<h3>Sign-in</h3><p class=muted>Face ID or the 6-digit code unlocks these pages. They lock again after "
                "a while with no activity.</p>"
                f"<form method=post action=/session/idle class=inline>{tok}<label>Lock after <select name=minutes>{opts}"
                "</select></label> <button class=small>Save</button></form></div>"
                f"<form method=post action=/signout class=inline>{tok}<button class='quiet small'>Lock now</button></form>"
                f"<form method=post action=/signout class=inline>{tok}<input type=hidden name=all value=1>"
                "<button class='quiet small'>Sign out everywhere</button></form></section>")

    async def settings_page(request: Request) -> Response:
        if owner(request) is None:
            return page(request, "Forbidden", "<h1>Forbidden</h1>", 403)
        mode = current_mode(request)
        forced = request.cookies.get("lares_mode") in ("day", "evening")
        cfg = settings.today

        def seg(value: str, label: str, on: bool) -> str:
            return f'<a href="/?mode={value}"{" aria-current=page" if on else ""}>{label}</a>'
        look = ("<span class=seg>" + seg("auto", "Follow the clock", not forced)
                + seg("day", "Day", forced and mode == ui.DAY) + seg("evening", "Evening", forced and mode == ui.EVENING)
                + "</span>")
        n_keys = len(passkeys.list())
        from .. import shortcuts as SC

        new_key = _take_new_key(request)
        msg = request.query_params.get("msg", "")[:120]
        body = ("<main class='prose settings'><h1>Settings</h1>"
                + (f"<p class=flash role=status>{html.escape(msg)}</p>" if msg else "") +
                f"<section class=card><span class='tile a-other'>{ui.icon('check', 20)}</span><div class=grow><h3>Setup</h3>"
                "<p class=muted>What's set up, what's left, and a place to drop statements and documents.</p></div>"
                '<a class=btn href="/setup">Open</a></section>'
                f"<section class=card><span class='tile a-other'>{ui.icon('today', 20)}</span><div class=grow>"
                "<h3>About you</h3><p class=muted>What Lares tells your local model about you. Remove anything."
                '</p></div><a class=btn href="/me">Open</a></section>'
                f"<section class=card><span class='tile a-other'>{ui.icon('momentum', 20)}</span><div class=grow>"
                "<h3>Tour</h3><p class=muted>A one-minute walkthrough of Today, Log, Money, Ask and Journal.</p></div>"
                '<a class=btn href="/welcome">Take the tour</a></section>'
                f"<section class=card><span class='tile a-other'>{ui.icon('sun', 20)}</span><div class=grow><h3>Day and evening</h3>"
                f"<p class=muted>Evening starts at {ui.clock(cfg.evening_starts)} and day at {ui.clock(cfg.morning_starts)}. "
                "Picking one lasts until the clock would next switch.</p></div>" + look + "</section>"
                f"<section class=card><span class='tile a-health'>{ui.icon('shield', 20)}</span><div class=grow><h3>Face ID approvals</h3>"
                f"<p class=muted>{n_keys} passkey{'s' if n_keys != 1 else ''} set up. The 6-digit code always works too.</p></div>"
                '<a class=btn href="/passkeys">Manage</a></section>'
                + _signin_card() +
                f"<section class=card><span class='tile a-journal'>{ui.icon('music', 20)}</span><div class=grow><h3>Personality</h3>"
                f"<p class=muted>{'On' if cfg.personality else 'Off'}: light, playful wording in a few calm places, never on "
                "health, money warnings, approvals or errors. Change <code>[today] personality</code> in config.toml.</p></div>"
                "</section>"
                + SC.settings_card(settings, csrf_token, new_key) +
                f"<section class=card><span class='tile a-money'>{ui.icon('server', 20)}</span><div class=grow><h3>Where your data lives</h3>"
                "<p class=muted>Everything on these pages is worked out on this Mac. Only approved requests ever leave it.</p>"
                "</div></section></main>" + ui.foot(cfg))
        return page(request, "Settings · Lares", body, active="/settings")

    async def shell_script(request: Request) -> Response:
        return Response(ui.SHELL_JS, media_type="text/javascript", headers=SECURITY_HEADERS)

    async def charts_script(request: Request) -> Response:
        from ..charts_js import SCRIPT

        return Response(SCRIPT, media_type="text/javascript", headers=SECURITY_HEADERS)

    async def nwchart_script(request: Request) -> Response:
        from ..nwchart_js import SCRIPT

        return Response(SCRIPT, media_type="text/javascript", headers=SECURITY_HEADERS)

    async def pk_script(request: Request) -> Response:
        from .passkey_js import SCRIPT

        return Response(SCRIPT, media_type="text/javascript", headers=SECURITY_HEADERS)

    # ------------------------------------------------------------ sign-in (sessions shared with chat)
    from . import sessions as SS

    sess = SS.Sessions(settings)
    failures: list[float] = []
    LOCK_AFTER, LOCK_WINDOW = 5, 600

    def locked_out() -> bool:
        t = _time.time()
        failures[:] = [f for f in failures if t - f < LOCK_WINDOW]
        return len(failures) >= LOCK_AFTER

    def failed(method: str, reason: str) -> None:
        failures.append(_time.time())
        broker.audit.append("approval-app", "signin_failed", method=method, reason=reason[:60])

    def after_signin(nxt: str) -> str:
        nxt = SS.safe_next(nxt)
        chat = settings.chat.url
        if nxt.startswith("/chat") and chat.startswith(("http://", "https://")):
            u = urlparse(chat)
            return f"{u.scheme}://{u.netloc}{nxt}"
        return nxt

    def signin_nonce_ok(request: Request, nonce: str) -> bool:
        cookie = request.cookies.get("lares_signin", "")
        return bool(cookie) and secrets.compare_digest(cookie, nonce or "")

    async def signin_page(request: Request) -> Response:
        if owner(request) is None:
            return page(request, "Forbidden", "<h1>Forbidden</h1>", 403)
        nxt = SS.safe_next(request.query_params.get("next"))
        if not sess.enabled or sess.check(request.cookies.get(SS.COOKIE), touch=False):
            return RedirectResponse(after_signin(nxt), status_code=303, headers=SECURITY_HEADERS)
        why = {"idle": f"Locked after {sess.idle_minutes()} minutes with no activity.",
               "expired": "Your session ended.", "out": "Signed out."}.get(request.query_params.get("why", ""), "")
        err = request.query_params.get("msg", "")[:160]
        nonce = secrets.token_urlsafe(24)
        try:
            rp_id, _ = rp_and_origin(f"{request.url.scheme}://{request.url.netloc}", allowed_hosts)
            has_key = passkeys.count(rp_id) > 0
        except PasskeyError:
            has_key = False
        face = ('<button type=button id=faceid class=ok>Unlock with Face ID</button><p id=pkmsg class=muted role=status>'
                "</p><p class=muted>Or use the 6-digit code:</p>") if has_key else ""
        body = (f"<main class='prose signin' id=signin data-nonce='{nonce}' data-next='{html.escape(nxt)}'>"
                f"<section class=card><h1>{ui.icon('shield', 22)} Lares is locked</h1>"
                + (f"<p class=muted role=status>{html.escape(why)}</p>" if why else "")
                + (f"<p class=flash role=alert>{html.escape(err)}</p>" if err else "")
                + face
                + f"<form method=post action=/signin/code class=codeform><input type=hidden name=nonce value='{nonce}'>"
                f"<input type=hidden name=next value='{html.escape(nxt)}'>"
                "<label>Approval code <input name=code inputmode=numeric autocomplete=one-time-code pattern='[0-9]{6}' "
                "maxlength=6 required autofocus></label>"
                + ("<button class=quiet>Unlock with code</button>" if has_key else "<button class=ok>Unlock</button>")
                + "</form>"
                f"<p class=muted>Locks again after {sess.idle_minutes()} minutes with no activity. Change it on Settings."
                "</p></section></main><script src=/static/signin.js></script>")
        r = _page("Sign in · Lares", body, 200, current_mode(request), session=False)
        r.set_cookie("lares_signin", nonce, max_age=600, httponly=True, samesite="strict",
                     secure=(request.url.hostname or "") not in SS.LOOPBACK, path="/signin")
        return r

    async def signin_json(request: Request):
        if owner(request) is None or not same_origin(request):
            return jerr("forbidden", 403)
        if locked_out():
            return jerr("Too many tries. Wait 10 minutes.", 429)
        try:
            body = await request.json()
        except ValueError:
            return jerr("bad request")
        if not isinstance(body, dict) or not signin_nonce_ok(request, str(body.get("nonce", ""))):
            return jerr("This page expired; reload it.", 403)
        return body

    async def signin_options(request: Request) -> Response:
        body = await signin_json(request)
        if isinstance(body, Response):
            return body
        try:
            rp_id, _ = rp_and_origin(request.headers.get("origin"), allowed_hosts)
            opts = passkeys.authentication_options(rp_id, "signin")
        except PasskeyError as exc:
            return jerr(str(exc))
        return Response(opts, media_type="application/json", headers=SECURITY_HEADERS)

    async def signin_passkey(request: Request) -> Response:
        body = await signin_json(request)
        if isinstance(body, Response):
            return body
        try:
            rp_id, origin = rp_and_origin(request.headers.get("origin"), allowed_hosts)
            passkeys.verify(json.dumps(body.get("credential")), rp_id, origin, "signin")
        except PasskeyError as exc:
            failed("passkey", str(exc))
            return jerr(str(exc))
        r = JSONResponse({"ok": True, "next": after_signin(str(body.get("next", "/")))}, headers=SECURITY_HEADERS)
        SS.set_cookie(r, request, sess.start("passkey"))
        r.delete_cookie("lares_signin", path="/signin")
        broker.audit.append("approval-app", "signed_in", method="passkey")
        return r

    async def signin_code(request: Request) -> Response:
        if owner(request) is None or not same_origin(request):
            return page(request, "Forbidden", "<h1>Forbidden</h1>", 403)
        form = await request.form(max_fields=4, max_files=0)
        nxt = SS.safe_next(str(form.get("next", "/")))
        back = f"/signin?next={quote(nxt, safe='/')}&msg="
        if locked_out():
            return RedirectResponse(back + quote("Too many tries. Wait 10 minutes."), status_code=303,
                                    headers=SECURITY_HEADERS)
        if not signin_nonce_ok(request, str(form.get("nonce", ""))):
            return RedirectResponse(back + quote("This page expired; try again."), status_code=303, headers=SECURITY_HEADERS)
        try:
            broker.verify_code(str(form.get("code", "")))
        except BrokerError as exc:
            failed("code", str(exc))
            return RedirectResponse(back + quote(str(exc)[:120]), status_code=303, headers=SECURITY_HEADERS)
        r = RedirectResponse(after_signin(nxt), status_code=303, headers=SECURITY_HEADERS)
        SS.set_cookie(r, request, sess.start("code"))
        r.delete_cookie("lares_signin", path="/signin")
        broker.audit.append("approval-app", "signed_in", method="code")
        return r

    async def signout(request: Request) -> Response:
        form, bad = await _checked_form(request, max_fields=3, max_files=0)
        if bad:
            return bad
        if form.get("all") == "1":
            n = sess.end_all()
            broker.audit.append("approval-app", "signed_out_everywhere", sessions=n)
        else:
            sess.end(request.cookies.get(SS.COOKIE))
            broker.audit.append("approval-app", "signed_out")
        r = RedirectResponse("/signin?why=out", status_code=303, headers=SECURITY_HEADERS)
        SS.clear_cookie(r)
        return r

    async def session_ping(request: Request) -> Response:
        if request.headers.get("x-lares-ping") != "1" or not same_origin(request):
            return jerr("forbidden", 403)
        return JSONResponse({"ok": True}, headers=SECURITY_HEADERS)  # the gate already refreshed the session

    async def session_idle(request: Request) -> Response:
        form, bad = await _checked_form(request, max_fields=3, max_files=0)
        if bad:
            return bad
        try:
            sess.set_idle_minutes(int(str(form.get("minutes", ""))))
        except ValueError as exc:
            return _back("/settings", f"Couldn't change it: {exc}")
        broker.audit.append("approval-app", "idle_lock_changed", minutes=sess.idle_minutes())
        return _back("/settings", f"Lares now locks after {sess.idle_minutes()} minutes with no activity.")

    async def session_script(request: Request) -> Response:
        js = SS.idle_script(sess.idle_minutes()) if sess.enabled else ""
        return Response(js, media_type="text/javascript", headers=SECURITY_HEADERS)

    async def signin_script(request: Request) -> Response:
        from .passkey_js import SIGNIN_SCRIPT

        return Response(SIGNIN_SCRIPT, media_type="text/javascript", headers=SECURITY_HEADERS)

    def code_form(action_url: str, data_action: str, label: str) -> str:
        return (f'<form method=post action="{action_url}" data-action="{data_action}">'
                f'<input type=hidden name=csrf value="{csrf_token}"><input type=hidden name=passkey value="">'
                '<input type=text name=code inputmode=numeric autocomplete=one-time-code pattern="[0-9]{6}" '
                f'placeholder=123456 aria-label="6-digit code" required><button class=ok type=submit>{label}</button></form>')

    def reject_form(action_url: str) -> str:
        return (f'<form method=post action="{action_url}"><input type=hidden name=csrf value="{csrf_token}">'
                '<button type=submit>Reject</button></form>')

    def approval_cards() -> list[str]:
        friends = {f.id: f.display_name for f in broker.store.friends()}
        ledger = broker.ledger.get()
        cards = []
        if gateway is not None:
            for g in gateway.store.list("pending"):
                hidden = ", ".join(f"{n} {k.lower()}" for k, n in sorted(g.counts_dict().items())) or "nothing"
                gid = html.escape(g.id)
                cards.append(f"""<article class="card approval">
 <div class=task><span class="ico info">{ui.icon("cloud", 22)}</span><div class=grow>
 <p class="label info">Approval · cloud</p><h3>Ask Claude (cloud)</h3>
 <p class="muted untrusted">Why (from the local model, untrusted): {html.escape(g.purpose)}</p>
 <p class=muted>Hidden before sending: {html.escape(hidden)} · id {gid}</p></div></div>
 <p class=muted>Exactly this text goes to api.anthropic.com. Read it; reject if anything is too personal.</p>
 <pre>{html.escape(g.redacted)}</pre>
 <div class=actions>{code_form(f"/g/{gid}/approve", f"g:{gid}:approve", "Approve &amp; send")}{reject_form(f"/g/{gid}/reject")}</div>
</article>""")
        if vault is not None:
            for r in vault.releases("pending"):
                d = vault.get(r.doc_id)
                rid = html.escape(r.id)
                cards.append(f"""<article class="card approval">
 <div class=task><span class=ico>{ui.icon("doc", 22)}</span><div class=grow>
 <p class=label>Approval · document</p><h3>Release: {html.escape(d.title)}</h3>
 <p class=muted>{html.escape(d.kind.replace('_', ' '))} · tier {html.escape(d.tier)} · {html.escape(d.ext)}</p>
 <p class="muted untrusted">Reason given (untrusted): {html.escape(r.purpose)}</p>
 <p class=muted>Requested by {html.escape(r.requested_by)} at {html.escape(r.created_at[:16])} · id {rid}</p></div></div>
 <p class=muted>Approving creates a single-use download link valid for 10 minutes, shown only on the next page.</p>
 <div class=actions>{code_form(f"/r/{rid}/approve", f"r:{rid}:approve", "Approve release")}{reject_form(f"/r/{rid}/reject")}</div>
</article>""")
        for prop in broker.store.list("pending"):
            txn = ledger.by_id.get(prop.txn_id)
            merchant = clean_untrusted(txn.payee) if txn else "(transaction not found)"
            pretty = json.dumps(json.loads(prop.payload), indent=2, sort_keys=True)
            pid = html.escape(prop.id)
            who = html.escape(friends.get(prop.friend_id, str(prop.friend_id)))
            if broker.manual:
                cards.append(f"""<article class="card approval">
 <div class=task><span class=ico>{ui.icon("people", 22)}</span><div class=grow>
 <p class=label>Split · stays on this Mac</p><h3>{who} owes ${html.escape(prop.friend_share)}</h3>
 <p class=muted>{html.escape(prop.description)} · total ${html.escape(prop.cost)} · {html.escape(prop.txn_date)}.
 Recording keeps it here; you add it to Splitwise later with others, on the Splits page.</p>
 <p class="muted untrusted">Bank text (untrusted): {html.escape(merchant)}</p>
 <p class=muted>Suggested by {html.escape(prop.requested_by)} at {html.escape(prop.created_at[:16])} · id {pid}</p></div></div>
 <div class=actions><form method=post action="/p/{pid}/approve"><input type=hidden name=csrf value="{csrf_token}">
 <button class=ok type=submit>Record split</button></form>{reject_form(f"/p/{pid}/reject")}</div>
</article>""")
                continue
            cards.append(f"""<article class="card approval">
 <div class=task><span class=ico>{ui.icon("people", 22)}</span><div class=grow>
 <p class=label>Approval · split</p><h3>{who} owes ${html.escape(prop.friend_share)}</h3>
 <p class=muted>{html.escape(prop.description)} · total ${html.escape(prop.cost)} · {html.escape(prop.txn_date)}.
 Nothing reaches Splitwise until you approve.</p>
 <p class="muted untrusted">Bank text (untrusted, NOT sent): {html.escape(merchant)}</p>
 <p class=muted>Requested by {html.escape(prop.requested_by)} at {html.escape(prop.created_at[:19])} · id {pid}</p></div></div>
 <details><summary class=muted>Exactly what will be sent to Splitwise (sha256 {html.escape(prop.payload_sha256[:16])}…)</summary>
 <pre>{html.escape(pretty)}</pre></details>
 <div class=actions>{code_form(f"/p/{pid}/approve", f"p:{pid}:approve", "Approve &amp; send")}{reject_form(f"/p/{pid}/reject")}</div>
</article>""")
        return cards

    def history_html() -> str:
        friends = {f.id: f.display_name for f in broker.store.friends()}
        recent = [p for p in broker.store.list(limit=10) if p.status != "pending"]
        rows = "".join(
            f"<li>{html.escape(p.decided_at[:16] if p.decided_at else '')} · {html.escape(p.status)} · "
            f"${html.escape(p.friend_share)} {html.escape(friends.get(p.friend_id, ''))} · {html.escape(p.description)}"
            f"{' · ' + html.escape(p.error) if p.error else ''}</li>" for p in recent)
        return f"<details><summary class=muted>Recent decisions</summary><ul class=muted>{rows}</ul></details>" if rows else ""

    # ---------------------------------------------------------------- music (Spotify)
    # Read live and kept in memory for a few seconds only; nothing from Spotify is written to disk.
    music = {"client": None, "at": -1e9, "np": None}
    MUSIC_TTL = 15.0

    def _music_client():
        if music["client"] is None:
            from ..music.spotify import client_from_settings
            music["client"] = client_from_settings(settings)
        return music["client"]

    def _now_playing_sync():
        import time as _time

        from ..music.spotify import SpotifyError
        if not settings.spotify.enabled:
            return None
        if _time.monotonic() - music["at"] < MUSIC_TTL:
            return music["np"]
        try:
            np = _music_client().now_playing()
        except SpotifyError:
            np = None
        music["at"], music["np"] = _time.monotonic(), np
        return np

    async def now_playing():
        import asyncio

        np = await asyncio.to_thread(_now_playing_sync)
        if np is not None:
            np.csrf = csrf_token
        return np

    async def music_post(request: Request) -> Response:
        import asyncio

        from ..music.spotify import ACTIONS, SpotifyError
        who = owner(request)
        if who is None or not same_origin(request):
            return page(request, "Forbidden", "<h1>Forbidden</h1>", 403)
        form = await request.form()
        if not secrets.compare_digest(str(form.get("csrf", "")), csrf_token):
            return page(request, "Forbidden", "<h1>Stale or forged form; reload the page</h1>", 403)
        action = request.path_params["action"]
        if action not in ACTIONS or not settings.spotify.enabled:
            return page(request, "Not found", "<h1>Not found</h1>", 404)
        msg = ""
        try:
            await asyncio.to_thread(_music_client().control, action)
        except SpotifyError as exc:
            msg = str(exc)
        music["at"] = -1e9  # show the new state on the next load
        return RedirectResponse("/" + (f"?msg={quote(msg)}" if msg else ""), status_code=303, headers=SECURITY_HEADERS)

    async def index(request: Request) -> Response:
        who = owner(request)
        if who is None:
            return page(request, "Forbidden", "<h1>Forbidden</h1>", 403)
        chosen = request.query_params.get("mode")
        if chosen in ("day", "evening", "auto"):
            resp = RedirectResponse("/", status_code=303, headers=SECURITY_HEADERS)
            if chosen == "auto":
                resp.delete_cookie("lares_mode", path="/")
            else:  # a manual switch lasts until the clock would next change the mode
                t = now()
                resp.set_cookie("lares_mode", chosen, max_age=max(60, int((ui.next_switch(t, settings.today) - t)
                                                                       .total_seconds())),
                                path="/", httponly=True, samesite="strict")
            return resp
        from ..today_page import render

        mode = current_mode(request)
        flash = request.query_params.get("msg", "")[:200]
        acts = ""
        if flash:
            from ..quicklog import can_undo

            token, edit = request.query_params.get("undo", "")[:20], request.query_params.get("edit", "")[:80]
            if token and can_undo(settings, token, now()):
                acts += (f"<form method=post action=/log/undo><input type=hidden name=csrf value='{csrf_token}'>"
                         f"<input type=hidden name=token value='{html.escape(token)}'>"
                         "<button class='quiet small'>Undo</button></form>")
            if re.fullmatch(r"/(finance/t/[A-Za-z0-9_-]{1,40}|journal)", edit):
                acts += f"<a class='btn quiet small' href='{html.escape(edit)}'>Edit</a>"
        body = (ui.header(mode, "/", now(), settings.today, chat_url=settings.chat.url)
                + (f"<div class='flash withacts' role=status><span>{html.escape(flash)}</span>{acts}</div>"
                   if flash else "")
                + render(settings, _today(), now(), mode, vault, approval_cards(), music=await now_playing(),
                         intel=await run_in_threadpool(_intel, mode, request.cookies.get("lares_welcomed") != "1"))
                + history_html() + ui.foot(settings.today) + pk_hook())
        return page(request, "Today · Lares", body)

    async def journal(request: Request) -> Response:
        if owner(request) is None:
            return page(request, "Forbidden", "<h1>Forbidden</h1>", 403)
        if request.method == "GET":
            moods = "".join(f"<option value={i}>{i} · {lbl}</option>" for i, lbl in
                            ((1, "rough"), (2, "low"), (3, "okay"), (4, "good"), (5, "great")))
            day = _today()
            others = "".join(f"<li>{html.escape(ui.PROMPTS[(day.toordinal() + k) % len(ui.PROMPTS)])}</li>"
                             for k in range(1, 5))
            side = ("<aside class=jside><section class='card panel'><h2>Other prompts</h2>"
                    f"<ul class=jprompts>{others}</ul></section>"
                    "<section class='card panel'><h2>Private by design</h2><p class=muted>Your journal is read only by "
                    "the model on this Mac. It is never sent to a cloud model, and the audit log records only its "
                    "length.</p></section></aside>")
            body = (f"<main class='prose journal'><h1>Journal</h1><div class=jgrid><div class=jmain>"
                    f"<p class=lede>{html.escape(ui.prompt_for(day))}</p>"
                    '<form method=post action="/journal" class="card approval">'
                    f'<input type=hidden name=csrf value="{csrf_token}">'
                    '<label for=jtext class=muted>A couple of lines is plenty. It stays on your Mac.</label>'
                    '<textarea id=jtext name=text maxlength=8000 required></textarea>'
                    f'<label class=muted>Mood <select name=mood><option value="">skip</option>{moods}</select></label>'
                    '<div><button class=ok type=submit>Save to journal</button></div></form></div>'
                    f"{side}</div></main>")
            return page(request, "Journal · Lares", body, active="/journal")
        if not same_origin(request):
            return page(request, "Forbidden", "<h1>Cross-site request refused</h1>", 403)
        form = await request.form()
        if not secrets.compare_digest(str(form.get("csrf", "")), csrf_token):
            return page(request, "Forbidden", "<h1>Bad form token</h1>", 403)
        from ..capture import CaptureError, save

        mood = str(form.get("mood", "")).strip()
        try:
            receipt = save(settings, {"kind": "journal", "text": str(form.get("text", "")),
                                      "mood": int(mood) if mood.isdigit() else None, "tags": ["evening"]},
                           _today(), now())
        except CaptureError as exc:
            return page(request, "Journal", f"<h1>Not saved</h1><p>{html.escape(str(exc))}</p>", 400, active="/journal")
        broker.audit.append("approval-app", "journal_saved", chars=receipt["chars"])
        return RedirectResponse("/?msg=" + quote("Saved to your journal. Sleep well."), status_code=303,
                                headers=SECURITY_HEADERS)

    async def decide(request: Request) -> Response:
        who = owner(request)
        if who is None:
            return page(request, "Forbidden", "<h1>Forbidden</h1>", 403)
        if not same_origin(request):
            return page(request, "Forbidden", "<h1>Cross-origin request refused</h1>", 403)
        form = await request.form()
        if not secrets.compare_digest(str(form.get("csrf", "")), csrf_token):
            return page(request, "Forbidden", "<h1>Stale or forged form; reload the page</h1>", 403)
        pid = request.path_params["pid"]
        action = request.path_params["action"]
        if action not in ("approve", "reject"):
            return page(request, "Not found", "<h1>Not found</h1>", 404)
        try:
            if action == "approve":
                code = str(form.get("code", ""))
                p = broker.approve(pid, code, approver=who,
                                   verify=second_factor(request, form, f"p:{pid}:approve", code)
                                   if form.get("passkey") else None)
                msg = (f"Recorded: {p.friend_share} owed, kept on this Mac" if p.status == "recorded"
                       else f"Sent: Splitwise expense {p.splitwise_expense_id}")
            else:
                broker.reject(pid, approver=who)
                msg = "Rejected"
        except BrokerError as exc:
            msg = f"Not sent: {exc}"
        return RedirectResponse(f"/?msg={quote(msg)}", status_code=303, headers=SECURITY_HEADERS)

    async def decide_release(request: Request) -> Response:
        who = owner(request)
        if who is None or vault is None:
            return page(request, "Forbidden", "<h1>Forbidden</h1>", 403)
        if not same_origin(request):
            return page(request, "Forbidden", "<h1>Cross-origin request refused</h1>", 403)
        form = await request.form()
        if not secrets.compare_digest(str(form.get("csrf", "")), csrf_token):
            return page(request, "Forbidden", "<h1>Stale or forged form; reload the page</h1>", 403)
        rid, action = request.path_params["rid"], request.path_params["action"]
        from ..documents.vault import VaultError

        try:
            if action == "reject":
                vault.reject_release(rid, approver=who)
                return RedirectResponse(f"/?msg={quote('Release rejected')}", status_code=303, headers=SECURITY_HEADERS)
            if action != "approve":
                return page(request, "Not found", "<h1>Not found</h1>", 404)
            second_factor(request, form, f"r:{rid}:approve", str(form.get("code", "")))()
            token = vault.approve_release(rid, approver=who)
        except (BrokerError, VaultError) as exc:
            return RedirectResponse(f"/?msg={quote(f'Not released: {exc}')}", status_code=303, headers=SECURITY_HEADERS)
        d = vault.get(vault.get_release(rid).doc_id)
        return page(request, "Download", f"""<h1>Ready: {html.escape(d.title)}</h1>
<p>This button works once, for the next 10 minutes. Save the file somewhere private and delete it when done.</p>
<form method=post action="/download"><input type=hidden name=csrf value="{csrf_token}">
<input type=hidden name=token value="{html.escape(token)}"><button class=ok type=submit>Download</button></form>
<p><a href="/">Back</a></p>""")

    async def decide_cloud(request: Request) -> Response:
        who = owner(request)
        if who is None or gateway is None:
            return page(request, "Forbidden", "<h1>Forbidden</h1>", 403)
        if not same_origin(request):
            return page(request, "Forbidden", "<h1>Cross-origin request refused</h1>", 403)
        form = await request.form()
        if not secrets.compare_digest(str(form.get("csrf", "")), csrf_token):
            return page(request, "Forbidden", "<h1>Stale or forged form; reload the page</h1>", 403)
        gid, action = request.path_params["gid"], request.path_params["action"]
        from ..gateway.service import GatewayError

        try:
            if action == "reject":
                gateway.reject(gid, approver=who)
                msg = "Cloud request rejected"
            elif action == "approve":
                code = str(form.get("code", ""))
                gateway.approve(gid, second_factor(request, form, f"g:{gid}:approve", code), approver=who)
                msg = "Sent; the answer is saved locally for your assistant"
            else:
                return page(request, "Not found", "<h1>Not found</h1>", 404)
        except (BrokerError, GatewayError) as exc:
            msg = f"Not sent: {exc}"
        return RedirectResponse(f"/?msg={quote(msg)}", status_code=303, headers=SECURITY_HEADERS)

    async def download(request: Request) -> Response:
        who = owner(request)
        if who is None or vault is None:
            return page(request, "Forbidden", "<h1>Forbidden</h1>", 403)
        if not same_origin(request):
            return page(request, "Forbidden", "<h1>Cross-origin request refused</h1>", 403)
        form = await request.form()
        if not secrets.compare_digest(str(form.get("csrf", "")), csrf_token):
            return page(request, "Forbidden", "<h1>Stale or forged form; reload the page</h1>", 403)
        from ..documents.vault import VaultError

        try:
            doc, data = vault.redeem(str(form.get("token", "")))
        except VaultError as exc:
            return page(request, "Gone", f"<h1>{html.escape(str(exc))}</h1><p><a href='/'>Back</a></p>", 410)
        safe = re.sub(r"[^A-Za-z0-9._-]+", "-", doc.title)[:60] or doc.id
        return Response(data, media_type="application/octet-stream", headers={
            **SECURITY_HEADERS, "Content-Disposition": f'attachment; filename="{safe}{doc.ext}"'})

    report_name = re.compile(r"^[a-z0-9][a-z0-9-]{0,80}\.md$")

    def report_files() -> list:
        d = settings.reports_dir
        if not d.is_dir():
            return []
        return sorted((f for f in d.iterdir() if f.is_file() and report_name.match(f.name)), reverse=True)

    async def splits_redirect(request: Request) -> Response:
        return RedirectResponse("/finance/splits", status_code=301, headers=SECURITY_HEADERS)

    async def splits_page(request: Request) -> Response:
        if owner(request) is None:
            return page(request, "Forbidden", "<h1>Forbidden</h1>", 403)
        flash = request.query_params.get("msg", "")
        names = {f.id: f.display_name for f in broker.store.friends()}
        parts = ["<main class='prose finance'><h1 class=sr>Money</h1>", finance_subnav("/finance/splits"),
                 f"<div class=flash role=status>{html.escape(flash)}</div>" if flash else "",
                 "<h2 class=pagehead>Splits</h2>"]
        if not broker.manual:
            parts.append("<p class=muted>Splitwise API mode: approved splits go straight to Splitwise.</p>")
        rows = broker.settle_view()
        if not rows:
            parts.append(f"<p class='card muted'>{html.escape(ui.say(settings.today, 'no_splits', 'Nothing waiting to go into Splitwise.'))}</p>")
        for r in rows:
            items = "".join(f"<tr><td>{html.escape(i['date'])}</td><td>{html.escape(i['description'])}</td>"
                            f"<td>${html.escape(i['friend_owes'])}</td><td class=muted>${html.escape(i['total'])}</td></tr>"
                            for i in r["items"])
            hidden = "".join(f'<input type=hidden name=id value="{html.escape(i)}">' for i in r["ids"])
            sw = (f"<p class=muted>Your last Splitwise export said {html.escape(r['friend'])} owed you "
                  f"${html.escape(r['splitwise_balance'])}.</p>" if r["splitwise_balance"] else "")
            parts.append(f"""<section class=card><h2>{html.escape(r['friend'])} owes ${html.escape(r['total'])}</h2>
<p class=muted>{r['count']} split{'s' if r['count'] != 1 else ''} from {html.escape(r['first_date'])} to {html.escape(r['last_date'])}</p>
<details><summary>Show splits</summary><table class=stats><thead><tr><th>Date</th><th>What</th><th>Owes</th><th>Total</th></tr></thead>
<tbody>{items}</tbody></table></details>
<p><b>Add one expense in Splitwise:</b> with {html.escape(r['friend'])}, description
<code>{html.escape(r['description'])}</code>, amount <b>${html.escape(r['total'])}</b>, paid by you,
{html.escape(r['friend'])} owes the full amount.</p>{sw}
<form method=post action="/splits/added"><input type=hidden name=csrf value="{csrf_token}">
<input type=hidden name=friend value="{r['friend_id']}">{hidden}
<button class=ok type=submit>I've added this to Splitwise</button></form></section>""")
        recent = broker.store.settlements(limit=10)
        if recent:
            li = "".join(f"<li>{html.escape(st.created_at[:10])} · {html.escape(names.get(st.friend_id, ''))} · "
                         f"${html.escape(st.total)} ({st.count}) · "
                         f"{'seen in Splitwise export' if st.status == 'confirmed' else 'added'}</li>" for st in recent)
            parts.append(f"<h2>Added to Splitwise</h2><ul class=muted>{li}</ul>")
        snaps = broker.store.snapshots()
        if snaps:
            li = "".join(f"<li>{html.escape(x['name'])}: {html.escape(x['my_net'])} {html.escape(x['currency'])} "
                         f"(positive: they owe you) as of {html.escape(x['as_of'] or '?')}</li>" for x in snaps)
            parts.append(f"<h2>From your Splitwise exports</h2><ul class=muted>{li}</ul>")
        people = ", ".join(html.escape(n) for n in names.values()) or "nobody yet"
        parts.append(f"""<h2>People</h2><p class=muted>{people}</p>
<form method=post action="/splits/friend"><input type=hidden name=csrf value="{csrf_token}">
<input type=text name=name maxlength=40 required aria-label="Name" placeholder="Name">
<button type=submit>Add person</button></form>
<p class=muted>To refresh balances from Splitwise, export a friend as a spreadsheet on splitwise.com and run
<code>lares splits import-splitwise FILE</code> on this Mac.</p></main>""")
        return page(request, "Splits · Money", "".join(parts) + ui.foot(settings.today), active="/finance")

    async def splits_post(request: Request) -> Response:
        who = owner(request)
        if who is None or not same_origin(request):
            return page(request, "Forbidden", "<h1>Forbidden</h1>", 403)
        form = await request.form()
        if not secrets.compare_digest(str(form.get("csrf", "")), csrf_token):
            return page(request, "Forbidden", "<h1>Stale or forged form; reload the page</h1>", 403)
        try:
            if request.path_params["what"] == "added":
                ids = [str(x)[:40] for x in form.getlist("id")][:200]
                broker.mark_added(int(str(form.get("friend", "-1"))), ids, approver=who)
                msg = "Marked as added to Splitwise"
            elif request.path_params["what"] == "friend":
                f = broker.store.add_friend(str(form.get("name", "")), settings.splitwise_name or "Me")
                broker.audit.append("broker", "friend_added", approver=who)
                msg = f"Added {f.display_name}"
            else:
                return page(request, "Not found", "<h1>Not found</h1>", 404)
        except (BrokerError, ValueError) as exc:
            msg = str(exc)
        return RedirectResponse(f"/finance/splits?msg={quote(msg)}", status_code=303, headers=SECURITY_HEADERS)

    # ---- Finance: net worth, transactions (with review), debts ----
    from datetime import date as _date

    from .. import finance_page as FP
    from ..finance import assets as FA
    from ..finance import budgets as FB
    from ..finance import categorize as FC
    from ..finance import debts as FD
    from ..finance import forecast as FF
    from ..finance import receipts as FRc
    from ..finance import reports as FR
    from ..finance import rewards as FW
    from ..finance import subscriptions as FS
    from ..finance.ledger import LedgerCache
    from ..finance.overview import overview as fin_overview
    from ..money import parse_money

    ledger_cache = LedgerCache(settings.ledger_path)

    def ledger_or_none():
        if not settings.ledger_path.exists():
            return None
        led = ledger_cache.get()
        return None if led.errors and not led.transactions else led

    def finance_subnav(active: str) -> str:
        led = ledger_or_none()
        review = len(FC.review_queue(led, FC.load_memory(settings.finance_dir))) if led is not None else 0
        return FP.subnav(active, review)

    def no_ledger(request: Request) -> Response:
        return page(request, "Money · Lares", "<main class='prose finance'><h1>Money</h1>"
                    "<p class=card>No ledger yet. Run <code>lares init</code>, then import a bank CSV with "
                    "<code>lares finance import</code> (docs/SETUP.md, section 5).</p></main>", active="/finance")

    def fin_today() -> _date:
        return _today()

    async def finance(request: Request) -> Response:
        if owner(request) is None:
            return page(request, "Forbidden", "<h1>Forbidden</h1>", 403)
        led = ledger_or_none()
        if led is None:
            return no_ledger(request)
        t = fin_today()
        memory = FC.load_memory(settings.finance_dir)
        try:
            subs = FS.subscriptions(led, t)
        except Exception:  # noqa: BLE001  (a bad merchant row never takes the page down)
            subs = {}
        from ..finance import views as FV
        from ..money_page import dashboard_page

        try:
            hold = FA.holdings(led, t, settings.finance_dir)
        except Exception:  # noqa: BLE001
            hold = []
        body = dashboard_page(led, t, csrf_token, len(FC.review_queue(led, memory)), FV.load_dashboard(settings.finance_dir),
                              fin_overview(led, t), FD.debts(led, t, settings.finance_dir), subs,
                              FB.load_plan(settings.finance_dir), request.query_params.get("period", "1m"),
                              settings.chat.url, hold)
        body = with_ask(body, "Summarize my finances this month: what changed, and is there anything I should look at?")
        broker.audit.append("approval-app", "finance_viewed", tab="overview")
        return page(request, "Money · Lares", "<main class='prose finance'><h1 class=sr>Money</h1>" + body + "</main>"
                    + ui.foot(settings.today), active="/finance")

    async def finance_transactions(request: Request) -> Response:
        if owner(request) is None:
            return page(request, "Forbidden", "<h1>Forbidden</h1>", 403)
        led = ledger_or_none()
        if led is None:
            return no_ledger(request)
        q = request.query_params
        month = q.get("month", "")
        if month and not re.fullmatch(r"\d{4}-\d{2}", month):
            month = ""
        cat = q.get("cat", "")[:80]
        if cat and cat != "Transfer" and not FC.CATEGORY_RE.fullmatch(cat) and not re.fullmatch(r"(Expenses|Income)", cat):
            cat = ""
        tag = q.get("tag", "")
        tag = tag if FC.TAG_RE.fullmatch(tag) else ""
        acct = q.get("acct", "")
        acct = acct if acct in FC.money_accounts(led) else ""
        body = FP.transactions_page(led, fin_today(), csrf_token, FC.load_memory(settings.finance_dir), month or None,
                                    cat, q.get("q", "")[:60], q.get("review") == "1", q.get("msg", "")[:200], tag,
                                    FC.load_rules(settings.finance_dir), acct, q.get("all") == "1",
                                    FW.load_cards(settings.finance_dir), q.get("rw") == "1")
        broker.audit.append("approval-app", "finance_viewed", tab="transactions")
        return page(request, "Transactions · Money", "<main class='prose finance wide'><h1 class=sr>Money</h1>"
                    + body + "</main>" + ui.foot(settings.today), active="/finance")

    async def finance_assets(request: Request) -> Response:
        if owner(request) is None:
            return page(request, "Forbidden", "<h1>Forbidden</h1>", 403)
        led = ledger_or_none()
        if led is None:
            return no_ledger(request)
        review = len(FC.review_queue(led, FC.load_memory(settings.finance_dir)))
        from ..money_page import MARK, investments_section

        try:
            hold = FA.holdings(led, fin_today(), settings.finance_dir)
        except Exception:  # noqa: BLE001
            hold = []
        top = investments_section(led, fin_today(), hold, request.query_params.get("period", "3m"),
                                  [str(v)[:24] for v in request.query_params.getlist("vs")][:3], settings.chat.url)
        body = FP.assets_page(led, fin_today(), csrf_token, settings.finance_dir, review,
                              request.query_params.get("msg", "")[:200]).replace(MARK, MARK + top, 1)
        body = with_ask(body,
                        "Summarize my investments: allocation, gains, and how much I've added this year.")
        broker.audit.append("approval-app", "finance_viewed", tab="assets")
        return page(request, "Assets · Money", "<main class='prose finance wide'><h1 class=sr>Money</h1>" + body
                    + "</main>" + ui.foot(settings.today), active="/finance")

    async def finance_reports(request: Request) -> Response:
        if owner(request) is None:
            return page(request, "Forbidden", "<h1>Forbidden</h1>", 403)
        led = ledger_or_none()
        if led is None:
            return no_ledger(request)
        q, t = request.query_params, fin_today()
        preset = q.get("preset", "")
        try:
            if q.get("start") and q.get("end"):
                start, end = date.fromisoformat(q["start"][:10]), date.fromisoformat(q["end"][:10]) + timedelta(days=1)
                preset = ""
            else:
                preset = preset if preset in FR.PRESETS else "month"
                start, end = FR.preset_range(preset, t)
            tag = q.get("tag", "")
            tag = tag if FC.TAG_RE.fullmatch(tag) else ""
            within = q.get("within", "")
            within = within if FC.CATEGORY_RE.fullmatch(within) and within.startswith("Expenses:") else ""
            rep = FR.report(led, start, end, tag, within)
            msg = ""
        except ValueError as exc:
            preset = "month"
            rep = FR.report(led, *FR.preset_range("month", t))
            msg = str(exc)[:120]
        review = len(FC.review_queue(led, FC.load_memory(settings.finance_dir)))
        from ..money_page import reports_page as money_reports

        cash_html = (f"<section class=mcard><header><h3>Where the money went</h3></header><div class=mcbody>"
                     f"{FP._sankey(rep)}</div></section><section class=mcard><header><h3>By month</h3></header>"
                     f"<div class=mcbody>{FP._month_bars(rep.months)}</div></section>")
        body = with_ask(money_reports(led, rep, t, preset, q.get("view", "cashflow"), q.get("chart", "pie"),
                                      q.get("by", "category"), review, FC.all_tags(led), settings.chat.url, cash_html),
                        f"Explain my spending from {rep.start:%b %d} to {rep.end - timedelta(days=1):%b %d, %Y}: "
                        "what went up or down compared with before, and why?")
        if msg:
            body = f"<div class=flash role=status>{html.escape(msg)}</div>" + body
        broker.audit.append("approval-app", "finance_viewed", tab="reports")
        return page(request, "Reports · Money", "<main class='prose finance wide'><h1 class=sr>Money</h1>" + body
                    + "</main>" + ui.foot(settings.today), active="/finance")

    async def finance_forecast(request: Request) -> Response:
        if owner(request) is None:
            return page(request, "Forbidden", "<h1>Forbidden</h1>", 403)
        led = ledger_or_none()
        if led is None:
            return no_ledger(request)
        t = fin_today()
        fc = FF.cash_forecast(led, t, subs_of(led, t).get("subscriptions", []))
        plan = FF.load_plan(settings.finance_dir)
        ret = FF.retirement(led, t, plan, settings.finance_dir)
        review = len(FC.review_queue(led, FC.load_memory(settings.finance_dir)))
        from ..finance import views as FV
        from ..money_page import MARK, forecasting_section

        ra = plan.retire_age
        try:
            ra = min(max(int(request.query_params.get("ra", ra)), plan.age + 1 if plan.age else 40), 80)
        except ValueError:
            pass
        flows = FV.cash_flow(led, t, "month", 13)[:-1]
        saved = sum((p.saved for p in flows), Decimal(0))
        spend = sum((p.spending for p in flows), Decimal(0))
        horizon = min(max((95 - plan.age) if plan.age else 30, 10), 70)
        proj = FV.project(fin_overview(led, t).net, saved, spend, t, FV.load_events(settings.finance_dir),
                          retire_year=(t.year + ra - plan.age) if plan.age else None, horizon=horizon)
        top = forecasting_section(proj, t, ra, plan.age or None, csrf_token, settings.chat.url)
        body = FP.forecast_page(fc, ret, plan, csrf_token, review, request.query_params.get("msg", "")[:200]).replace(
            MARK, MARK + top, 1)
        body = with_ask(body,
                        "Explain my cash-flow forecast for the next 12 months and anything that looks tight.")
        broker.audit.append("approval-app", "finance_viewed", tab="forecast")
        return page(request, "Forecast · Money", "<main class='prose finance wide'><h1 class=sr>Money</h1>" + body
                    + "</main>" + ui.foot(settings.today), active="/finance")

    async def finance_cards(request: Request) -> Response:
        if owner(request) is None:
            return page(request, "Forbidden", "<h1>Forbidden</h1>", 403)
        led = ledger_or_none()
        if led is None:
            return no_ledger(request)
        t = fin_today()
        cards = FW.load_cards(settings.finance_dir)
        start, end = t.replace(month=1, day=1), t + timedelta(days=1)
        s = FW.summary(led, cards, start, end)
        review = len(FC.review_queue(led, FC.load_memory(settings.finance_dir)))
        body = FP.cards_page(led, s, cards, FW.fee_checks(s, cards), FW.bank_could_earn(led, cards, start, end),
                             csrf_token, review, request.query_params.get("msg", "")[:200])
        if cards:
            body = with_ask(body, "Which of my cards should I use for groceries, dining and travel, and why?")
        broker.audit.append("approval-app", "finance_viewed", tab="cards")
        return page(request, "Cards · Money", "<main class='prose finance wide'><h1 class=sr>Money</h1>" + body
                    + "</main>" + ui.foot(settings.today), active="/finance")

    async def finance_txn(request: Request) -> Response:
        if owner(request) is None:
            return page(request, "Forbidden", "<h1>Forbidden</h1>", 403)
        led = ledger_or_none()
        t = led.by_id.get(request.path_params["tid"]) if led is not None else None
        if t is None:
            return page(request, "Not found", "<main class=prose><h1>Not found</h1><p><a href=/finance/transactions>"
                        "Transactions</a></p></main>", 404, active="/finance")
        body = FP.transaction_page(led, t, csrf_token, request.query_params.get("msg", "")[:200],
                                   FRc.stored(settings.finance_dir, t.id) is not None, settings.chat.url,
                                   FW.load_cards(settings.finance_dir))
        broker.audit.append("approval-app", "finance_viewed", tab="transaction")
        return page(request, "Transaction · Money", "<main class='prose finance'><h1 class=sr>Money</h1>" + body
                    + "</main>" + ui.foot(settings.today), active="/finance")

    def money_page_response(request: Request, title: str, body: str, tab: str, wide: bool = True) -> Response:
        broker.audit.append("approval-app", "finance_viewed", tab=tab)
        return page(request, f"{title} · Money", f"<main class='prose finance{' wide' if wide else ''}'><h1 class=sr>Money"
                    "</h1>" + body + "</main>" + ui.foot(settings.today), active="/finance")

    def review_count(led) -> int:
        return len(FC.review_queue(led, FC.load_memory(settings.finance_dir)))

    async def finance_accounts(request: Request) -> Response:
        if owner(request) is None:
            return page(request, "Forbidden", "<h1>Forbidden</h1>", 403)
        led = ledger_or_none()
        if led is None:
            return no_ledger(request)
        from ..money_page import accounts_page

        t = fin_today()
        body = with_ask(accounts_page(led, t, review_count(led), request.query_params.get("period", "1m"),
                                      settings.chat.url, fin_overview(led, t)),
                        "Summarize my accounts: which balances moved this month and why?")
        return money_page_response(request, "Accounts", body, "accounts")

    async def finance_logo(request: Request) -> Response:
        if owner(request) is None:
            return Response("Forbidden", status_code=403)
        got = _logos.read(request.path_params["name"])
        if got is None:
            return Response("Not found", status_code=404)
        data, ctype = got
        # An SVG opened directly can't run scripts or load anything.
        return Response(data, media_type=ctype, headers={
            "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; sandbox",
            "X-Content-Type-Options": "nosniff", "Cache-Control": "private, max-age=3600"})

    async def finance_csv(request: Request) -> Response:
        if owner(request) is None:
            return page(request, "Forbidden", "<h1>Forbidden</h1>", 403)
        led = ledger_or_none()
        if led is None:
            return no_ledger(request)
        from ..money_page import accounts_csv, transactions_csv

        what = request.path_params["what"]
        if what not in ("accounts", "transactions"):
            return page(request, "Not found", "<h1>Not found</h1>", 404)
        q = request.query_params
        if what == "accounts":
            text = accounts_csv(led, fin_today())
        else:
            month = q.get("month", "")
            month = month if re.fullmatch(r"\d{4}-\d{2}", month) else ""
            cat = q.get("cat", "")[:80]
            cat = cat if (not cat or cat == "Transfer" or FC.CATEGORY_RE.fullmatch(cat)) else ""
            tag = q.get("tag", "")
            acct = q.get("acct", "")
            text = transactions_csv(led, fin_today(), month or None, cat, q.get("q", "")[:60],
                                    tag if FC.TAG_RE.fullmatch(tag) else "",
                                    acct if acct in FC.money_accounts(led) else "", q.get("all") == "1")
        broker.audit.append("approval-app", "finance_exported", what=what, size=len(text))
        return Response(text, media_type="text/csv", headers={
            "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
            "Content-Disposition": f'attachment; filename="lares-{what}.csv"'})

    async def finance_cashflow(request: Request) -> Response:
        if owner(request) is None:
            return page(request, "Forbidden", "<h1>Forbidden</h1>", 403)
        led = ledger_or_none()
        if led is None:
            return no_ledger(request)
        from ..money_page import cashflow_page

        q = request.query_params
        body = cashflow_page(led, fin_today(), review_count(led), q.get("g", "month"), q.get("p", "")[:10],
                             q.get("bi", "category"), q.get("bo", "category"), settings.chat.url)
        return money_page_response(request, "Cash flow", body, "cashflow")

    async def finance_recurring(request: Request) -> Response:
        if owner(request) is None:
            return page(request, "Forbidden", "<h1>Forbidden</h1>", 403)
        led = ledger_or_none()
        if led is None:
            return no_ledger(request)
        from ..money_page import recurring_page

        q, t = request.query_params, fin_today()
        month = q.get("month", "")
        body = recurring_page(led, t, subs_of(led, t), q.get("view", "month"),
                              month if re.fullmatch(r"\d{4}-\d{2}", month) else "", review_count(led), settings.chat.url)
        return money_page_response(request, "Recurring", body, "recurring")

    async def finance_goals(request: Request) -> Response:
        if owner(request) is None:
            return page(request, "Forbidden", "<h1>Forbidden</h1>", 403)
        led = ledger_or_none()
        if led is None:
            return no_ledger(request)
        from ..money_page import goals_page

        t = fin_today()
        body = goals_page(led, t, FD.debts(led, t, settings.finance_dir), review_count(led), settings.chat.url)
        return money_page_response(request, "Goals", body, "goals", wide=False)

    def with_ask(body: str, question: str) -> str:
        """An "Ask" link at the top of a Money page that opens local chat with the question filled in."""
        from ..money_page import ASK, MARK

        link = FP.ask_link(settings.chat.url, question, "Ask about this")
        if not link:
            return body
        if ASK in body:
            return body.replace(ASK, link, 1)
        if MARK in body:
            return body.replace(MARK, MARK + f"<div class=subrow>{link}</div>", 1)
        return body

    def subs_of(led, t):
        try:
            return FS.subscriptions(led, t)
        except Exception:  # noqa: BLE001  (a bad merchant row never takes the page down)
            return {}

    async def finance_budgets(request: Request) -> Response:
        if owner(request) is None:
            return page(request, "Forbidden", "<h1>Forbidden</h1>", 403)
        led = ledger_or_none()
        if led is None:
            return no_ledger(request)
        t = fin_today()
        review = len(FC.review_queue(led, FC.load_memory(settings.finance_dir)))
        from ..money_page import budget_page

        month = request.query_params.get("month", "")
        body = with_ask(budget_page(led, t, csrf_token, FB.load_plan(settings.finance_dir), subs_of(led, t),
                                    month if re.fullmatch(r"\d{4}-\d{2}", month) else "", review,
                                    request.query_params.get("msg", "")[:200], settings.chat.url),
                        "Which of my budgets are at risk this month, and what's driving it?")
        broker.audit.append("approval-app", "finance_viewed", tab="budgets")
        return page(request, "Budget · Money", "<main class='prose finance wide'><h1 class=sr>Money</h1>" + body
                    + "</main>" + ui.foot(settings.today), active="/finance")

    async def finance_debts(request: Request) -> Response:
        if owner(request) is None:
            return page(request, "Forbidden", "<h1>Forbidden</h1>", 403)
        led = ledger_or_none()
        if led is None:
            return no_ledger(request)
        t = fin_today()
        review = len(FC.review_queue(led, FC.load_memory(settings.finance_dir)))
        try:
            extra = parse_money(request.query_params.get("extra", "100")[:12])
        except ValueError:
            extra = Decimal(100)
        extra = min(max(extra, Decimal(0)), Decimal(100000))
        body = with_ask(FP.debts_page(FD.debts(led, t, settings.finance_dir), t, csrf_token, review,
                                      request.query_params.get("msg", "")[:200], extra),
                        "Walk me through my debt payoff options and what each would cost in interest.")
        broker.audit.append("approval-app", "finance_viewed", tab="debts")
        return page(request, "Debts · Money", "<main class='prose finance'><h1 class=sr>Money</h1>" + body
                    + "</main>" + ui.foot(settings.today), active="/finance")

    async def finance_receipt(request: Request) -> Response:
        if owner(request) is None or not same_origin(request):
            return page(request, "Forbidden", "<h1>Forbidden</h1>", 403)
        form = await request.form(max_files=1, max_fields=10)
        if not secrets.compare_digest(str(form.get("csrf", "")), csrf_token):
            return page(request, "Forbidden", "<h1>Stale or forged form; reload the page</h1>", 403)
        led = ledger_or_none()
        if led is None:
            return no_ledger(request)
        upload, text, token = form.get("file"), str(form.get("text", ""))[:8000], ""
        try:
            if upload is not None and getattr(upload, "filename", ""):
                data = await upload.read(FRc.MAX_BYTES + 1)
                ctype = (upload.content_type or "").split(";")[0].strip().lower()
                token = FRc.stash(settings.finance_dir, data, ctype)
                if not text.strip():
                    from ..documents import ocr

                    engine = ocr.default_engine()
                    if engine is None:
                        raise FRc.ReceiptError("reading photos needs this Mac's text recognition; paste the text instead")
                    text = await run_in_threadpool(engine, data, FRc.KINDS[ctype])
            if not text.strip():
                raise FRc.ReceiptError("add a photo or paste the receipt's text")
        except (FRc.ReceiptError, OSError) as exc:
            return RedirectResponse("/finance/transactions?msg=" + quote(str(exc)[:200]), 303)
        r = FRc.parse(text)
        matches = FRc.match(led, r, fin_today())
        broker.audit.append("approval-app", "finance_receipt_read", photo=bool(token), matches=len(matches))
        review = len(FC.review_queue(led, FC.load_memory(settings.finance_dir)))
        body = FP.receipt_page(r, matches, token, csrf_token, review)
        return page(request, "Receipt · Money", "<main class='prose finance'><h1 class=sr>Money</h1>" + body
                    + "</main>" + ui.foot(settings.today), active="/finance")

    async def finance_receipt_file(request: Request) -> Response:
        if owner(request) is None:
            return page(request, "Forbidden", "<h1>Forbidden</h1>", 403)
        path = FRc.stored(settings.finance_dir, request.path_params["tid"])
        if path is None:
            return page(request, "Not found", "<h1>Not found</h1>", 404)
        ctype = next((k for k, v in FRc.KINDS.items() if v == path.suffix), "application/octet-stream")
        broker.audit.append("approval-app", "finance_receipt_viewed")
        return Response(path.read_bytes(), media_type=ctype, headers={
            "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff", "Content-Disposition": "inline"})

    # ---- Setup without typing: checklist, drop-folder uploads, suggestions, batch review ----
    from .. import onboard as OB
    from .. import setup_page as SP
    from .. import suggest as SG
    from ..finance import batch as FBt
    from ..finance import setup as FSu

    def _inbox_in_background() -> None:
        from datetime import datetime as _dt2

        try:
            OB.run_inbox(settings, fin_today(), _dt2.now().astimezone())
        except Exception as exc:  # noqa: BLE001 - shown on the Setup page via the next run; never crash the app
            broker.audit.append("approval-app", "inbox_failed", error=type(exc).__name__)

    async def setup_page(request: Request) -> Response:
        if owner(request) is None:
            return page(request, "Forbidden", "<h1>Forbidden</h1>", 403)
        from ..ops import launchd as _L
        from ..ops import selfcheck as _SC

        def gather():
            from pathlib import Path

            agents = Path.home() / "Library" / "LaunchAgents"
            states = _L.status(agents) if any(agents.glob(f"{_L.PREFIX}*.plist")) else []
            try:
                from ..chat.models import Ollama

                names = [m.name for m in Ollama(settings.chat.ollama_url).models()]
            except Exception:  # noqa: BLE001 - shown as "not installed"
                names = []
            t = fin_today()
            steps = OB.checklist(settings, t, states, names)
            try:
                sugg = SG.collect(settings, t)
            except Exception:  # noqa: BLE001
                sugg = []
            from ..lifestyle.wardrobe_photos import proposed_path

            pp = proposed_path(settings.wardrobe_path)
            clothes = pp.read_text(encoding="utf-8").count("[[item]]") if pp.exists() else 0
            return steps, sugg, clothes, _SC.last(settings)[1]
        steps, sugg, clothes, findings = await run_in_threadpool(gather)
        body = SP.checklist_page(steps, csrf_token, OB.last_run(settings), sugg, clothes, findings,
                                 request.query_params.get("msg", "")[:200])
        broker.audit.append("approval-app", "setup_viewed", done=sum(s.done for s in steps), suggestions=len(sugg))
        return page(request, "Setup · Lares", body, active="/settings")

    async def _checked_form(request: Request, **limits):
        if owner(request) is None or not same_origin(request):
            return None, page(request, "Forbidden", "<h1>Forbidden</h1>", 403)
        form = await request.form(**limits)
        if not secrets.compare_digest(str(form.get("csrf", "")), csrf_token):
            return None, page(request, "Forbidden", "<h1>Stale or forged form; reload the page</h1>", 403)
        return form, None

    async def setup_upload(request: Request) -> Response:
        from starlette.background import BackgroundTask

        form, bad = await _checked_form(request, max_files=20, max_fields=5, max_part_size=26 * 1024 * 1024)
        if bad:
            return bad
        kind = str(form.get("kind", ""))
        saved, problems = 0, []
        for up in form.getlist("file")[:20]:
            if not getattr(up, "filename", ""):
                continue
            data = await up.read(26 * 1024 * 1024 + 1)
            try:
                OB.save_upload(settings, kind, up.filename, data)
                saved += 1
            except ValueError as exc:
                problems.append(str(exc))
        broker.audit.append("approval-app", "setup_upload", kind=kind if kind in OB.UPLOAD_KINDS else "?", files=saved,
                            refused=len(problems))
        msg = (f"Added {saved} file(s); filing them now. Reload in a minute to see the result."
               if saved else "No files added") + (" · " + problems[0] if problems else "")
        return RedirectResponse("/setup?msg=" + quote(msg[:200]), 303, headers=SECURITY_HEADERS,
                                background=BackgroundTask(_inbox_in_background) if saved else None)

    async def setup_suggest(request: Request) -> Response:
        form, bad = await _checked_form(request)
        if bad:
            return bad
        sid, do = str(form.get("id", ""))[:40], str(form.get("do", ""))
        try:
            if do == "accept":
                title = await run_in_threadpool(SG.accept, settings, sid, fin_today())
                msg = f"Added: {title}"
            else:
                SG.dismiss(settings, sid)
                msg = "Dismissed"
        except (ValueError, OSError) as exc:
            msg = str(exc)
        broker.audit.append("approval-app", "setup_suggestion", action="accept" if do == "accept" else "dismiss")
        from .. import waiting as WT

        dest = WT.back_to(form, "/setup")
        return RedirectResponse(dest + "?msg=" + quote(msg[:200]) + ("#inbox" if dest == "/" else "#suggest"), 303,
                                headers=SECURITY_HEADERS)

    # ---- linked people, merchants and trips ----
    def _events(day):
        try:
            from ..lifestyle.trips import read_events

            return read_events(settings, day)
        except Exception:  # noqa: BLE001 - no calendar is fine
            return []

    async def linked_index(request: Request) -> Response:
        if owner(request) is None:
            return page(request, "Forbidden", "<h1>Forbidden</h1>", 403)
        from .. import entities as EN
        from .. import linked_page as LP

        day = fin_today()

        def build():
            led = ledger_cache.get() if settings.ledger_path.exists() else None
            return LP.index(EN.people_index(settings), EN.merchant_index(settings, led, day) if led else [],
                            EN.trip_index(settings))
        body = await run_in_threadpool(build)
        broker.audit.append("approval-app", "linked_index")
        return page(request, "Linked", body, active="/")

    async def linked_entity(request: Request) -> Response:
        if owner(request) is None:
            return page(request, "Forbidden", "<h1>Forbidden</h1>", 403)
        from .. import entities as EN
        from .. import linked_page as LP

        kind, key = request.path_params["kind"], request.path_params["key"][:80]
        day = fin_today()

        def build():
            led = ledger_cache.get() if settings.ledger_path.exists() else None
            if kind == "merchant" and led is not None:
                from ..mail.store import MailStore

                return EN.merchant(settings, led, day, key, MailStore(settings.data_dir), vault)
            if kind == "trip":
                return EN.trip(settings, led, day, key, _events(day), vault)
            if kind == "person":
                return EN.person(settings, day, key, _events(day), broker.settle_view(), led)
            return None
        ent = await run_in_threadpool(build)
        if ent is None:
            return page(request, "Not found", "<main class=prose><h1>Not found</h1><p><a href=/linked>Back to "
                        "Linked</a></p></main>", 404)
        broker.audit.append("approval-app", "linked_entity", kind=kind, links=len(ent.links))
        return page(request, ent.name, LP.entity_page(ent, csrf_token, settings.chat.url,
                                                      str(request.query_params.get("msg", ""))[:200]), active="/")

    async def linked_action(request: Request) -> Response:
        form, bad = await _checked_form(request)
        if bad:
            return bad
        from .. import entities as EN

        what = request.url.path.rsplit("/", 1)[-1]
        a = str(form.get("other") or form.get("a") or "")[:80].upper()
        b = str(form.get("into") or form.get("b") or "")[:80].upper()
        try:
            if what == "merge":
                EN.merge(settings, a, b)
                dest, msg = EN.href("merchant", b), f"Merged {a.title()} into {b.title()}"
            elif what == "not-same":
                EN.not_same(settings, a, b)
                dest, msg = EN.href("merchant", b), "Kept apart"
            else:
                EN.unmerge(settings, a)
                back = str(form.get("back", ""))
                dest = back if back.startswith("/linked/merchant/") else "/linked"
                msg = f"{a.title()} is its own merchant again"
        except ValueError as exc:
            dest, msg = "/linked", str(exc)
        broker.audit.append("approval-app", "linked_" + what.replace("-", "_"))
        return RedirectResponse(dest + "?msg=" + quote(msg[:200]), 303, headers=SECURITY_HEADERS)

    async def experiments_page(request: Request) -> Response:
        from .. import experiments as EX
        from .. import intel_page as IP

        day = _today()
        if request.method == "POST":
            form, bad = await _checked_form(request, max_fields=6)
            if bad:
                return bad
            try:
                if str(form.get("do", "")) == "stop":
                    EX.stop(settings, str(form.get("id", ""))[:16], day)
                    msg = "Stopped. The result so far stays here."
                else:
                    x = EX.start(settings, str(form.get("title", "")), str(form.get("metric", "")),
                                 int(str(form.get("weeks", "0")) or 0), day)
                    msg = f"Started: {x.title}, from {date.fromisoformat(x.start):%a %d %b}"
            except ValueError as exc:
                msg = str(exc)
            broker.audit.append("approval-app", "experiment", action=str(form.get("do", "start"))[:8])
            return RedirectResponse("/experiments?msg=" + quote(msg[:200]), 303, headers=SECURITY_HEADERS)
        if owner(request) is None:
            return page(request, "Forbidden", "<h1>Forbidden</h1>", 403)
        items = await run_in_threadpool(lambda: [(x, EX.result(settings, x, day)) for x in reversed(EX.load(settings))])
        return page(request, "Experiments", IP.experiments_page(items, csrf_token,
                                                                str(request.query_params.get("msg", ""))[:200]),
                    active="/")

    async def visit_pack(request: Request) -> Response:
        if owner(request) is None:
            return page(request, "Forbidden", "<h1>Forbidden</h1>", 403)
        from .. import eventprep as EP2

        day = fin_today()
        pack = await run_in_threadpool(EP2.visit_pack, settings, day)
        broker.audit.append("approval-app", "visit_pack", flags=len(pack["flags"]), medicines=len(pack["medicines"]))
        return page(request, "Visit pack", EP2.visit_pack_page(pack, day), active="/")

    async def jobs_action(request: Request) -> Response:
        """Retry or dismiss a file a background job couldn't finish (Today's Inbox)."""
        form, bad = await _checked_form(request)
        if bad:
            return bad
        from .. import joblog as J
        from .. import waiting as WT

        iid, do = str(form.get("id", ""))[:200], str(form.get("do", ""))
        if do == "retry":
            if await run_in_threadpool(J.retry, settings, iid):
                await run_in_threadpool(_inbox_in_background)
                left = {i.id for i in J.open_items(settings)}
                msg = "Still didn't finish; see the reason below" if iid in left else "Done: it went through this time"
            else:
                msg = "That file isn't there any more"
        else:
            J.dismiss(settings, iid)
            msg = "Dismissed"
        broker.audit.append("approval-app", "job_item", action="retry" if do == "retry" else "dismiss")
        dest = WT.back_to(form, "/setup")
        return RedirectResponse(dest + "?msg=" + quote(msg) + ("#inbox" if dest == "/" else ""), 303,
                                headers=SECURITY_HEADERS)

    async def setup_clothes(request: Request) -> Response:
        form, bad = await _checked_form(request)
        if bad:
            return bad
        from ..lifestyle.wardrobe_photos import PhotoError
        from ..lifestyle.wardrobe_photos import accept as accept_clothes

        try:
            n = accept_clothes(settings.wardrobe_path)
            msg = f"Added {n} item(s) to your wardrobe"
        except (PhotoError, ValueError, OSError) as exc:
            msg = str(exc)
        broker.audit.append("approval-app", "setup_clothes_accepted")
        from .. import waiting as WT

        return RedirectResponse(WT.back_to(form, "/setup") + "?msg=" + quote(msg[:200]), 303, headers=SECURITY_HEADERS)

    async def finance_setup(request: Request) -> Response:
        if request.method == "POST":
            form, bad = await _checked_form(request)
            if bad:
                return bad
            ids = [str(x)[:120] for x in form.getlist("id")][:60]
            amounts = {i: str(form.get(f"amt_{i}", ""))[:12] for i in ids}
            n, problems = await run_in_threadpool(FSu.accept, ids, amounts, settings.ledger_path, settings.imports_dir,
                                                  settings.finance_dir, fin_today())
            broker.audit.append("approval-app", "finance_setup_applied", applied=n, problems=len(problems))
            msg = f"Applied {n}" + (" · " + problems[0] if problems else "")
            return RedirectResponse("/finance/setup?msg=" + quote(msg[:200]), 303, headers=SECURITY_HEADERS)
        if owner(request) is None:
            return page(request, "Forbidden", "<h1>Forbidden</h1>", 403)
        led = ledger_or_none()
        if led is None:
            return no_ledger(request)
        review = len(FC.review_queue(led, FC.load_memory(settings.finance_dir)))
        sugg = FSu.suggestions(led, fin_today(), settings.finance_dir)
        body = SP.finance_setup_page(sugg, csrf_token, review, request.query_params.get("msg", "")[:200])
        broker.audit.append("approval-app", "finance_viewed", tab="setup")
        return page(request, "Set up · Money", "<main class='prose finance'><h1 class=sr>Money</h1>" + body
                    + "</main>" + ui.foot(settings.today), active="/finance")

    async def finance_review(request: Request) -> Response:
        if request.method == "POST":
            form, bad = await _checked_form(request, max_fields=2000)
            if bad:
                return bad
            try:
                start, n = int(str(form.get("start", "0"))[:4]), min(int(str(form.get("n", "0"))[:4]), 400)
            except ValueError:
                start, n = 0, 0
            choices = []
            for i in range(start, n):
                cat = str(form.get(f"cat_{i}", ""))[:80]
                if not cat or cat == str(form.get(f"cur_{i}", "")):
                    continue
                ids = [x for x in str(form.get(f"ids_{i}", "")).split(",") if re.fullmatch(r"[A-Za-z0-9_-]{1,40}", x)]
                if ids:
                    choices.append((ids[:200], cat, str(form.get(f"p_{i}", ""))[:120]))
            try:
                changed = await run_in_threadpool(FBt.apply, settings.ledger_path, settings.imports_dir,
                                                  settings.finance_dir, choices)
                msg = f"Saved {changed} transaction(s) from {len(choices)} merchant(s)"
            except FC.CategorizeError as exc:
                msg = str(exc)
            broker.audit.append("approval-app", "finance_review_saved", merchants=len(choices))
            from .. import waiting as WT

            return RedirectResponse(WT.back_to(form, "/finance/review") + "?msg=" + quote(msg[:200]), 303,
                                    headers=SECURITY_HEADERS)
        if owner(request) is None:
            return page(request, "Forbidden", "<h1>Forbidden</h1>", 403)
        led = ledger_or_none()
        if led is None:
            return no_ledger(request)
        pend = FBt.pending_groups(led, settings.finance_dir)
        guessed = FBt.guessed_groups(led, settings.finance_dir, fin_today())
        cats = sorted(set(FC.categories(led)))
        review = len(FC.review_queue(led, FC.load_memory(settings.finance_dir)))
        body = SP.review_page(pend, guessed, cats, csrf_token, review, request.query_params.get("msg", "")[:200])
        broker.audit.append("approval-app", "finance_viewed", tab="review")
        return page(request, "Review · Money", "<main class='prose finance'><h1 class=sr>Money</h1>" + body
                    + "</main>" + ui.foot(settings.today), active="/finance")

    async def finance_post(request: Request) -> Response:
        who = owner(request)
        if who is None or not same_origin(request):
            return page(request, "Forbidden", "<h1>Forbidden</h1>", 403)
        form = await request.form()
        if not secrets.compare_digest(str(form.get("csrf", "")), csrf_token):
            return page(request, "Forbidden", "<h1>Stale or forged form; reload the page</h1>", 403)
        what = request.path_params["what"]
        back = "/finance/transactions"
        try:
            if what == "dashboard":
                from ..finance import views as FV

                chosen = [str(w) for w in form.getlist("w")][:30]
                def pos(w: str) -> int:
                    try:
                        return int(str(form.get(f"o_{w}", "99"))[:3])
                    except ValueError:
                        return 99
                FV.save_dashboard(settings.finance_dir, sorted(chosen, key=pos))
                broker.audit.append("approval-app", "finance_dashboard_saved", cards=len(chosen))
                return RedirectResponse("/finance", status_code=303, headers=SECURITY_HEADERS)
            if what in ("event-add", "event-remove"):
                from ..finance import views as FV

                back = "/finance/forecast"
                if what == "event-add":
                    FV.add_event(settings.finance_dir, str(form.get("kind", "")), str(form.get("year", ""))[:4],
                                 str(form.get("amount", ""))[:16], str(form.get("monthly", ""))[:16],
                                 str(form.get("label", ""))[:40], fin_today())
                else:
                    try:
                        FV.remove_event(settings.finance_dir, int(str(form.get("i", "-1"))[:3]))
                    except ValueError:
                        pass
                broker.audit.append("approval-app", "finance_life_event", action=what)
                return RedirectResponse("/finance/forecast?msg=" + quote("Saved"), status_code=303,
                                        headers=SECURITY_HEADERS)
            if what == "categorize":
                tid, account = str(form.get("id", ""))[:40], str(form.get("account", ""))[:80]
                led = ledger_cache.get()
                ids = FC.same_merchant_ids(led, tid) if form.get("all") == "1" else [tid]
                n = FC.recategorize(settings.ledger_path, settings.imports_dir, ids or [tid], account)
                if form.get("always") == "1" and tid in led.by_id:
                    FC.remember(settings.finance_dir, led.by_id[tid].payee, account)
                broker.audit.append("approval-app", "finance_categorized", count=n, remembered=form.get("always") == "1")
                msg = f"Saved {n} transaction{'s' if n != 1 else ''} as {FP.pretty(account)}"
                if form.get("from") == "detail":
                    back = f"/finance/t/{quote(tid)}"
            elif what == "category":
                account = str(form.get("account", "")).strip()[:80]
                FC.add_category(settings.ledger_path, settings.imports_dir, account, fin_today())
                broker.audit.append("approval-app", "finance_category_added")
                msg = f"Added {FP.pretty(account)}"
            elif what in ("asset-add", "asset-value", "asset-class"):
                back = "/finance/assets"
                if what == "asset-add":
                    FA.record(settings.ledger_path, settings.imports_dir, str(form.get("name", "")),
                              str(form.get("kind", "")), str(form.get("value", "")), fin_today())
                    msg = "Asset added"
                elif what == "asset-value":
                    FA.revalue(settings.ledger_path, settings.imports_dir, str(form.get("account", ""))[:120],
                               str(form.get("value", "")), fin_today())
                    msg = "Value updated"
                else:
                    FA.set_class(settings.finance_dir, str(form.get("commodity", ""))[:24],
                                 str(form.get("asset_class", ""))[:40])
                    msg = "Asset class saved"
                broker.audit.append("approval-app", "finance_" + what.replace("-", "_"))
            elif what == "retirement":
                back = "/finance/forecast"

                def num(name: str, blank: float) -> float:
                    raw = str(form.get(name, "")).strip()[:16]
                    return blank if not raw else float(parse_money(raw))
                FF.save_plan(settings.finance_dir, FF.Plan(
                    age=int(str(form.get("age", "0"))[:3] or 0), retire_age=int(str(form.get("retire_age", "65"))[:3] or 65),
                    invested=num("invested", 0.0), monthly=num("monthly", -1.0), yearly_spend=num("yearly_spend", 0.0)))
                broker.audit.append("approval-app", "finance_retirement_updated")
                msg = "Saved"
            elif what == "receipt-attach":
                tid = str(form.get("id", ""))[:40]
                FRc.attach(settings.ledger_path, settings.imports_dir, settings.finance_dir, tid,
                           str(form.get("token", ""))[:20])
                back = f"/finance/t/{quote(tid)}"
                broker.audit.append("approval-app", "finance_receipt_attached", photo=bool(form.get("token")))
                msg = "Receipt attached" if form.get("token") else "Tagged #receipt"
            elif what == "card-save":
                back = "/finance/cards"
                rules = [FW.Rule([str(x)[:80] for x in form.getlist(f"r{i}_cats")][:20],
                                 float(str(form.get(f"r{i}_rate", "") or 0)[:8]),
                                 float(str(form.get(f"r{i}_cap", "") or 0).replace(",", "")[:12]),
                                 str(form.get(f"r{i}_period", "year"))[:8]) for i in range(FP.RULE_ROWS)]
                card = FW.Card(str(form.get("name", ""))[:40], str(form.get("account", ""))[:120],
                               float(str(form.get("base", "1") or 1)[:8]), float(str(form.get("cpp", "1") or 1)[:8]),
                               float(str(form.get("fee", "0") or 0).replace(",", "")[:10]),
                               [r for r in rules if r.categories and r.rate])
                FW.upsert(settings.finance_dir, ledger_cache.get(), card, str(form.get("old_name", ""))[:40])
                broker.audit.append("approval-app", "finance_card_saved", rules=len(card.rules))
                msg = "Card saved"
            elif what == "card-remove":
                back = "/finance/cards"
                FW.remove(settings.finance_dir, str(form.get("name", ""))[:40])
                broker.audit.append("approval-app", "finance_card_removed")
                msg = "Card removed"
            elif what == "split":
                tid = str(form.get("id", ""))[:40]
                back = f"/finance/t/{quote(tid)}"
                pairs = list(zip([str(x)[:80] for x in form.getlist("part_account")],
                                 [str(x)[:20] for x in form.getlist("part_amount")], strict=False))[:8]
                FC.split(settings.ledger_path, settings.imports_dir, tid, pairs)
                broker.audit.append("approval-app", "finance_split", parts=sum(1 for a, _ in pairs if a))
                msg = "Split saved"
            elif what == "tags":
                tid = str(form.get("id", ""))[:40]
                back = f"/finance/t/{quote(tid)}"
                FC.set_tags(settings.ledger_path, settings.imports_dir, tid,
                            re.split(r"[\s,]+", str(form.get("tags", ""))[:200]))
                broker.audit.append("approval-app", "finance_tagged")
                msg = "Tags saved"
            elif what == "rule-add":
                account = str(form.get("account", ""))[:80]
                FC.add_rule(settings.ledger_path, str(form.get("contains", "")), account)
                n = (FC.apply_rules_to_review(settings.ledger_path, settings.imports_dir, settings.finance_dir)
                     if form.get("apply") == "1" else 0)
                broker.audit.append("approval-app", "finance_rule_added", applied=n)
                msg = f"Rule added{f'; it categorized {n} waiting transaction' + ('s' if n != 1 else '') if n else ''}"
            elif what == "rule-delete":
                FC.delete_rule(settings.finance_dir, str(form.get("contains", ""))[:60])
                broker.audit.append("approval-app", "finance_rule_deleted")
                msg = "Rule removed"
            elif what == "merchant-forget":
                FC.forget_merchant(settings.finance_dir, str(form.get("key", ""))[:120])
                broker.audit.append("approval-app", "finance_merchant_forgotten")
                msg = "Forgotten"
            elif what == "budget-set":
                back = "/finance/budgets"
                account = str(form.get("account", ""))[:80]
                plan = FB.load_plan(settings.finance_dir)
                FB.set_budget(settings.ledger_path, settings.imports_dir, account, str(form.get("amount", "")), fin_today())
                if form.get("has_rollover") == "1":  # the per-category form has the checkbox; "Add a budget" doesn't
                    plan.rollover = [a for a in plan.rollover if a != account] + ([account] if form.get("rollover") == "1" else [])
                    FB.save_plan(settings.finance_dir, plan)
                broker.audit.append("approval-app", "budget_set")
                msg = f"Budget saved for {FP.pretty(account)}"
            elif what == "budget-mode":
                back = "/finance/budgets"
                plan = FB.load_plan(settings.finance_dir)
                plan.mode = str(form.get("mode", "category")) if form.get("mode") in FB.MODES else "category"
                raw = str(form.get("flex_amount", "")).strip()
                plan.flex_amount = parse_money(raw) if raw else None
                if plan.flex_amount is not None and plan.flex_amount < 0:
                    raise ValueError("the flexible amount can't be negative")
                FB.save_plan(settings.finance_dir, plan)
                broker.audit.append("approval-app", "budget_mode_set", mode=plan.mode)
                msg = "Saved"
            elif what == "debt-add":
                back = "/finance/debts"
                FD.record(settings.ledger_path, settings.imports_dir, str(form.get("name", "")),
                          str(form.get("kind", "")), str(form.get("owed", "")), fin_today(),
                          str(form.get("apr", "")), str(form.get("payment", "")), str(form.get("due_day", "")))
                broker.audit.append("approval-app", "debt_recorded")
                msg = "Debt recorded"
            elif what == "debt-update":
                back = "/finance/debts"
                acct = str(form.get("account", ""))[:120]
                FD.save_details(settings.ledger_path, acct, str(form.get("apr", "")), str(form.get("payment", "")),
                                str(form.get("due_day", "")))
                FD.update_balance(settings.ledger_path, settings.imports_dir, acct, str(form.get("owed", "")), fin_today())
                broker.audit.append("approval-app", "debt_updated")
                msg = "Saved"
            else:
                return page(request, "Not found", "<h1>Not found</h1>", 404)
        except (FC.CategorizeError, FD.DebtError, FB.BudgetError, FA.AssetError, FRc.ReceiptError, FW.RewardsError, ValueError, ArithmeticError) as exc:
            msg = str(exc)
        return RedirectResponse(f"{back}?msg={quote(msg)}", status_code=303, headers=SECURITY_HEADERS)

    async def reports(request: Request) -> Response:
        if owner(request) is None:
            return page(request, "Forbidden", "<h1>Forbidden</h1>", 403)
        kinds = {"finance": ("Finance", "wallet"), "health": ("Health and fitness", "health"),
                 "lifestyle": ("Lifestyle", "people"), "digest": ("Weekly digest", "inbox")}

        def row(f):
            kind, _, rest = f.stem.partition("-")
            label, ico = kinds.get(kind, (kind.title(), "doc"))
            day = rest.removeprefix("weekly-")
            try:
                when = "Week ending " + _dt.strptime(day, "%Y-%m-%d").strftime("%a %d %b %Y")
            except ValueError:
                when = html.escape(day)
            return (f'<li><span class="ico sm">{ui.icon(ico, 18)}</span><span class=grow>'
                    f'<a href="/reports/{html.escape(f.name)}">{html.escape(label)}</a>'
                    f'<span class=muted>{when}</span></span></li>')
        items = "".join(row(f) for f in report_files()[:52])
        return page(request, "Reports", "<main class=prose><h1>Reports</h1>"
                    f"<p class=muted>{html.escape(ui.say(settings.today, 'reports_intro', 'Written every Sunday on this Mac by Lares code.'))}</p>"
                    + (f"<ul class=list>{items}</ul>" if items else "<p>No reports yet.</p>") + "</main>",
                    active="/reports")

    async def report(request: Request) -> Response:
        if owner(request) is None:
            return page(request, "Forbidden", "<h1>Forbidden</h1>", 403)
        name = request.path_params["name"]
        if name in ("finance", "health", "lifestyle", "digest"):  # latest report for an area
            match = next((f for f in report_files() if f.name.startswith(f"{name}-")), None)
        else:
            match = next((f for f in report_files() if f.name == name), None) if report_name.match(name) else None
        if match is None:
            return page(request, "Not found", "<h1>Not found</h1>", 404)
        text = html.escape(match.read_text())
        text = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", text)
        return page(request, match.stem, f'<main class=prose><p><a href="/reports">← All reports</a></p>'
                    f'<pre class=report>{text}</pre></main>',
                    active="/reports")

    # ---- intelligence layer: log, brief, noticed, goals, review, recap, me, phone app ----------------

    def _ask():
        from ..localmodel import asker

        return asker(settings) if settings.chat.default_model or settings.finance.model else None

    def _back(path: str, msg: str) -> Response:
        return RedirectResponse(f"{path}?msg={quote(msg[:160])}", status_code=303, headers=SECURITY_HEADERS)

    def _intel(mode: str, first_visit: bool = False) -> dict:
        """Brief, weekly goals, 'I noticed' and trip cards for Today. Each part fails quietly on its own."""
        from .. import brief as BR
        from .. import goals as G
        from .. import insights as IN
        from .. import intel_page as IP
        from .. import reviews as R

        day, out = _today(), {}
        try:
            b, writing = BR.ensure(settings, day, BR.EVENING if mode == ui.EVENING else BR.MORNING, _ask())
            out["brief"] = IP.brief_block(b, writing)
        except Exception:  # noqa: BLE001, S110
            pass
        side = ""
        try:
            from .. import goalcheck as GC

            led = ledger_cache.get() if settings.ledger_path.exists() else None
            side += IP.goals_panel(GC.annotate(settings, G.week(settings, G.active(settings, day)), day, led),
                                   csrf_token)
        except Exception:  # noqa: BLE001, S110
            pass
        try:
            from .. import experiments as EX

            side += IP.experiments_panel([(x, EX.result(settings, x, day)) for x in EX.active(settings, day)])
        except Exception:  # noqa: BLE001, S110
            pass
        try:
            side += IP.noticed_panel(IN.reworded(settings, IN.ranked(settings, day), None), csrf_token,
                                     chat_url=settings.chat.url)
        except Exception:  # noqa: BLE001, S110
            pass
        out["side"] = side
        try:
            from .. import welcome_page as WP

            out["brief"] = out.get("brief", "") + WP.welcome_cards(WP.empty_areas(settings), first_visit)
        except Exception:  # noqa: BLE001, S110
            pass
        try:
            out["main"] = IP.trip_cards(R.trip_cards(settings, day, vault))
        except Exception:  # noqa: BLE001, S110
            pass
        try:
            from .. import waiting as WT

            out["inbox"] = WT.section(WT.collect(settings, day, ledger_or_none()), csrf_token)
        except Exception:  # noqa: BLE001, S110
            pass
        try:
            from .. import upcoming as UP

            out["side"] = UP.panel(UP.collect(settings, day, vault), day, csrf_token,
                                   chat_url=settings.chat.url) + out.get("side", "")
        except Exception:  # noqa: BLE001, S110
            pass
        try:
            from .. import eventprep as EP

            out["side"] = EP.panel(EP.everything(settings, day, vault), day, settings.chat.url) + out.get("side", "")
        except Exception:  # noqa: BLE001, S110
            pass
        return out

    async def search_page(request: Request) -> Response:
        from .. import search as SR

        if request.method == "POST":
            got = await json_guard(request)
            if isinstance(got, Response):
                return got
            q = str(got[1].get("q", ""))[:SR.MAX_QUERY]
            out = await run_in_threadpool(SR.run, settings, q, _today(), ledger_or_none(), vault)
            broker.audit.append("approval-app", "search", query_chars=len(q), results=len(out["results"]),
                                failed=out["failed"])
            return JSONResponse(out, headers=SECURITY_HEADERS)
        if owner(request) is None:
            return page(request, "Forbidden", "<h1>Forbidden</h1>", 403)
        return page(request, "Search", SR.page_html(csrf_token) + ui.foot(settings.today), active="/")

    async def search_script(request: Request) -> Response:
        from ..search import SEARCH_JS

        return Response(SEARCH_JS, media_type="text/javascript", headers=SECURITY_HEADERS)

    async def upcoming(request: Request) -> Response:
        from .. import upcoming as UP

        day = _today()
        if request.method == "POST":
            form, bad = await _checked_form(request)
            if bad:
                return bad
            try:
                UP.mark(settings, str(form.get("key", ""))[:16], str(form.get("do", "")), day)
                msg = "Snoozed for 3 days" if form.get("do") == "snooze" else "Marked done"
            except ValueError as exc:
                msg = str(exc)
            broker.audit.append("approval-app", "upcoming_marked", action=str(form.get("do", ""))[:8])
            back = "/" if str(form.get("back", "")) == "/" else "/upcoming"
            return RedirectResponse(back + "?msg=" + quote(msg) + ("#upcoming" if back == "/" else ""), 303,
                                    headers=SECURITY_HEADERS)
        if owner(request) is None:
            return page(request, "Forbidden", "<h1>Forbidden</h1>", 403)
        events = await run_in_threadpool(UP.collect, settings, day, vault)
        broker.audit.append("approval-app", "upcoming_viewed", items=len(events))
        return page(request, "Coming up", UP.page(events, day, csrf_token, request.query_params.get("msg", "")[:120], settings.chat.url)
                    + ui.foot(settings.today), active="/")

    async def log_page(request: Request) -> Response:
        from .. import intel_page as IP
        from .. import quicklog as QL

        if request.method == "GET":
            if owner(request) is None:
                return page(request, "Forbidden", "<h1>Forbidden</h1>", 403)
            body = IP.log_page(csrf_token, request.query_params.get("msg", "")[:200], bool(settings.chat.whisper_url))
            return page(request, "Log · Lares", body, active="/")
        form, bad = await _checked_form(request, max_fields=5)
        if bad:
            return bad
        try:
            d = QL.draft(settings, str(form.get("text", "")), _ask(), now(), broker)
        except QL.QuickLogError as exc:
            return _back("/log", str(exc))
        broker.audit.append("approval-app", "quicklog_drafted", kind=d.kind, via=d.via, chars=len(d.text))
        return RedirectResponse(f"/log/{d.id}", status_code=303, headers=SECURITY_HEADERS)

    async def log_draft(request: Request) -> Response:
        from .. import intel_page as IP
        from .. import quicklog as QL

        if owner(request) is None:
            return page(request, "Forbidden", "<h1>Forbidden</h1>", 403)
        d = QL.DraftStore(settings).get(request.path_params["did"][:20])
        if d is None:
            return _back("/log", "That card expired; write it again")
        body = IP.draft_page(d, csrf_token, QL.categories(settings), QL.money_accounts(settings),
                             QL.friends(broker), QL.people(settings), settings.chat.url)
        return page(request, "Check and save · Lares", body, active="/")

    async def log_save(request: Request) -> Response:
        from .. import quicklog as QL

        form, bad = await _checked_form(request, max_fields=20)
        if bad:
            return bad
        store = QL.DraftStore(settings)
        d = store.get(str(form.get("id", ""))[:20])
        if d is None:
            return _back("/log", "That card expired; write it again")
        edits = {k: str(v)[:120] for k, v in form.items() if k not in ("csrf", "id")}
        try:
            said = QL.save(settings, d, edits, _today(), now(), broker, owner(request) or "owner")
        except (QL.QuickLogError, ValueError) as exc:
            return RedirectResponse(f"/log/{d.id}?msg={quote(str(exc)[:160])}", status_code=303,
                                    headers=SECURITY_HEADERS)
        store.drop(d.id)
        broker.audit.append("approval-app", "quicklog_saved", kind=d.kind, undoable=bool(said.undo))
        extra = (f"&undo={quote(said.undo)}" if said.undo else "") + (f"&edit={quote(said.link)}" if said.link else "")
        return RedirectResponse(f"/?msg={quote(('Saved: ' + said)[:160])}{extra}", status_code=303,
                                headers=SECURITY_HEADERS)

    async def log_undo(request: Request) -> Response:
        from .. import quicklog as QL

        form, bad = await _checked_form(request, max_fields=3)
        if bad:
            return bad
        try:
            msg = QL.undo(settings, str(form.get("token", "")), now(), broker, owner(request) or "owner")
        except (QL.QuickLogError, BrokerError) as exc:
            msg = str(exc)
        broker.audit.append("approval-app", "quicklog_undo", ok=msg.startswith("Undone"))
        return _back("/", msg)

    async def log_retype(request: Request) -> Response:
        from .. import quicklog as QL

        form, bad = await _checked_form(request, max_fields=5)
        if bad:
            return bad
        store = QL.DraftStore(settings)
        d = store.get(str(form.get("id", ""))[:20])
        kind = str(form.get("kind", ""))
        if d is None or kind not in QL.KINDS:
            return _back("/log", "That card expired; write it again")
        k, fields, problems = QL.check(settings, {"kind": kind, **d.fields}, d.text, broker)
        d.kind, d.fields, d.problems, d.summary, d.via = k, fields, problems, QL.summary(k, fields), "rule"
        store.put(d, now())
        return RedirectResponse(f"/log/{d.id}", status_code=303, headers=SECURITY_HEADERS)

    async def log_voice(request: Request) -> Response:
        from ..chat.voice import MAX_WAV_BYTES, VoiceError, Whisper

        if owner(request) is None or not same_origin(request):
            return JSONResponse({"error": "forbidden"}, status_code=403, headers=SECURITY_HEADERS)
        if not secrets.compare_digest(request.headers.get("x-csrf", ""), csrf_token):
            return JSONResponse({"error": "reload the page"}, status_code=403, headers=SECURITY_HEADERS)
        if not settings.chat.whisper_url:
            return JSONResponse({"error": "voice is off"}, status_code=400, headers=SECURITY_HEADERS)
        data = b""
        async for part in request.stream():
            data += part
            if len(data) > MAX_WAV_BYTES:
                return JSONResponse({"error": "too long"}, status_code=413, headers=SECURITY_HEADERS)
        try:
            import asyncio

            text = clean_untrusted(await asyncio.to_thread(Whisper(settings.chat.whisper_url).transcribe, data), 2000)
        except VoiceError as exc:
            return JSONResponse({"error": str(exc)[:80]}, status_code=400, headers=SECURITY_HEADERS)
        broker.audit.append("approval-app", "quicklog_voice", bytes=len(data), chars=len(text))
        return JSONResponse({"text": text}, headers=SECURITY_HEADERS)

    async def qlog_script(request: Request) -> Response:
        from ..intel_page import QLOG_JS

        return Response(QLOG_JS, media_type="text/javascript", headers=SECURITY_HEADERS)

    async def welcome(request: Request) -> Response:
        from .. import welcome_page as WP

        if owner(request) is None:
            return page(request, "Forbidden", "<h1>Forbidden</h1>", 403)
        broker.audit.append("approval-app", "tour_viewed")
        return page(request, "Welcome · Lares", WP.tour_page(), active="/")

    async def welcome_done(request: Request) -> Response:
        resp = RedirectResponse("/", status_code=303, headers=SECURITY_HEADERS)
        resp.set_cookie("lares_welcomed", "1", max_age=60 * 60 * 24 * 365 * 5, path="/", httponly=True,
                        samesite="strict")
        return resp

    async def tour_script(request: Request) -> Response:
        from ..welcome_page import TOUR_JS

        return Response(TOUR_JS, media_type="text/javascript", headers=SECURITY_HEADERS)

    async def manifest(request: Request) -> Response:
        from ..pwa import manifest as mf

        return Response(mf(), media_type="application/manifest+json", headers=SECURITY_HEADERS)

    async def app_icon(request: Request) -> Response:
        from ..pwa import SIZES, icon

        size = int(request.path_params["size"])
        if size not in SIZES:
            return Response("not found", status_code=404, headers=SECURITY_HEADERS)
        return Response(icon(size), media_type="image/png", headers=SECURITY_HEADERS)

    async def noticed(request: Request) -> Response:
        from .. import insights as IN
        from .. import intel_page as IP

        if owner(request) is None:
            return page(request, "Forbidden", "<h1>Forbidden</h1>", 403)
        items = IN.reworded(settings, IN.ranked(settings, _today()), None)
        broker.audit.append("approval-app", "noticed_viewed", shown=len(items))
        return page(request, "I noticed · Lares", IP.noticed_page(items, csrf_token, request.query_params.get("msg", "")[:200],
                                                              chat_url=settings.chat.url),
                    active="/")

    async def wiki(request: Request) -> Response:
        from ..notes import wiki_page as WPG

        if owner(request) is None:
            return page(request, "Forbidden", "<h1>Forbidden</h1>", 403)
        body = WPG.page(settings, csrf_token, _today(), request.query_params.get("msg", "")[:200])
        return page(request, "Wiki · Lares", body, active="/")

    async def wiki_action(request: Request) -> Response:
        from ..notes import wiki as W

        form, bad = await _checked_form(request, max_fields=4, max_files=0)
        if bad:
            return bad
        action = request.url.path.rsplit("/", 1)[-1]
        f = {k: str(form.get(k, ""))[:80] for k in ("name", "into", "a", "b")}
        try:
            if action == "merge":
                W.merge(settings, f["name"], f["into"], _today())
                msg = f"Merged {f['name']} into {f['into']}."
            elif action == "unmerge":
                W.unmerge(settings, f["name"], _today())
                msg = f"{f['name']} is its own topic again."
            else:
                W.keep_apart(settings, f["a"], f["b"])
                msg = "Kept apart. You won't see that pair again."
        except (W.WikiError, OSError) as exc:
            msg = f"Couldn't do that: {exc}"
        broker.audit.append("approval-app", "wiki_" + action)
        return _back("/wiki", msg)

    async def noticed_hide(request: Request) -> Response:
        from .. import insights as IN

        form, bad = await _checked_form(request, max_fields=3)
        if bad:
            return bad
        iid = str(form.get("id", ""))
        if re.fullmatch(r"[a-z]{3,10}_[0-9a-f]{10}", iid):
            IN.not_useful(settings, iid)
            broker.audit.append("approval-app", "noticed_hidden", kind=iid.split("_", 1)[0])
        back = "/noticed" if "/noticed" in request.headers.get("referer", "") else "/"
        return _back(back, "Hidden. You'll see fewer like it.")

    async def goals_toggle(request: Request) -> Response:
        from .. import goals as G

        form, bad = await _checked_form(request, max_fields=3)
        if bad:
            return bad
        G.toggle(settings, _today(), str(form.get("id", ""))[:16])
        return RedirectResponse("/", status_code=303, headers=SECURITY_HEADERS)

    async def review_week(request: Request) -> Response:
        import asyncio

        from .. import goals as G
        from .. import intel_page as IP
        from .. import reviews as R

        if request.method == "POST":
            form, bad = await _checked_form(request, max_fields=6)
            if bad:
                return bad
            day = _today()
            target = day + timedelta(days=1) if day.weekday() == 6 else day  # on Sunday, plan the coming week
            saved = G.set_week(settings, target, [str(x) for x in form.getlist("goal")])
            broker.audit.append("approval-app", "weekly_goals_set", goals=len(saved))
            return _back("/", f"Saved {len(saved)} goal(s) for the week")
        if owner(request) is None:
            return page(request, "Forbidden", "<h1>Forbidden</h1>", 403)
        day = _today()
        secs = await asyncio.to_thread(R.week_sections, settings, day)
        ask = _ask()
        story = await asyncio.to_thread(R.week_story, secs, ask) if request.query_params.get("write") else []
        target = day + timedelta(days=1) if day.weekday() == 6 else day
        current = G.week(settings, target)
        suggested = await asyncio.to_thread(R.suggest_goals, secs, ask) if not current and ask else []
        broker.audit.append("approval-app", "weekly_review_viewed", sections=len(secs))
        body = IP.review_page(secs, story, suggested, current, csrf_token, settings.chat.url,
                              request.query_params.get("msg", "")[:200])
        if not story:
            body = body.replace("<div class=rgrid>", "<p><a href='/review/week?write=1'>Sum up my week in words</a></p>"
                                "<div class=rgrid>", 1)
        return page(request, "Your week · Lares", body, active="/journal")

    async def recap(request: Request) -> Response:
        import asyncio

        from .. import intel_page as IP
        from .. import reviews as R

        if owner(request) is None:
            return page(request, "Forbidden", "<h1>Forbidden</h1>", 403)
        m = request.query_params.get("m", "")
        if m and not re.fullmatch(r"20\d\d-(0[1-9]|1[0-2])", m):
            m = ""
        day = _today()
        key, secs = await asyncio.to_thread(R.month_sections, settings, m or None, day)
        story = await asyncio.to_thread(R.month_story, settings, key, secs, _ask())
        start, _end = R.month_bounds(key, day)
        prev = (start - timedelta(days=1)).strftime("%Y-%m")
        nxt_start = (start + timedelta(days=32)).replace(day=1)
        nxt = nxt_start.strftime("%Y-%m") if nxt_start <= day.replace(day=1) - timedelta(days=1) else None
        broker.audit.append("approval-app", "recap_viewed", month=key)
        return page(request, f"Your {key} · Lares", IP.recap_page(key, secs, story, prev, nxt), active="/journal")

    async def me_page(request: Request) -> Response:
        from .. import intel_page as IP
        from .. import me as ME

        if request.method == "POST":
            form, bad = await _checked_form(request, max_fields=3)
            if bad:
                return bad
            try:
                ok = ME.remove(settings, str(form.get("what", ""))[:200], _today())
            except (ValueError, OSError) as exc:
                return _back("/me", str(exc))
            broker.audit.append("approval-app", "me_removed", kind=str(form.get("what", "")).split(":", 1)[0], ok=ok)
            return _back("/me", "Removed" if ok else "Nothing to remove")
        if owner(request) is None:
            return page(request, "Forbidden", "<h1>Forbidden</h1>", 403)
        groups = ME.everything(settings, _today())
        broker.audit.append("approval-app", "me_viewed", lines=sum(len(g.lines) for g in groups))
        return page(request, "About you · Lares", IP.me_page(groups, csrf_token, request.query_params.get("msg", "")[:200]),
                    active="/settings")

    def lifestyle_store():
        from ..lifestyle.store import LifestyleStore

        return LifestyleStore(settings.lifestyle_db_path)

    def _today():
        if today is not None:
            return today()
        from ..mcp_finance import default_today

        return default_today()

    async def checkin(request: Request) -> Response:
        if owner(request) is None:
            return page(request, "Forbidden", "<h1>Forbidden</h1>", 403)
        from ..lifestyle import checkin_page as CP
        from ..lifestyle import wellbeing as B

        if request.method == "GET":
            return page(request, "Weekly check-in", "<main class=prose>" + CP.render_form(
                csrf_token, B.week_of(_today()).isoformat()) + "</main>", active="/checkin")
        if not same_origin(request):
            return page(request, "Forbidden", "<h1>Cross-site request refused</h1>", 403)
        form = await request.form()
        if not secrets.compare_digest(str(form.get("csrf", "")), csrf_token):
            return page(request, "Forbidden", "<h1>Bad form token</h1>", 403)
        from datetime import datetime

        from ..mcp_lifestyle import body_signals

        store = lifestyle_store()
        try:
            scores = B.save_checkin(store, _today(), CP.parse_form(form), datetime.now(UTC).isoformat())
        except ValueError as exc:
            return page(request, "Check-in", f"<h1>Not saved</h1><p>{html.escape(str(exc))}</p>", 400)
        broker.audit.append("approval-app", "checkin_saved", week=B.week_of(_today()).isoformat())
        result = CP.render_result(scores, B.assess(store, _today(), body_signals(settings, _today())))
        return page(request, "Check-in saved", f"<main class=prose>{result}</main>", active="/checkin")

    async def health_home(request: Request) -> Response:
        from ..health import health_page as HP

        if owner(request) is None:
            return page(request, "Forbidden", "<h1>Forbidden</h1>", 403)
        body = HP.checkups(settings, csrf_token, _today(), str(request.query_params.get("test", ""))[:40],
                           str(request.query_params.get("msg", ""))[:200])
        return page(request, "Checkups · Lares", body, active="/health")

    async def health_medicines(request: Request) -> Response:
        from ..health import health_page as HP

        if owner(request) is None:
            return page(request, "Forbidden", "<h1>Forbidden</h1>", 403)
        return page(request, "Medicines · Lares", HP.medicines(settings, _today()), active="/health/medicines")

    async def health_report(request: Request) -> Response:
        import tempfile
        from pathlib import Path as _P

        from ..health import lab_pdf as LP
        from ..health import labs as LB
        from ..health.store import HealthStore

        form, bad = await _checked_form(request, max_files=1, max_fields=4, max_part_size=26 * 1024 * 1024)
        if bad:
            return bad
        up = form.get("file")
        name = str(getattr(up, "filename", "") or "")
        suffix = _P(name).suffix.lower()
        if suffix not in (".pdf", ".csv", ".json"):
            return RedirectResponse("/health?msg=" + quote("Choose a PDF, CSV or FHIR JSON file."), 303,
                                    headers=SECURITY_HEADERS)
        data = await up.read(25 * 1024 * 1024 + 1)
        if len(data) > 25 * 1024 * 1024:
            return RedirectResponse("/health?msg=" + quote("That file is over 25 MB."), 303, headers=SECURITY_HEADERS)
        when = None
        raw = str(form.get("date", "")).strip()
        if raw:
            try:
                when = date.fromisoformat(raw)
            except ValueError:
                when = None
        store = HealthStore(settings.health_db_path)
        with tempfile.TemporaryDirectory() as tmp:  # parsers read from a path; the copy is gone after this block
            path = _P(tmp) / f"report{suffix}"
            path.write_bytes(data)
            path.chmod(0o600)
            try:
                if suffix == ".pdf":
                    summary, _, _ = LP.import_pdf(path, store, collected_on=when)
                elif suffix == ".csv":
                    summary = LB.import_csv(path, store)
                else:
                    summary = LB.import_fhir(path, store)
            except Exception as exc:  # noqa: BLE001 - a bad file is reported, never a crash
                broker.audit.append("approval-app", "lab_report_failed", kind=suffix, error=type(exc).__name__)
                return RedirectResponse("/health?msg=" + quote("Couldn't read that report."), 303,
                                        headers=SECURITY_HEADERS)
        broker.audit.append("approval-app", "lab_report_added", kind=suffix, added=summary.added,
                            duplicates=summary.duplicates, unmapped=len(summary.unmapped))
        msg = f"Read {summary.added} result{'s' if summary.added != 1 else ''}"
        if summary.duplicates:
            msg += f" ({summary.duplicates} already here)"
        if summary.errors:
            msg += f". {len(summary.errors)} line(s) couldn't be read"
        if summary.added == 0 and not summary.duplicates:
            msg = "No results found in that file. If it's a scan, try the lab's PDF or a CSV."
        return RedirectResponse("/health?msg=" + quote(msg[:200]), 303, headers=SECURITY_HEADERS)

    def _skin_vault_ready() -> bool:
        return (settings.data_dir / "documents" / "recipients.txt").exists()

    async def skin_page(request: Request) -> Response:
        from ..health import skin_page as SP
        from ..health import skincare as SK

        if owner(request) is None:
            return page(request, "Forbidden", "<h1>Forbidden</h1>", 403)
        if request.method == "GET":
            try:
                back = int(request.query_params.get("back", "4"))
            except ValueError:
                back = 4
            body = SP.render(SK.SkinStore(settings), csrf_token, _today(), _skin_vault_ready(),
                             str(request.query_params.get("angle", "front"))[:10], back if back in (4, 8, 12) else 4,
                             str(request.query_params.get("msg", ""))[:200], settings.health.skin_vision_model)
            return page(request, "Skin & hair · Lares", body, active="/health/skin")
        form, bad = await _checked_form(request, max_files=4, max_fields=20, max_part_size=SK.MAX_PHOTO + 1024)
        if bad:
            return bad
        from datetime import datetime

        store = SK.SkinStore(settings)
        stamp = datetime.now(UTC).isoformat(timespec="seconds")
        do = str(form.get("do", ""))
        read_after = False
        try:
            if do == "add":
                area, _, slot = str(form.get("slot", "")).partition(":")
                store.add_step(area, slot, str(form.get("product", "")), str(form.get("note", "")), stamp)
                broker.audit.append("approval-app", "skin_step_added", area=area, slot=slot)
                msg = "Step added."
            elif do == "remove":
                ok = store.remove_step(str(form.get("id", ""))[:20])
                broker.audit.append("approval-app", "skin_step_removed", found=ok)
                msg = "Step removed." if ok else "That step was already gone."
            elif do == "checkin":
                week = SK.week_of(_today())
                ratings = {}
                for k in SK.RATING_KEYS:
                    v = str(form.get(k, ""))
                    if v.isdigit():
                        ratings[k] = int(v)
                days = str(form.get("days", "")).strip()
                store.save_checkin(week, ratings, int(days) if days.isdigit() else None,
                                   str(form.get("note", "")), stamp)
                photos, refused = 0, []
                for a in SK.ANGLE_KEYS:
                    up = form.get(f"photo_{a}")
                    if not getattr(up, "filename", ""):
                        continue
                    data = await up.read(SK.MAX_PHOTO + 1)
                    if not data:
                        continue
                    try:
                        store.add_photo(week, a, data, stamp)
                        photos += 1
                    except SK.SkinError as exc:
                        refused.append(str(exc))
                broker.audit.append("approval-app", "skin_checkin_saved", week=week.isoformat(),
                                    rated=len(ratings), photos=photos, refused=len(refused))
                msg = "Check-in saved" + (f" with {photos} photo{'s' if photos != 1 else ''}" if photos else "") + "."
                if refused:
                    msg += " A photo wasn't saved: " + refused[0]
                if photos and settings.health.skin_vision_model:
                    read_after = True
                    msg += " Your local model is reading the photos now."
            elif do == "read":
                if not settings.health.skin_vision_model:
                    msg = "Set [health] skin_vision_model in config.toml first."
                else:
                    read_after = True
                    msg = "Your local model is reading the photos. Refresh in a minute."
            else:
                msg = "Nothing to do."
        except SK.SkinError as exc:
            msg = f"Not saved: {exc}"
        background = None
        if read_after:
            from starlette.background import BackgroundTask

            background = BackgroundTask(_read_skin_photos, do == "read")
        return RedirectResponse("/health/skin?msg=" + quote(msg[:200]), 303, headers=SECURITY_HEADERS,
                                background=background)

    def _read_skin_photos(again: bool) -> None:
        """Runs after the response: the local vision model reads photos it hasn't read yet."""
        from datetime import datetime

        from ..health import skincare as SK

        try:
            vision = SK.LocalSkinVision(settings.health.skin_vision_model, settings.health.ollama_url)
            counts = SK.read_photos(SK.SkinStore(settings), vision, SK.vault_identity(settings),
                                    datetime.now(UTC).isoformat(timespec="seconds"), only_new=not again)
        except SK.SkinError as exc:
            broker.audit.append("approval-app", "skin_photos_read_failed", reason=str(exc)[:120])
            return
        broker.audit.append("approval-app", "skin_photos_read", model=settings.health.skin_vision_model, **counts)

    # ---- vault: documents by person and folder ----
    def _vault():
        from ..documents.vault import Vault

        nonlocal vault
        if vault is None and (settings.data_dir / "documents" / "recipients.txt").exists():
            vault = Vault(settings)
        return vault

    def _last_filed() -> list[dict]:
        import json as _json
        from datetime import datetime as _dt

        path = settings.data_dir / OB.LAST
        try:
            run = _json.loads(path.read_text())
            at = _dt.fromisoformat(run["at"])
        except (OSError, ValueError, KeyError, TypeError):
            return []
        age = (_dt.now(at.tzinfo) - at).total_seconds() if at.tzinfo else 1e9
        return list(run.get("documents") or []) if age < 6 * 3600 else []

    async def mail_page(request: Request) -> Response:
        from datetime import datetime

        from .. import waiting as WT
        from ..mail import triage as TG
        from ..mail.store import MailStore

        if owner(request) is None:
            return page(request, "Forbidden", "<h1>Forbidden</h1>", 403)
        store = MailStore(settings.data_dir)
        if request.method == "POST":
            form, bad = await _checked_form(request)
            if bad:
                return bad
            key, do = str(form.get("key", ""))[:60], str(form.get("do", ""))
            try:
                TG.mark(store, key, do, fin_today(), datetime.now())
                broker.audit.append("approval-ui", "mail_item", action=do, kind=key.split(":", 1)[0])
                msg = {"done": "Marked done.", "dismiss": "Hidden.", "snooze": "Hidden for 3 days.",
                       "reopen": "Back on the list."}.get(do, "")
            except ValueError as exc:
                msg = str(exc)
            dest = WT.back_to(form, "/mail")
            sep = "&" if "?" in dest else "?"
            return RedirectResponse(f"{dest}{sep}msg={quote(msg)}", 303, headers=SECURITY_HEADERS)
        cfg = settings.email
        items = await run_in_threadpool(TG.collect, store, fin_today(), 30, cfg.reply_days, cfg.followup_days)
        body = TG.page(items, fin_today(), csrf_token, store.get_sync("synced_at") if store.path.exists() else "",
                       cfg.enabled or bool(items), str(request.query_params.get("msg", ""))[:200],
                       bool(cfg.sent_folder) or not cfg.enabled)
        return page(request, "Email · Lares", f"<main class='prose wide mail'>{body}</main>", active="/mail")

    async def vault_open(request: Request) -> Response:
        """A document asked for in chat (or on the Vault page): open it after Face ID or the one-time code."""
        from ..documents.vault import VaultError

        who = owner(request)
        if who is None:
            return page(request, "Forbidden", "<h1>Forbidden</h1>", 403)
        v = _vault()
        did = request.path_params["did"][:20]
        try:
            d = v.get(did) if v is not None else None
        except VaultError:
            d = None
        if d is None:
            return page(request, "Not found", "<h1>Not found</h1><p><a href='/vault'>Vault</a></p>", 404)
        if request.method == "GET":
            exp = f" · expires {html.escape(d.expires_on)}" if d.expires_on else ""
            num = f" · number ends {html.escape(d.number_hint)}" if d.number_hint else ""
            flash = str(request.query_params.get("msg", ""))[:160]
            body = (f"<main class='prose vault'><h1>{html.escape(d.title)}</h1>"
                    + (f"<p class=flash>Not opened: {html.escape(flash)}</p>" if flash else "")
                    + "<section class='card panel'>"
                    + f"<p class=muted>{html.escape(v.person_name(d.person))} · {html.escape(d.kind.replace('_', ' '))}"
                    f"{exp}{num}</p><p>Opening shows the file in this browser once. Confirm it's you:</p>"
                    f"<div class=actions>{code_form(f'/vault/open/{html.escape(d.id)}', f'o:{html.escape(d.id)}:open', 'Open')}"
                    "</div><p class=muted>It's decrypted on the Mac only for this view, and the opening is logged."
                    "</p></section><p><a href='/vault'>Vault</a></p></main>")
            return page(request, f"{d.title} · Lares", body, active="/vault")
        if not same_origin(request):
            return page(request, "Forbidden", "<h1>Cross-origin request refused</h1>", 403)
        form = await request.form()
        if not secrets.compare_digest(str(form.get("csrf", "")), csrf_token):
            return page(request, "Forbidden", "<h1>Stale or forged form; reload the page</h1>", 403)
        try:
            second_factor(request, form, f"o:{d.id}:open", str(form.get("code", "")))()
            rel = v.request_release(d.id, "Opened by the owner", who)
            _, data = v.redeem(v.approve_release(rel.id, approver=who))
        except (BrokerError, VaultError) as exc:
            return RedirectResponse(f"/vault/open/{d.id}?msg={quote(str(exc))}", 303, headers=SECURITY_HEADERS)
        broker.audit.append("approval-ui", "vault_open", doc=d.id, kind=d.kind)
        kinds = {".pdf": "application/pdf", ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
                 ".heic": "image/heic", ".txt": "text/plain; charset=utf-8"}
        safe = re.sub(r"[^A-Za-z0-9._-]+", "-", d.title)[:60] or d.id
        return Response(data, media_type=kinds.get(d.ext.lower(), "application/octet-stream"), headers={
            **SECURITY_HEADERS, "Cache-Control": "no-store", "Content-Disposition": f'inline; filename="{safe}{d.ext}"'})

    async def vault_page(request: Request) -> Response:
        from ..documents import vault_page as VP
        from ..documents.vault import RELATIONS, VaultError

        if owner(request) is None:
            return page(request, "Forbidden", "<h1>Forbidden</h1>", 403)
        v = _vault()
        if request.method == "GET":
            if v is None:
                body = ("<main class='prose vault'><h1>Vault</h1><section class='card panel'><h2>Set up the vault key"
                        "</h2><p>Documents are encrypted with a key kept in your Keychain. Create it once in Terminal, "
                        "and write the printed key on paper:</p><pre>uv run lares docs init-key</pre>"
                        "<p class=muted>Then reload this page.</p></section></main>")
                return page(request, "Vault · Lares", body, active="/vault")
            q = request.query_params
            body = await run_in_threadpool(VP.render, v, csrf_token, fin_today(), str(q.get("who", ""))[:30],
                                           str(q.get("folder", ""))[:20], str(q.get("msg", ""))[:200], _last_filed())
            return page(request, "Vault · Lares", body, active="/vault")
        form, bad = await _checked_form(request)
        if bad:
            return bad
        if v is None:
            return RedirectResponse("/vault", 303, headers=SECURITY_HEADERS)
        do, did = str(form.get("do", "")), str(form.get("id", ""))[:20]
        dest = "/vault"
        try:
            if do == "person_add":
                rel = str(form.get("relation", ""))
                p = v.add_person(str(form.get("name", "")), rel if rel in RELATIONS else "other",
                                 str(form.get("aliases", "")).split(","))
                msg, dest = f"Added {p.name}. Drop their documents in with “Whose are they?” set to them.", \
                    f"/vault?who={quote(p.id)}"
            elif do == "me":
                v.set_my_name(str(form.get("name", "")), str(form.get("aliases", "")).split(","))
                msg = "Saved your name."
            elif do == "person_remove":
                v.remove_person(did)
                msg = "Removed."
            elif do == "seen":
                stage = str(form.get("stage", ""))
                v.mark_seen(did, int(stage) if stage.isdigit() else 0)
                msg = "Got it. The next reminder comes at the next step."
                dest = "/vault#expiring"
            elif do == "refile":
                from datetime import date as _date

                exp = str(form.get("expires", "")).strip()
                try:
                    exp_d = _date.fromisoformat(exp) if exp else None
                except ValueError:
                    raise VaultError("that expiry date isn't valid") from None
                d = await run_in_threadpool(v.refile, did, person=str(form.get("person", ""))[:30] or None,
                                            kind=str(form.get("kind", ""))[:30] or None,
                                            title=str(form.get("title", ""))[:120] or None, expires_on=exp_d)
                msg = f"Saved {d.title}."
                dest = f"/vault?who={quote(d.person)}&folder={d.folder}"
            elif do == "copy":
                r = v.request_release(did, "Asked for on the Vault page", owner(request) or "owner")
                msg = f"Copy requested ({r.id}). Approve it on Today with your one-time code."
            else:
                msg = "Nothing to do."
        except VaultError as exc:
            msg = f"Not done: {exc}"
        broker.audit.append("approval-app", "vault_action", action=do[:20])
        sep = "&" if "?" in dest.split("#")[0] else "?"
        base, _, frag = dest.partition("#")
        return RedirectResponse(f"{base}{sep}msg={quote(msg[:200])}" + (f"#{frag}" if frag else ""), 303,
                                headers=SECURITY_HEADERS)

    async def vault_upload(request: Request) -> Response:
        from starlette.background import BackgroundTask

        form, bad = await _checked_form(request, max_files=20, max_fields=5, max_part_size=26 * 1024 * 1024)
        if bad:
            return bad
        v = _vault()
        if v is None:
            return RedirectResponse("/vault", 303, headers=SECURITY_HEADERS)
        who = str(form.get("who", ""))[:30]
        sub = who if who and who in v.person_ids() else None
        saved, problems = 0, []
        for up in form.getlist("file")[:20]:
            if not getattr(up, "filename", ""):
                continue
            data = await up.read(26 * 1024 * 1024 + 1)
            try:
                OB.save_upload(settings, "document", up.filename, data, subfolder=sub)
                saved += 1
            except ValueError as exc:
                problems.append(str(exc))
        broker.audit.append("approval-app", "vault_upload", files=saved, refused=len(problems), person_set=bool(sub))
        msg = (f"Added {saved} file{'s' if saved != 1 else ''}; reading and filing on this Mac now. "
               "Reload in a minute." if saved else "No files added") + (" · " + problems[0] if problems else "")
        return RedirectResponse("/vault?msg=" + quote(msg[:200]), 303, headers=SECURITY_HEADERS,
                                background=BackgroundTask(_inbox_in_background) if saved else None)

    async def skin_photo(request: Request) -> Response:
        from ..health import skincare as SK

        if owner(request) is None:
            return Response("Forbidden", 403, headers=SECURITY_HEADERS)
        pid = str(request.path_params["pid"])[:20]
        try:
            data, media = SK.SkinStore(settings).photo(pid, SK.vault_identity(settings))
        except (SK.SkinError, FileNotFoundError):
            return Response("Not found", 404, headers=SECURITY_HEADERS)
        broker.audit.append("approval-app", "skin_photo_viewed", photo=pid)
        return Response(data, media_type=media, headers={**SECURITY_HEADERS, "Cache-Control": "no-store, private"})

    async def healthz(request: Request) -> Response:
        return Response("ok", media_type="text/plain")

    from ..capture import make_route

    capture_route = make_route(settings, capture_token, owner, _today, now)

    return Starlette(
        routes=[
            Route("/", index),
            Route("/p/{pid}/{action:str}", decide, methods=["POST"]),
            Route("/r/{rid}/{action:str}", decide_release, methods=["POST"]),
            Route("/download", download, methods=["POST"]),
            Route("/finance", finance),
            Route("/finance/transactions", finance_transactions),
            Route("/finance/debts", finance_debts),
            Route("/finance/budgets", finance_budgets),
            Route("/finance/assets", finance_assets),
            Route("/finance/reports", finance_reports),
            Route("/finance/forecast", finance_forecast),
            Route("/finance/cards", finance_cards),
            Route("/finance/t/{tid:str}", finance_txn),
            Route("/finance/receipt/{tid:str}", finance_receipt_file),
            Route("/finance/receipt", finance_receipt, methods=["POST"]),
            Route("/finance/splits", splits_page),
            Route("/finance/accounts", finance_accounts),
            Route("/finance/cashflow", finance_cashflow),
            Route("/finance/recurring", finance_recurring),
            Route("/finance/goals", finance_goals),
            Route("/finance/setup", finance_setup, methods=["GET", "POST"]),
            Route("/finance/review", finance_review, methods=["GET", "POST"]),
            Route("/setup", setup_page),
            Route("/setup/upload", setup_upload, methods=["POST"]),
            Route("/setup/suggest", setup_suggest, methods=["POST"]),
            Route("/jobs", jobs_action, methods=["POST"]),
            Route("/prep/visit", visit_pack),
            Route("/experiments", experiments_page, methods=["GET", "POST"]),
            Route("/linked", linked_index),
            Route("/linked/{kind:str}/{key:str}", linked_entity),
            Route("/linked/merge", linked_action, methods=["POST"]),
            Route("/linked/unmerge", linked_action, methods=["POST"]),
            Route("/linked/not-same", linked_action, methods=["POST"]),
            Route("/setup/clothes", setup_clothes, methods=["POST"]),
            Route("/finance/{what:str}.csv", finance_csv),
            Route("/finance/icon/{name:str}", finance_logo),
            Route("/finance/{what:str}", finance_post, methods=["POST"]),
            Route("/splits", splits_redirect),
            Route("/splits/{what:str}", splits_post, methods=["POST"]),
            Route("/music/{action:str}", music_post, methods=["POST"]),
            Route("/reports", reports),
            Route("/reports/{name:str}", report),
            Route("/checkin", checkin, methods=["GET", "POST"]),
            Route("/health", health_home),
            Route("/health/medicines", health_medicines),
            Route("/health/report", health_report, methods=["POST"]),
            Route("/health/skin", skin_page, methods=["GET", "POST"]),
            Route("/health/skin/photo/{pid:str}", skin_photo),
            Route("/vault", vault_page, methods=["GET", "POST"]),
            Route("/vault/open/{did:str}", vault_open, methods=["GET", "POST"]),
            Route("/mail", mail_page, methods=["GET", "POST"]),
            Route("/vault/upload", vault_upload, methods=["POST"]),
            Route("/log", log_page, methods=["GET", "POST"]),
            Route("/log/save", log_save, methods=["POST"]),
            Route("/log/retype", log_retype, methods=["POST"]),
            Route("/log/undo", log_undo, methods=["POST"]),
            Route("/log/voice", log_voice, methods=["POST"]),
            Route("/log/{did:str}", log_draft),
            Route("/noticed", noticed),
            Route("/wiki", wiki),
            Route("/wiki/merge", wiki_action, methods=["POST"]),
            Route("/wiki/unmerge", wiki_action, methods=["POST"]),
            Route("/wiki/apart", wiki_action, methods=["POST"]),
            Route("/upcoming", upcoming, methods=["GET", "POST"]),
            Route("/search", search_page, methods=["GET", "POST"]),
            Route("/static/search.js", search_script),
            Route("/noticed/hide", noticed_hide, methods=["POST"]),
            Route("/goals/toggle", goals_toggle, methods=["POST"]),
            Route("/review/week", review_week, methods=["GET", "POST"]),
            Route("/recap", recap),
            Route("/me", me_page, methods=["GET", "POST"]),
            Route("/manifest.webmanifest", manifest),
            Route("/welcome", welcome),
            Route("/welcome/done", welcome_done),
            Route("/static/tour.js", tour_script),
            Route("/static/qlog.js", qlog_script),
            Route("/static/icon-{size:int}.png", app_icon),
            Route("/journal", journal, methods=["GET", "POST"]),
            Route("/api/capture", capture_route, methods=["POST"]),
            Route("/g/{gid}/{action:str}", decide_cloud, methods=["POST"]),
            Route("/healthz", healthz),
            Route("/passkeys", pk_page),
            Route("/settings", settings_page),
            Route("/settings/shortcut", shortcut_key, methods=["POST"]),
            Route("/settings/shortcut/revoke", shortcut_revoke, methods=["POST"]),
            Route("/api/shortcut/log", shortcut_log, methods=["POST"]),
            Route("/api/shortcut/file", shortcut_file, methods=["POST"]),
            Route("/api/shortcut/health", shortcut_health, methods=["POST"]),
            Route("/static/shell.js", shell_script),
            Route("/passkeys/challenge", pk_challenge, methods=["POST"]),
            Route("/passkeys/register-options", pk_register_options, methods=["POST"]),
            Route("/passkeys/register", pk_register, methods=["POST"]),
            Route("/static/passkey.js", pk_script),
            Route("/static/nwchart.js", nwchart_script),
            Route("/static/charts.js", charts_script),
            Route("/signin", signin_page),
            Route("/signin/options", signin_options, methods=["POST"]),
            Route("/signin/passkey", signin_passkey, methods=["POST"]),
            Route("/signin/code", signin_code, methods=["POST"]),
            Route("/signout", signout, methods=["POST"]),
            Route("/session/ping", session_ping, methods=["POST"]),
            Route("/session/idle", session_idle, methods=["POST"]),
            Route("/static/session.js", session_script),
            Route("/static/signin.js", signin_script),
        ],
        middleware=[Middleware(TrustedHostMiddleware, allowed_hosts=allowed_hosts),
                    Middleware(SS.SignInGate, sessions=sess, open_paths=OPEN_PATHS, open_prefixes=("/static/icon-",))],
    )
