"""What's playing on Spotify, for the Today page (docs/SETUP.md section 43).

Least information out:
- Sign-in is Spotify's PKCE flow from the command line (`lares spotify connect`): no client secret
  exists, the redirect goes to this Mac's loopback address, and the `state` value is checked.
- Two scopes only: read what's currently playing, and play/pause/skip.
- The refresh token lives in the Keychain ("spotify_refresh_token"); access tokens stay in memory.
- One narrow client: fixed endpoints on accounts.spotify.com and api.spotify.com (loopback allowed
  for the fake), no redirects followed. Nothing about you is sent beyond the token.
- Nothing from Spotify is stored on disk (Spotify's developer terms forbid keeping their content), and
  the model has no Spotify tool. The audit log records the action and the HTTP status, never a title.
- Track and artist names are untrusted text: invisible characters are stripped and length is capped.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlencode, urlparse

import httpx

from ..audit import AuditLog
from ..config import Settings
from ..textsafe import strip_invisible

SPOTIFY_REFRESH = "spotify_refresh_token"  # noqa: S105 - Keychain entry name, not a secret
ACCOUNTS_HOST = "accounts.spotify.com"
API_HOST = "api.spotify.com"
LOOPBACK = {"127.0.0.1", "localhost", "::1"}
SCOPES = "user-read-currently-playing user-modify-playback-state"
TRACK_ID = re.compile(r"[0-9A-Za-z]{22}")
ACTIONS = {"play": ("PUT", "/v1/me/player/play"), "pause": ("PUT", "/v1/me/player/pause"),
           "next": ("POST", "/v1/me/player/next")}
MAX_TEXT = 120


class SpotifyError(RuntimeError):
    pass


def check_url(url: str, host: str) -> str:
    u = urlparse(url)
    ok = (u.scheme == "https" and u.hostname == host) or (u.scheme in ("http", "https") and u.hostname in LOOPBACK)
    if ok and not u.username and not u.password and u.path in ("", "/"):
        return url.rstrip("/")
    raise SpotifyError(f"refusing Spotify URL {url!r}: only https://{host} (or a local fake) is allowed")


def _text(v) -> str:
    t = strip_invisible(str(v or "")).replace("\n", " ").strip()
    return t[:MAX_TEXT] + ("…" if len(t) > MAX_TEXT else "")


@dataclass
class NowPlaying:
    title: str
    artist: str
    is_playing: bool
    url: str = ""  # an open.spotify.com link for the owner to click; never requested by Lares
    csrf: str = ""  # filled in by the page that shows the controls


class SpotifyClient:
    def __init__(self, client_id: str, refresh_token: str, *, accounts_url: str = "https://accounts.spotify.com",
                 api_url: str = "https://api.spotify.com", transport: httpx.BaseTransport | None = None,
                 save_refresh: Callable[[str], None] | None = None, audit: AuditLog | None = None,
                 clock: Callable[[], float] = time.monotonic):
        if not re.fullmatch(r"[0-9a-f]{32}", client_id or ""):
            raise SpotifyError("no Spotify client ID: set [spotify] client_id")
        if not refresh_token:
            raise SpotifyError("not connected: run `lares spotify connect`")
        self.client_id, self.refresh_token = client_id, refresh_token
        self.accounts = check_url(accounts_url, ACCOUNTS_HOST)
        self.api = check_url(api_url, API_HOST)
        self.http = httpx.Client(transport=transport, timeout=10, follow_redirects=False)
        self.save_refresh, self.audit, self.clock = save_refresh, audit, clock
        self._access, self._expires = "", 0.0

    def _log(self, event: str, status: int) -> None:
        if self.audit is not None:
            self.audit.append("spotify", event, status=status)

    def _token(self) -> str:
        if self._access and self.clock() < self._expires - 30:
            return self._access
        try:
            r = self.http.post(f"{self.accounts}/api/token", data={
                "grant_type": "refresh_token", "refresh_token": self.refresh_token, "client_id": self.client_id})
        except httpx.HTTPError:
            raise SpotifyError("couldn't reach Spotify") from None
        self._log("token_refresh", r.status_code)
        if r.status_code in (400, 401):
            raise SpotifyError("Spotify sign-in expired or was revoked: run `lares spotify connect`")
        if r.status_code != 200:
            raise SpotifyError(f"Spotify sign-in returned HTTP {r.status_code}")
        try:
            data = r.json()
            access = str(data["access_token"])
            expires = float(data.get("expires_in", 3600))
        except (ValueError, KeyError, TypeError):
            raise SpotifyError("unexpected reply from Spotify sign-in") from None
        new_refresh = data.get("refresh_token")
        if isinstance(new_refresh, str) and new_refresh and new_refresh != self.refresh_token:
            self.refresh_token = new_refresh  # Spotify rotates refresh tokens; keep the new one
            if self.save_refresh is not None:
                self.save_refresh(new_refresh)
        self._access, self._expires = access, self.clock() + expires
        return access

    def _call(self, method: str, path: str, event: str) -> httpx.Response:
        try:
            r = self.http.request(method, f"{self.api}{path}", headers={"Authorization": f"Bearer {self._token()}"})
        except httpx.HTTPError:
            raise SpotifyError("couldn't reach Spotify") from None
        self._log(event, r.status_code)
        if r.status_code == 401:
            self._access = ""
            raise SpotifyError("Spotify refused the sign-in: run `lares spotify connect`")
        return r

    def now_playing(self) -> NowPlaying | None:
        r = self._call("GET", "/v1/me/player/currently-playing", "now_playing")
        if r.status_code == 204:
            return None
        if r.status_code != 200:
            raise SpotifyError(f"Spotify returned HTTP {r.status_code}")
        try:
            data = r.json()
        except ValueError:
            raise SpotifyError("Spotify sent something that isn't JSON") from None
        item = data.get("item") if isinstance(data, dict) else None
        if not isinstance(item, dict) or not item.get("name"):
            return None  # an ad, a podcast we didn't ask about, or nothing
        artists = [a.get("name") for a in item.get("artists") or [] if isinstance(a, dict) and a.get("name")]
        tid = item.get("id")
        url = f"https://open.spotify.com/track/{tid}" if isinstance(tid, str) and TRACK_ID.fullmatch(tid) else ""
        return NowPlaying(_text(item["name"]), _text(", ".join(artists[:3]) or "Unknown artist"),
                          bool(data.get("is_playing")), url)

    def control(self, action: str) -> None:
        if action not in ACTIONS:
            raise SpotifyError(f"unknown action {action!r}")
        method, path = ACTIONS[action]
        r = self._call(method, path, f"control_{action}")
        if r.status_code == 404:
            raise SpotifyError("No active Spotify device. Start playing on your phone or Mac first.")
        if r.status_code == 403:
            raise SpotifyError("Spotify didn't allow that right now (it needs Premium, or the player refused).")
        if r.status_code >= 300:
            raise SpotifyError(f"Spotify returned HTTP {r.status_code}")


def client_from_settings(settings: Settings, transport: httpx.BaseTransport | None = None) -> SpotifyClient:
    from ..broker.secrets import get_secret, set_secret

    cfg = settings.spotify
    if not cfg.enabled:
        raise SpotifyError("Spotify isn't turned on: set [spotify] enabled = true")

    def save(token: str) -> None:
        if settings.secret_backend == "keychain":  # noqa: S105 (backend name)
            set_secret(settings, SPOTIFY_REFRESH, token)

    return SpotifyClient(cfg.client_id, get_secret(settings, SPOTIFY_REFRESH) or "", accounts_url=cfg.accounts_url,
                         api_url=cfg.api_url, transport=transport, save_refresh=save,
                         audit=AuditLog(settings.audit_log_path))


# ------------------------------------------------------------------ sign-in (PKCE)
def pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(64)[:96]
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return verifier, challenge


def authorize_url(accounts_url: str, client_id: str, redirect_uri: str, challenge: str, state: str) -> str:
    base = check_url(accounts_url, ACCOUNTS_HOST)
    return f"{base}/authorize?" + urlencode({
        "client_id": client_id, "response_type": "code", "redirect_uri": redirect_uri,
        "code_challenge_method": "S256", "code_challenge": challenge, "scope": SCOPES, "state": state})


def exchange_code(accounts_url: str, client_id: str, code: str, redirect_uri: str, verifier: str,
                  transport: httpx.BaseTransport | None = None) -> str:
    base = check_url(accounts_url, ACCOUNTS_HOST)
    with httpx.Client(transport=transport, timeout=15, follow_redirects=False) as http:
        try:
            r = http.post(f"{base}/api/token", data={
                "grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri,
                "client_id": client_id, "code_verifier": verifier})
        except httpx.HTTPError:
            raise SpotifyError("couldn't reach Spotify") from None
    if r.status_code != 200:
        raise SpotifyError(f"Spotify sign-in failed (HTTP {r.status_code})")
    try:
        token = r.json()["refresh_token"]
    except (ValueError, KeyError, TypeError):
        raise SpotifyError("Spotify didn't return a refresh token") from None
    if not isinstance(token, str) or not token:
        raise SpotifyError("Spotify didn't return a refresh token")
    return token


def connect(settings: Settings, open_browser: Callable[[str], object], *, transport: httpx.BaseTransport | None = None,
            timeout: float = 300) -> str:
    """Run the sign-in: open Spotify's consent page, catch the redirect on 127.0.0.1, return the refresh token."""
    cfg = settings.spotify
    if not re.fullmatch(r"[0-9a-f]{32}", cfg.client_id or ""):
        raise SpotifyError("set [spotify] client_id first (from your app in the Spotify developer dashboard)")
    verifier, challenge = pkce_pair()
    state = secrets.token_urlsafe(24)
    redirect = f"http://127.0.0.1:{cfg.redirect_port}/callback"
    got: dict[str, str] = {}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 - http.server API
            u = urlparse(self.path)
            q = {k: v[0] for k, v in parse_qs(u.query).items()}
            if u.path != "/callback":
                self.send_response(404)
                self.end_headers()
                return
            if hmac.compare_digest(q.get("state", ""), state):
                got.update(q)
                msg = "Spotify is connected to Lares. You can close this tab."
            else:
                msg = "That sign-in didn't match. Run `lares spotify connect` again."
            body = f"<!doctype html><meta charset=utf-8><title>Lares</title><p>{msg}</p>".encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):  # keep the code out of terminal logs
            return

    server = HTTPServer(("127.0.0.1", cfg.redirect_port), Handler)
    server.timeout = 1
    deadline = time.monotonic() + timeout
    threading.Thread(target=open_browser, args=(authorize_url(cfg.accounts_url, cfg.client_id, redirect, challenge,
                                                                state),), daemon=True).start()
    try:
        while not got and time.monotonic() < deadline:
            server.handle_request()
    finally:
        server.server_close()
    if not got:
        raise SpotifyError("no answer from Spotify in time; run `lares spotify connect` again")
    if got.get("error") or not got.get("code"):
        raise SpotifyError(f"Spotify sign-in was cancelled ({got.get('error', 'no code')})")
    return exchange_code(cfg.accounts_url, cfg.client_id, got["code"], redirect, verifier, transport)
