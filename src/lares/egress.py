"""Every host Lares code may contact, and why. tests/test_harness.py fails if source code names
a host that isn't listed here, so adding a new outside service is always a reviewed change.

Each entry: host -> (module that talks to it, what is sent).
"""

from __future__ import annotations

ALLOWED_HOSTS: dict[str, tuple[str, str]] = {
    "secure.splitwise.com": ("broker.splitwise", "an approved expense: amount, description from a fixed list, friend id"),
    "api.hevyapp.com": ("fitness.hevy", "GET only, with your Hevy API key; nothing about you is sent"),
    "geocoding-api.open-meteo.com": ("lifestyle.weather", "a plain place name, once per place"),
    "api.open-meteo.com": ("lifestyle.weather", "coordinates rounded to ~11 km and trip dates"),
    "archive-api.open-meteo.com": ("lifestyle.weather", "coordinates rounded to ~11 km and last year's dates"),
    "hc-ping.com": ("ops.heartbeat", "a content-free ping: your ping key and a fixed check name, plus an exit code"),
    "ntfy.sh": ("notify", "fixed notification wording plus a count, if you choose the public ntfy server"),
    "api.anthropic.com": ("gateway.cloud", "an approved, redacted prompt you saw first on the approvals page"),
    "beta-bridge.simplefin.org": ("finance.simplefin", "GET transactions with your SimpleFIN access URL"),
    "bridge.simplefin.org": ("finance.simplefin", "GET transactions with your SimpleFIN access URL"),
    "readwise.io": ("notes.readwise", "GET only, with your Readwise token and the time of the last sync"),
    "imap.gmail.com": ("mail.imap", "login, then read-only reads of the folders you chose (no flags changed)"),
    "calendar.google.com": ("cal.google", "GET your calendar's private .ics address; nothing about you is sent"),
    "imap.mail.me.com": ("mail.imap", "login, then read-only reads of the one folder you chose (no flags changed)"),
    "imap.fastmail.com": ("mail.imap", "login, then read-only reads of the one folder you chose (no flags changed)"),
    "outlook.office365.com": ("mail.imap", "login, then read-only reads of the one folder you chose (no flags changed)"),
    "api.standardnotes.com": ("standardnotes.client", "journal-only account login and end-to-end encrypted journal notes"),
    "accounts.spotify.com": ("music.spotify", "your Spotify sign-in (PKCE, no secret) and token refresh; nothing else"),
    "api.spotify.com": ("music.spotify", "what's playing now, and play/pause/skip when you press them; nothing stored"),
}

# Names that appear in code but are never contacted: identifiers inside data formats and examples.
NOT_CONTACTED = {
    "loinc.org", "unitsofmeasure.org", "terminology.hl7.org",  # FHIR coding-system identifiers
    "node-a.your-tailnet.ts.net",  # documentation placeholder
    "open.spotify.com",  # an "Open in Spotify" link you can click; Lares code never requests it
}
