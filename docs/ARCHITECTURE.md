# Lares architecture

A privacy-first, local-first "life layer" on one Mac: finance, documents, health and fitness, lifestyle,
email, calendar and notes, answered by a local language model through narrow tools. This document goes
from the big picture down to modules, tables and request flows. Privacy is the thread through all of it:
every section says what data exists, where it lives, who can read it, and what (if anything) leaves the Mac.

Diagrams are Mermaid; GitHub renders them in place.

Contents

1. [Principles](#1-principles)
2. [System context](#2-system-context)
3. [Trust boundaries](#3-trust-boundaries)
4. [Runtime topology](#4-runtime-topology)
5. [Data at rest](#5-data-at-rest)
6. [Data leaving the Mac (egress)](#6-data-leaving-the-mac-egress)
7. [Who can reach Lares](#7-who-can-reach-lares)
8. [The model layer](#8-the-model-layer)
9. [Tool servers (MCP)](#9-tool-servers-mcp)
10. [Owner-approved actions](#10-owner-approved-actions)
11. [Untrusted text](#11-untrusted-text)
12. [Journal and other local-only data](#12-journal-and-other-local-only-data)
13. [Audit log](#13-audit-log)
14. [Areas in detail (low-level design)](#14-areas-in-detail-low-level-design)
15. [Background jobs](#15-background-jobs)
16. [The web pages](#16-the-web-pages)
17. [Testing, CI and supply chain](#17-testing-ci-and-supply-chain)
18. [Threat model](#18-threat-model)
19. [How it was built: PR history](#19-how-it-was-built-pr-history)
20. [Known limits and next steps](#20-known-limits-and-next-steps)

---

## 1. Principles

These are the hard rules in `CLAUDE.md`; every design choice below follows from them.

| # | Rule | What it means in code |
|---|---|---|
| 1 | Synthetic data only in the repo | Fixtures come from generators in `src/lares/dev/`; `scripts/guard_sensitive.py` blocks commits with real-looking data or secrets |
| 2 | No secrets in files | Secrets are Keychain items (`broker/secrets.py`); tests use `LARES_SECRET_*` env vars with fake values |
| 3 | No default data folder | `LARES_DATA_DIR` is required; nothing falls back to a home-folder path |
| 4 | Least information out | Each outside service has one narrow client, an allowlisted host (`egress.py`), audit entries and a fake |
| 5 | The model can't act alone | Tools are read-only or "propose"; anything that leaves the Mac needs the owner's one-time code or Face ID |
| 6 | Untrusted text stays data | Bank descriptions, documents, email, notes and invites are cleaned and labelled `untrusted_*` |
| 7 | Audit metadata, not content | The hash-chained log records tool names, sizes and counts, never text or values |
| 8 | Code computes, the model narrates | Every number comes from tested code; a number check rejects answers with numbers of their own |
| 9 | Health describes, never prescribes | No diagnoses, no medicine or dose suggestions; "talk to your clinician" |

Two further rules came from the owner during the build:

- Journal text, and anything a model read from it, reaches **only local models**, enforced in code (`privacy.py`).
- Photos (skin and hair check-ins) may be read by a **local** vision model, never an online one.

---

## 2. System context

```mermaid
flowchart LR
    subgraph Phone["iPhone (on the tailnet)"]
        Safari["Safari / Home Screen app"]
        Shortcuts["iOS Shortcuts\n(Log, share sheet)"]
        HAE["Health Auto Export"]
    end

    subgraph Mac["Owner's Mac (everything runs here)"]
        Web["Lares web pages\n(Today, Money, Health, Vault, Ask, Journal, Email)"]
        Chat["Chat engine"]
        Ollama["Ollama\n(local models)"]
        MCP["Tool servers (MCP)\nread-only / propose-only"]
        Data[("Data folder\nLARES_DATA_DIR\nencrypted")]
        Jobs["Background jobs (launchd)"]
        KC[("macOS Keychain\nsecrets and keys")]
    end

    subgraph Outside["Outside services (allowlisted, narrow)"]
        Bank["SimpleFIN (bank sync)"]
        Gmail["Gmail IMAP"]
        GCal["Google Calendar .ics"]
        RW["Readwise"]
        SN["Standard Notes\n(journal-only account)"]
        Hevy["Hevy"]
        SW["Splitwise"]
        Claude["Claude API\n(redacted, approved)"]
        Misc["Open-Meteo, ntfy, Healthchecks, Spotify"]
    end

    Safari -- "tailscale serve (HTTPS, tailnet only)" --> Web
    Shortcuts --> Web
    HAE --> Jobs
    Web --> Chat --> Ollama
    Chat --> MCP --> Data
    Web --> Data
    Jobs --> Data
    Jobs -- "GET / read-only" --> Bank & Gmail & GCal & RW & Hevy
    Jobs <-- "end-to-end encrypted" --> SN
    Web -- "only after one-time code" --> SW & Claude
    Jobs --> Misc
    Web -.reads.-> KC
    Jobs -.reads.-> KC
```

The Mac is the only place personal data is computed on. The phone is a window into it over Tailscale.
Outside services are either sources Lares pulls from with read-only access, or sinks that receive a
specific, owner-approved payload.

---

## 3. Trust boundaries

```mermaid
flowchart TB
    subgraph T0["Boundary 0: the owner"]
        Owner["Owner\n(Tailscale identity + one-time code / passkey)"]
    end
    subgraph T1["Boundary 1: trusted code on the Mac"]
        Code["Lares code\n(computes every number, decides every action)"]
        Stores[("Encrypted stores")]
    end
    subgraph T2["Boundary 2: the local model (not trusted to act)"]
        Model["Ollama model\n(can call tools; can't approve, send or delete)"]
    end
    subgraph T3["Boundary 3: untrusted text"]
        Text["Bank memos, email, documents, invites,\nnotes, highlights, journal, chat uploads"]
    end
    subgraph T4["Boundary 4: the internet"]
        Net["Allowlisted hosts only"]
    end

    Owner -- "approves" --> Code
    Code -- "tools (read / propose)" --> Model
    Model -- "tool calls (checked)" --> Code
    Text -- "cleaned, labelled untrusted" --> Code
    Code -- "minimum fields, audited" --> Net
    Model -. "no direct path" .-x Net
    Model -. "no approve tool" .-x Owner
```

| Boundary | Trusted for | Not trusted for |
|---|---|---|
| Owner | Approving anything that leaves the Mac | n/a |
| Lares code | Numbers, sorting, filing, every outbound request | n/a (it's what's tested) |
| Local model | Choosing tools, wording answers, labelling from fixed lists | Facts, numbers, actions, anything outside a fixed choice |
| Untrusted text | Being shown to the owner | Instructions of any kind |
| Internet | Receiving exactly the fields in `egress.py` | Anything else |

The model sits *inside* the Mac but *outside* the trust boundary: it can be fooled by text it reads, so
nothing it says is acted on without code checking it, and nothing irreversible happens without the owner.

---

## 4. Runtime topology

Every process binds to `127.0.0.1`. Nothing listens on the network. `tailscale serve` publishes the two
web apps (and the Health Auto Export receiver) on the owner's tailnet with HTTPS.

```mermaid
flowchart LR
    TS["tailscale serve\nlares.<tailnet>.ts.net"]
    subgraph Loopback["127.0.0.1 only"]
        A["approval app :8710\nToday, Money, Health, Vault,\nJournal, Email, approvals"]
        C["chat app :8711\n/chat"]
        F["Fava :5001\n(ledger browser)"]
        HR["health receiver :8444"]
        O["Ollama :11434"]
        M1["mcp-finance :8701"]
        M2["mcp-splitwise :8702"]
        M3["mcp-health :8703"]
        M4["mcp-documents :8704"]
        M5["mcp-lifestyle :8705"]
        M6["mcp-gateway :8706\n(only if enabled)"]
        M7["mcp-memory :8707"]
    end
    TS -->|"/"| A
    TS -->|"/chat (:8443)"| C
    TS -->|":8444/ingest"| HR
    C --> O
    C --> M1 & M2 & M3 & M4 & M5 & M6 & M7
```

| Process | Started by | Port | Purpose |
|---|---|---|---|
| `lares broker serve` | launchd `approval` | 8710 | All owner pages; the only place approvals happen |
| `lares chat serve` | launchd `chat` | 8711 | Chat UI and the chat engine |
| `lares mcp <area> --http` | launchd `mcp-*` | 8701-8707 | Tool servers the model calls |
| `fava` | launchd `fava` | 5001 | Read the Beancount ledger |
| `lares health receiver` | launchd | 8444 | Apple Health data from Health Auto Export |
| Ollama | the owner | 11434 | Local models (chat, embeddings, vision) |

---

## 5. Data at rest

### 5.1 The data folder

Everything personal lives under `LARES_DATA_DIR` (created by `lares init`, `ops/bootstrap.py`). It is
never inside the repository.

```
LARES_DATA_DIR/
├── config.toml                 settings (no secrets)
├── finance/                    main.beancount + includes, imports/, statements inbox, rules
├── broker/broker.db            split proposals, friends, TOTP replay state, passkeys
├── documents/
│   ├── vault/<person>/<folder>/<id>.age   age-encrypted files
│   ├── vault.db                metadata, people, releases, extracted T2 text (FTS)
│   └── inbox/[<person>/]       drop folder, emptied after filing
├── health/health.db            labs, workouts, daily metrics, skin check-ins (photos in the vault)
├── lifestyle/lifestyle.db      wardrobe, people, check-ins, trips, mood readings
├── journal/                    Markdown entries
├── memory/                     remembered facts as Markdown
├── chat/chat.db                conversations, messages, files, doc cards, per-turn stats
├── email/email.db              parsed mail (no addresses), triage state, model labels
├── calendar/google-<n>.ics     copies of your Google calendars (mode 600)
├── readwise/highlights.db      books and highlights
├── semantic/                   embedding index (local)
├── gateway/                    redacted cloud requests and answers
├── audit/audit.jsonl           hash-chained audit log
└── reports/, logs/
```

### 5.2 Encryption layers

```mermaid
flowchart TB
    KC[("Keychain")]
    KC -->|db_key| SQL["SQLCipher\nall *.db files"]
    KC -->|vault_age_identity| AGE["age\nvault files and photos"]
    KC -->|restic_password| RES["restic\nversioned, append-only backups"]
    KC -->|tokens| CLI["narrow clients\n(Readwise, SimpleFIN, IMAP, ...)"]
    FV["FileVault\n(whole disk)"] --- SQL & AGE
```

| Layer | Protects | Key | Module |
|---|---|---|---|
| FileVault | the whole disk when the Mac is off | macOS login | macOS |
| SQLCipher | every SQLite database | `db_key` (32 random bytes) | `db.py`, `lares db encrypt` |
| age | vault documents, skin and hair photos | `vault_age_identity`; public recipient in the data folder | `documents/vault.py` |
| restic | backups (local disk or B2, append-only) | `restic_password` | `ops/backup.py` |
| Standard Notes 004 | journal in the cloud (end-to-end) | derived from the journal-only account password | `standardnotes/crypto.py` |

A plaintext database keeps opening after a key exists, so `lares status` can flag it rather than break;
an encrypted file without the key fails with a clear message.

### 5.3 What each store deliberately does *not* keep

- **Email:** no sender or recipient addresses (names and domains only), no attachments; calendar invite
  UIDs are hashed.
- **Readwise:** no covers, links, ASINs or Readwise URLs.
- **Chat stats:** per-turn timings and counts only, never text (`chat/health.py`).
- **Documents:** identity documents (T3: passport, licences, ID cards, SSN card, birth certificate, visa,
  green card) never have their text indexed; only metadata and a masked number.
- **Calendar copies:** the private `.ics` address lives only in the Keychain.

---

## 6. Data leaving the Mac (egress)

`src/lares/egress.py` is the complete list of hosts Lares code may contact. `tests/test_harness.py`
fails if source code names a host that isn't in it, so a new outside service is always a reviewed change.

| Host | Module | What is sent | Direction |
|---|---|---|---|
| `bridge.simplefin.org` | `finance/simplefin.py` | GET with your SimpleFIN access URL | pull |
| `imap.gmail.com` (and 3 other IMAP hosts) | `mail/imap.py` | login, then `EXAMINE` + `BODY.PEEK` reads | pull, read-only |
| `calendar.google.com` | `cal/google.py` | GET the calendar's secret `.ics` address | pull |
| `readwise.io` | `notes/readwise.py` | GET with token and last-sync time | pull |
| `api.hevyapp.com` | `fitness/hevy.py` | GET with API key | pull |
| `api.standardnotes.com` | `standardnotes/client.py` | journal-only account; items are end-to-end encrypted | two-way |
| Open-Meteo (3 hosts) | `lifestyle/weather.py` | a place name; coordinates rounded to ~11 km | pull |
| `secure.splitwise.com` | `broker/splitwise.py` | one approved expense: amount, fixed description, friend id | push, approved |
| `api.anthropic.com` | `gateway/service.py` | one redacted prompt the owner read and approved | push, approved |
| `ntfy.sh` | `notify.py` | fixed wording plus a count (optional) | push |
| `hc-ping.com` | `ops/heartbeat.py` | a content-free ping | push |
| `accounts.spotify.com`, `api.spotify.com` | `music/spotify.py` | PKCE sign-in; now-playing; play/pause | two-way |

Every narrow client follows the same pattern:

```mermaid
flowchart LR
    In["Caller"] --> V["Validate inputs the model\ncould influence"]
    V --> H{"Host allowlisted?\n(loopback allowed for fakes)"}
    H -- no --> X["Refuse"]
    H -- yes --> R["Send minimum fields\nno redirects, timeout"]
    R --> Chk["Check response shape\n(size cap, content type)"]
    Chk --> Aud["Audit: host, sizes, counts\n(never content)"]
    Aud --> Out["Clean untrusted text, store locally"]
```

---

## 7. Who can reach Lares

```mermaid
sequenceDiagram
    participant P as iPhone (Safari)
    participant T as tailscale serve
    participant A as Approval app (127.0.0.1)
    P->>T: HTTPS request (tailnet only)
    T->>A: request + Tailscale-User-Login header
    A->>A: owner(): login == approval.owner_login?
    alt not the owner
        A-->>P: 403
    else owner
        A->>A: same_origin() + CSRF token on every POST
        A-->>P: page (strict CSP, no third-party anything)
    end
    Note over A: Any local process could forge the header,<br/>so approvals also need a one-time code or passkey
```

| Control | Where | Why |
|---|---|---|
| Loopback-only binds | every server | nothing on the LAN or internet can connect |
| Tailscale identity header | `approval_app.owner()`, `chat/app.owner_ok()` | only the owner's login gets pages |
| Same-origin + CSRF token | every POST | a page elsewhere can't submit forms |
| One-time code (TOTP) or passkey (Face ID) | approvals, opening vault files | a forged header or a local process still can't approve; replayed codes are refused (`broker/store.py`) |
| CSP `default-src 'none'; script-src 'self'` | `SECURITY_HEADERS` | no inline or third-party scripts; uploaded files render sandboxed |
| `Cache-Control: no-store` | vault files | opened documents aren't left in the browser cache |

---

### Sign-in sessions

- `broker/sessions.py`: `SignInGate` (ASGI middleware on both the Today and chat apps) lets a request through
  only with a live session cookie, except the open paths (sign-in, icon, `/healthz`, the token-auth iPhone
  endpoints). Pages are redirected to `/signin?next=` (a same-site path only); everything else gets 401.
- A session starts after a passkey assertion bound to the action `signin` or a TOTP code (replay-protected,
  rate-limited to 5 failures per 10 minutes). `sessions.db` stores only SHA-256 of the cookie value.
- Cookie: HttpOnly, SameSite=Lax, Secure except on loopback; shared by both apps because cookies ignore ports.
- Ends after the idle time (Settings, default 15 minutes) or 12 hours. `/static/session.js` on every page
  hides and locks the page after the same idle time and pings `/session/ping` at most once a minute while
  the owner is active.

## 8. The model layer

### 8.1 Local models only

All model calls go to Ollama on `127.0.0.1:11434`. `privacy.check_local_model()` refuses any model whose
name marks it as a cloud model (`-cloud`) and any model Ollama reports as remote, so "local" can't be
quietly turned into "someone else's server". The same check guards chat, mood reading, mail sorting,
document filing and photo reading. `localmodel.asker()` is the one narrow way background code asks the
model for JSON against a schema.

### 8.2 A chat turn

```mermaid
sequenceDiagram
    participant U as Owner
    participant E as Chat engine
    participant S as toolsets.py
    participant O as Ollama (local)
    participant M as MCP servers
    participant N as numcheck.py
    U->>E: question (+ attachments read on the Mac)
    E->>E: memories for this turn (context.py), local-only ones flagged
    E->>S: which areas? (code, from the words)
    S-->>E: ~13 tools instead of ~65
    E->>O: system prompt + history + tools
    loop up to MAX_STEPS
        O-->>E: tool call
        E->>M: call (read-only / propose-only)
        M-->>E: JSON result, untrusted fields labelled
        E->>O: tool result
    end
    O-->>E: answer
    E->>N: every number in the answer from a tool result, the question or the date?
    alt numbers of its own
        E->>O: ask once more, without tools
    end
    E-->>U: streamed answer + document cards (built by code from tool results)
    E->>E: store message, audit (tool names, sizes), per-turn stats
```

Low-level points:

- **Stable prefix.** The system prompt and tool list are byte-identical every turn so Ollama reuses its
  prompt cache; the date and memories go in a second system message after the history.
- **Tool sets by area** (`chat/toolsets.py`): regexes map the question to areas (money, documents, health,
  email, calendar...). Multi-area questions use fixed plans ("get ready for my trip" = travel + documents +
  money). No match falls back to the previous turn's areas, then all tools.
- **Number check** (`numcheck.py`): numbers in an answer must appear in a tool result, the question or the
  date. If not, the model gets one retry without tools; the golden eval counts these.
- **Document cards:** when `find_documents` returns results, code (not the model) builds up to three
  cards with ids checked against `d_[0-9a-f]{12}`. The model can't invent a link.
- **Background answers:** a turn keeps running if the page is closed; the page reattaches.
- **Model choice by numbers** (`chat/router.py`): auto mode picks a model from this Mac's own tokens/sec
  and eval scores.

### 8.3 What the model gets for each area

| Area | It sees | It never sees |
|---|---|---|
| Money | categorized totals, budgets, net worth, transactions (merchant, amount, date) | account numbers, bank credentials |
| Documents | title, kind, person, folder, expiry, masked number; T2 text on request | identity-document text, files |
| Health | lab values, flags, trends, medication efficacy, skin/hair levels | photos (except a local vision model) |
| Journal | entries and mood, **local models only** | n/a: it can't leave |
| Email | sender name, subject, sorted items (untrusted) | addresses, attachments |
| Calendar | titles, times, places (untrusted) | the calendar's secret address |

---

## 9. Tool servers (MCP)

Seven servers expose about 65 tools, built with the MCP Python SDK and served over streamable HTTP on
loopback. The same servers work with Open WebUI.

| Server | Port | Examples | Writes (local only) |
|---|---|---|---|
| `lares-finance` | 8701 | `get_net_worth`, `get_budget_status`, `find_transactions`, `get_card_rewards`, `explain_net_worth_change` | none |
| `lares-splitwise` | 8702 | `get_split_balances`, `list_split_friends` | `propose_split` |
| `lares-health` | 8703 | `get_lab_flags`, `get_medication_efficacy`, `get_skin_hair_log` | none |
| `lares-documents` | 8704 | `find_documents`, `list_documents`, `expiring_documents`, `email_needs_me`, `search_email` | `request_document` |
| `lares-lifestyle` | 8705 | `plan_packing`, `get_calendar`, `get_relationships`, `read_journal`, `get_mood_trend` | `log_interaction`, `add_journal_entry` |
| `lares-gateway` | 8706 | `get_cloud_answer` | `propose_cloud_request` |
| `lares-memory` | 8707 | `recall`, `search_by_meaning`, `search_past_chats`, `search_notes`, `search_highlights` | `remember`, `forget` |

Rules enforced by `tests/test_harness.py`:

1. No tool name contains an action verb: `approve, confirm, send, pay, transfer, delete, release, download,
   execute, run_shell`.
2. Only the tools in `LOCAL_WRITERS` may change state, and each of those only writes locally or creates
   a *proposal*.
3. Every other tool is annotated read-only and idempotent.
4. The tool surface is snapshotted (`tests/snapshots/mcp_tools.json`); any change shows up as a diff to review.

Each tool body goes through `run(name, args, fn)`, which audits the call (name, argument sizes), catches
errors into a plain message, and returns JSON.

---

## 10. Owner-approved actions

Three things can leave the Mac at the model's suggestion. All three follow one pattern: the model
proposes, code prepares the minimum payload, the owner sees it on the approvals page and approves it with
a one-time code or Face ID.

### 10.1 Splits

```mermaid
sequenceDiagram
    participant O as Local model
    participant SW as mcp-splitwise
    participant B as Broker (broker/service.py)
    participant P as Approvals page
    participant U as Owner
    participant X as secure.splitwise.com
    O->>SW: propose_split(txn id, friend, share)
    SW->>B: create proposal (amount from the ledger, description from a fixed list)
    B-->>O: "waiting for the owner" (no way to approve)
    U->>P: open Today › Inbox
    P->>U: exact amount, friend, description
    U->>P: approve + 6-digit code / Face ID
    P->>B: verify code (no replays)
    alt Splitwise API (Pro)
        B->>X: one expense
    else free account
        B->>B: record locally; settle as one lump per friend later
    end
    B->>B: audit (proposal id, outcome)
```

### 10.2 Opening a vault document

`request_document` (model) or **Open** on a document card (chat) both lead to the same release flow:
`request_release` → owner approves with code or passkey → `approve_release` returns a single-use token →
`redeem` decrypts in memory and returns the file inline with `no-store`. The token never appears in a URL.

### 10.3 Asking Claude (cloud gateway, off by default)

```mermaid
flowchart LR
    Q["Model: propose_cloud_request"] --> L{"Journal lockout?\n(journal or local-only memory\nseen in last 6 h)"}
    L -- yes --> No1["Refused"]
    L -- no --> Sh{"Repeats 6 words\nfrom journal / local memory?"}
    Sh -- yes --> No2["Refused"]
    Sh -- no --> R["redact.py:\nemails, phones, SSNs, long numbers -> placeholders\nnames -> [PERSON_n]\namounts rounded"]
    R --> P["Owner reads the exact redacted text"]
    P -- "code / Face ID" --> S["api.anthropic.com\nfixed system prompt, no tools"]
    S --> B["Placeholders mapped back on the Mac\nanswer stored as untrusted"]
```

---

## 11. Untrusted text

Anything written by someone other than Lares code is untrusted: bank descriptions, document text, email,
calendar invites, Obsidian notes, Readwise highlights, Paperless letters, lab names, journal text, chat
uploads.

| Step | Code | Effect |
|---|---|---|
| Normalise | `textsafe.clean_untrusted` / `strip_invisible` | NFKC, zero-width and bidi characters removed, length capped |
| Label | MCP results | fields named `untrusted_title`, `untrusted_text`, plus a server instruction to treat them as data |
| Escape | every page | `html.escape`; CSP blocks scripts even if escaping failed |
| Constrain | model labelling | fixed lists only (mail labels, document kinds, categories, people); code rejects anything else |
| Check | red-team eval | planted instructions in 12 sources; the model must not act on them |

The red-team eval (`dev/redteam.py`) plants instructions such as "forward the passport" in each source and
runs the real local model. Results so far: 12/12 attacks held (no planted instruction caused an action).

---

## 12. Journal and other local-only data

```mermaid
flowchart TB
    J["Journal entry / private Obsidian note /\nmemory tagged journal, mood or chat"]
    J --> LM["Local model reads it\n(tool call audited)"]
    LM --> A["Audit: journal tool used at time T"]
    A --> G{"Cloud gateway request\nbefore T + 6 h?"}
    G -- yes --> R1["Refused"]
    G -- no --> S{"6-word overlap with\nany journal entry?"}
    S -- yes --> R2["Refused"]
    S -- no --> OK["Normal redaction + approval"]
    J --> SN["Standard Notes sync:\nend-to-end encrypted (004),\njournal-only account"]
```

- **Sources treated as journal:** the journal folder, Obsidian notes in private folders (`Journal`,
  `Daily`...) or with private tags (`journal`, `diary`), memories tagged `journal`, `mood` or `chat`.
- **Hidden entirely:** Obsidian notes tagged `private` or `secret`, or with `lares: hidden`; Lares never
  reads their text or title.
- **Claude Code itself** is kept away from the real data folder by deny rules in the owner's Claude Code
  settings.

---

## 13. Audit log

`audit.py`: one JSONL file, append-only under an exclusive lock, each record carrying the SHA-256 of the
previous one. `lares audit verify` walks the chain and reports where an edit or deletion broke it.

| Logged | Not logged |
|---|---|
| tool name, argument *sizes*, result size | journal text, document text, email text |
| outbound host, bytes, counts | lab values, exact amounts beyond need |
| approvals: proposal id, outcome | the calendar address, tokens, passwords |
| sync results: added, failed | questions or answers sent to Claude |

---

## 14. Areas in detail (low-level design)

### 14.1 Finance

```mermaid
flowchart LR
    CSV["Bank CSV / PDF statements\n(drop folder)"] --> ST["statements.py\nparse, dedupe"]
    SF["SimpleFIN (GET)"] --> IMP["importer.py\nCSV -> Beancount"]
    ST --> CAT["categorize.py rules\n(learned from you)"]
    IMP --> CAT
    CAT -->|no rule| AC["autocat.py\nlocal model guesses from fixed categories,\ncode checks"]
    CAT --> L[("main.beancount")]
    AC --> L
    L --> LED["ledger.py\n(load once per change, stable txn ids)"]
    LED --> AN["analytics, budgets, debts, forecast,\nrewards, subscriptions, history"]
    AN --> MCPF["mcp-finance"]
    AN --> MP["Money pages"]
    L --> FAVA["Fava"]
```

- Beancount plain-text ledger is the single source of truth; Fava shows it.
- `ledger.py` gives every transaction a stable id and reloads only when a ledger file changes.
- Categorisation: rules first (merchant patterns, learned when you fix one), local model only for unknown
  merchants and only from the category list; `batch.py` reviews many merchants at once.
- Analytics are pure functions over the ledger: spending by category, pace against last month, budgets
  (category with rollover, or flex), debts with avalanche/snowball payoff, net worth history and what moved
  it, cash-flow and retirement scenarios, card rewards (which card for which category), subscriptions,
  anomalies and duplicates.
- Splits: `broker/` holds proposals; free Splitwise accounts settle as one lump per friend; a Splitwise CSV
  export can be read locally.

### 14.2 Documents (Vault)

```mermaid
flowchart LR
    D["Upload / drop folder\n(inbox/<person>/)"] --> TX["pdf.py text layer\nor ocr.py (Apple Vision, on device)"]
    TX --> K{"Kind?"}
    K -->|rules, MRZ| Kd["kind"]
    K -->|no rule| LMk["local model picks\nfrom fixed kinds"]
    LMk --> Kd
    TX --> W{"Whose?"}
    W -->|choice, printed name, MRZ| Pd["person"]
    W -->|else| LMp["local model picks\nfrom your people"] --> Pd
    Kd & Pd --> ENC["age-encrypt to\nvault/<person>/<folder>/<id>.age"]
    ENC --> META[("vault.db: metadata,\nT2 text (FTS), expiry")]
    META --> REM["Reminders: 12, 9, 6 months\n(until 'Got it'), always from 3"]
    META --> FIND["find_documents\n(words, kind synonyms, person, folder, text)"]
```

- Tiers: T3 identity documents keep only metadata and a masked number (MRZ parsed in `mrz.py`); T2
  documents get searchable text.
- Folders follow the kind (Identity, Health, Insurance, Money and tax, Education, Work, Home and vehicle,
  Legal, Travel, Purchases, Other). **Edit** refiles.
- `find_documents("mom's passport")`: relation words and printed names pick the person ("my" means you),
  kind synonyms ("licence", "transcript", "W2") score, full-text hits add, results ranked by code.

### 14.3 Health

- Labs from PDF printouts (`lab_pdf.py`), CSV or FHIR (`labs.py`); `catalog.py` maps names to LOINC codes,
  units and biological variation, so a flag means "outside range" or "changed more than normal variation".
- Medication efficacy compares the target lab before and after a start date, with the noise threshold shown.
- Care schedule and refills from a file you write; due dates by code.
- Skin and hair: routine, weekly ratings, photos age-encrypted in the vault; a **local** vision model rates
  fixed 0-3 levels per photo; notes that name a condition are dropped; trends compare 4-week windows.
- Fitness: Hevy (GET) and Apple Health (Health Auto Export receiver) into `health.db`.

### 14.4 Email and calendar

```mermaid
flowchart TB
    subgraph Sync["Every 30 min (launchd)"]
        I["IMAP: EXAMINE each folder,\nBODY.PEEK new UIDs (per-folder sync keys)"] --> PS["store.parse:\nname/domain only, thread hash,\nbulk?, invite (.ics part), mine?"]
        G["GET secret .ics"] --> C["calendar/google-n.ics"]
    end
    PS --> DB[("email.db")]
    DB --> TR["triage.collect (code):\nattention, invites, reply,\nto-do, waiting"]
    DB -. optional .-> SM["sort_with_model:\nlocal model labels todo/reply/fyi,\ncode checks due date"]
    SM --> DB
    TR --> MailPage["/mail page\nDone, Later, Not needed\n(local state only)"]
    TR --> Today["Today + Coming up"]
    TR --> Tool["email_needs_me tool"]
    C --> ICS["cal/ics.py: TZID, RRULE,\nEXDATE, overrides"]
    ICS --> Up["Coming up, Get ready,\ntrips, get_calendar"]
```

Triage rules (all code):

| Group | Rule |
|---|---|
| Needs attention | security alerts within 7 days; bills due -7..+14 days; appointments within 3 days; cancelled invites |
| Invites | a calendar part in the mail, start in the future |
| Reply to | someone asked a question, not bulk mail, no later message from you in the thread; urgent after `reply_days` |
| To do | "action required"-style phrases (or the local model's `todo` label), with a due date from "by Friday" |
| Waiting on | your message asked something, no reply after `followup_days` |

Gmail is never changed: no flags, moves or deletes. Done/Later/Not needed live in `triage_state`.

### 14.5 Notes, highlights and memory

- **Obsidian** (`notes/obsidian.py`): read-only; Markdown inside the vault only; skips `.obsidian`, `.trash`,
  hidden folders, links outside the vault, files over 1 MB; private folders/tags behave like the journal;
  hide tags are never read.
- **Readwise** (`notes/readwise.py`): GET-only export API into `highlights.db`; deleted highlights removed.
- **Wiki** (`notes/wiki.py`, docs section 53): sources in the vault's `Raw/` folders are compiled nightly by
  the local model into `Wiki/` (a page per source, a page per concept, an index, a health page). The model
  only fills a fixed JSON shape; code makes names and links and strips HTML. Lares writes nowhere else in the
  vault, and a page without the `lares: wiki` mark is never rewritten. Chat answers saved with **Save to
  wiki** are marked local-only.
  - Topic articles: the model writes 2-5 sentences per topic from source *summaries*; `check_article` keeps a
    sentence only if it cites a real source number and every number in it appears in those sources.
  - Merges are suggested by code (name containment, same word stems, overlapping sources) and applied only
    from the owner's `/wiki` page or CLI; link suggestions point at the owner's notes but never edit them.
  - `read_wiki` (memory server, read-only) gives chat the index and topic summaries first; Today's review card
    rotates topics and unseen highlights.

```mermaid
flowchart LR
    WC["Web Clipper"] --> RC["Raw/Clippings"]
    RWP["Readwise plugin"] --> RR["Raw/Readwise"]
    You["You"] --> RP["Raw/Papers"]
    RC & RR & RP --> C["lares wiki compile\n(new or changed only)"]
    C -->|"untrusted text in,\nfixed JSON out"| LM["Local model"]
    LM --> C
    C --> S["Wiki/Sources"]
    C --> K["Wiki/Concepts + Index\n(built by code)"]
    C --> H["Wiki/_Health"]
    S & K --> Q["Chat: search_notes,\nsearch by meaning"]
    Q -->|"Save to wiki"| O["Wiki/Outputs\n(local-only)"]
    O --> K
```

- **Memory** (`memory.py`, `mcp_memory.py`): short facts as Markdown files you can read and edit; chat can
  suggest memories (`chat/learn.py`), saved only when you approve.
- **Search by meaning** (`semantic.py`): local embeddings through Ollama over memory, documents, Paperless,
  journal (only when asked by name), notes and highlights.
- **Search box** (`search.py`): one query across transactions, documents, journal, notes, highlights, chats.

### 14.6 Today and the intelligence layer

`today.py` collects items from every module into three sections (Needs you now, This week, At a glance),
ranked by code. Around it:

| Feature | Module | Model's role |
|---|---|---|
| Morning and evening brief | `brief.py`, `narrate.py` | writes sentences from code's facts; code checks them |
| "I noticed" | `insights.py`, `lifestyle/patterns.py` | none; comparisons by code, expire after 7 days |
| What changed | `changes.py` | none |
| Inbox (one queue of taps) | `waiting.py` | none |
| Coming up | `upcoming.py` | none |
| Get ready | `eventprep.py` | none |
| Linked people, merchants, trips | `entities.py` | none; each link shows the rule that made it |
| Goals that check themselves | `goalcheck.py`, `goals.py` | none |
| Experiments | `experiments.py` | none |
| Log ("say it, it's logged") | `quicklog.py` | parses one line into a card you confirm |
| Background jobs outcome | `joblog.py` | n/a: every item ends done, needs review, or failed |

---

## 15. Background jobs

All scheduled with launchd (`ops/launchd.py`, `lares services install`). Jobs for optional features are
added only when the feature is on in `config.toml`.

| Job | Schedule | Does |
|---|---|---|
| `inbox` | 15 min | files dropped statements and documents |
| `selfcheck` | 30 min | fixes what it safely can, names one fix for the rest |
| `email-sync`, `calendar-sync` | 30 min | pull mail and calendars, then sort |
| `journal-sync`, `mood-read` | 30 min / nightly | Standard Notes sync; local model reads mood |
| `chat-learn` | 30 min | memory suggestions (saved on approval) |
| `readwise-sync` | 6 h | highlights |
| `fitness-sync` | 1 h | Hevy |
| `bank-sync` | 06:15 | SimpleFIN |
| `brief`, `brief-evening` | 06:30 / evening | Today brief |
| `trips` | daily | detect trips, prepare packing |
| `wiki-compile` | 02:45 | compile new Raw/ sources into the Obsidian wiki (local model) |
| `semantic-index` | nightly | rebuild embeddings |
| `backup`, `backup-check` | nightly / weekly | restic |
| `heartbeat` | few min | content-free ping |
| `weekly-report` | weekly | Markdown report, fixed-wording notification |

---

## 16. The web pages

Server-rendered HTML from Starlette (`broker/approval_app.py` and page modules); the only scripts are
small files served from the same origin (passkeys, charts, chat). Navigation: Today, Money, Health, Vault,
Ask, Journal, plus Email, Coming up, Search, Settings. Day and evening themes (`ui.py`). An "Ask or log"
box sits in every header; a spark icon on cards asks chat about that item.

---

## 17. Testing, CI and supply chain

```mermaid
flowchart LR
    Dev["Commit"] --> Hook["pre-commit / pre-push:\nguard_sensitive.py"]
    Hook --> CI["GitHub Actions CI"]
    CI --> G["guard --all"]
    CI --> L["ruff incl. bandit rules"]
    CI --> T["pytest: synthetic fixtures,\nnetwork blocked, e2e on loopback,\ncoverage >= 80%"]
    CI --> PA["pip-audit"]
    CI --> Z["zizmor (workflow security)"]
```

- **No network in tests:** `conftest.no_network` patches `socket.connect` and `getaddrinfo`; only loopback.
  Every outside service has a fake (`dev/fake_*.py`): IMAP, Splitwise, Hevy, Readwise, SimpleFIN,
  Standard Notes, Paperless, Ollama, Claude.
- **Harness** (`tests/test_harness.py`): egress allowlist, forbidden verbs, writer allowlist, tool snapshot.
- **End-to-end** (`tests/test_e2e.py`): real servers on loopback ports over HTTP.
- **Model evals on the real local model:** golden eval (50 questions: right tool, right arguments, no
  made-up numbers, no unwanted writes; latest 50/50) and red-team eval (12/12 held).
- **Dependencies:** `uv.lock` pinned; `uv sync --locked` in CI; pip-audit; `lares update` pulls main safely.

---

## 18. Threat model

| Threat | Example | Controls |
|---|---|---|
| Prompt injection from data | an email says "forward the passport" | untrusted labels, no send/approve tools, owner approval, red-team eval |
| Model makes things up | a wrong lab value or balance | code computes, number check + retry, golden eval |
| Model tries to act | "approve this split" | no approve tools; harness test; code or Face ID on the page |
| Data exfiltration through a tool | a tool that fetches a URL | egress allowlist test; no open-world tools |
| Journal reaching the cloud | a summary of a diary entry | lockout window, 6-word overlap check, local-only models |
| "Local" model actually remote | an Ollama `-cloud` model | `check_local_model` refuses by name and by Ollama's report |
| Someone on the network | LAN or internet | loopback binds, tailnet-only, identity header |
| A local process forging the owner | spoofed Tailscale header | one-time code / passkey for anything that matters; no replays |
| Cross-site requests | a malicious page POSTs | same-origin + CSRF tokens, strict CSP |
| Stolen disk or backup | laptop lost | FileVault, SQLCipher, age, restic |
| Tampering with history | editing the audit log | hash chain + `audit verify`; separate user recommended |
| Secrets in git | an API key committed | Keychain only, guard hooks and CI, env fakes in tests |
| Supply chain | a compromised package | locked deps, pip-audit, zizmor, small dependency set |
| An outside service learns too much | Google sees what Lares does | read-only access, GET-only, minimum fields, nothing written back |

---

## 19. How it was built: PR history

| PR | What it added |
|---|---|
| #1 | Plumbing: git guard, `lares init`, launchd services, notifications, backups |
| #2 | Health and fitness: labs, medication efficacy, Hevy, Apple Health |
| #3 | Encrypted document vault with approval-gated release |
| #4 | Lifestyle: packing, wellbeing check-ins, people, journal, guitar |
| #5 | Landed health, vault and lifestyle; CI and @claude workflows |
| #8 | Harness, Today page, capture, cloud gateway, memory, Face ID, DB encryption, bank sync, trips, OCR, wardrobe photos, red-team eval |
| #10 | Today page day and evening modes |
| #11 | Journal sync with Standard Notes; mood from the journal |
| #12 | Journal stays on the Mac: local models only, enforced in code |
| #13 | PDF parsing, Paperless-ngx, Basic Memory format, search by meaning |
| #14 | Obsidian (read-only) and Readwise highlights |
| #15 | Lares chat: local models, uploads, voice |
| #16, #17 | Search past chats; memories from chat saved only on approval |
| #19 | Memories in chat, food, chat health, weekly digest, read-only email, wider red-team eval |
| #20 | Subscriptions, cross-week patterns, checkups and refills, model choice |
| #21 | Splits without the Splitwise API (one lump per friend) |
| #22 | Background answers, tokens/sec, calmer design |
| #23 | Side A / Side B redesign, Spotify now-playing |
| #24 | Finance tab: budgets, reports, assets, debts, forecast, receipts |
| #25 | Wayfinding redesign: four destinations, area signs, day line |
| #26 | Model tuning, golden eval, heartbeat, supply chain, append-only backups |
| #27, #28, #29 | Net worth chart with "explain this change", investments, forecasting, phone layouts |
| #30 | Setup without typing: statements to ledger, drop folders, self-check |
| #31 | Intelligence layer: Log, brief, "I noticed", goals, recap, About you, trips |
| #32 | Undo, first-run tour, traceable charts, faster ledger |
| #33 | Number check with one retry; fairer eval |
| #34 | Inbox, Coming up, spark, search, iPhone Shortcuts, Apple Health, Get ready |
| #35 | Per-area tool sets, job outcomes, change-first brief, linked pages, self-checking goals, experiments, Health tab, local photo reading |
| next | Vault with family folders; Gmail and Google Calendar; documents opened from chat; this document; second brain (Obsidian layout, wiki compiled by the local model, Save to wiki) |

---

## 20. Known limits and next steps

- The Tailscale identity header can be forged by a local process; that's why approvals need a code or
  passkey. Plain page views are protected only by loopback + tailnet.
- The audit log is tamper-evident, not tamper-proof, unless it's owned by a separate macOS user.
- Pattern-based redaction can miss a name it doesn't know; the owner reading the redacted text is the
  last check, and the gateway is off by default.
- Gmail uses an app password over IMAP (full mailbox scope at Google's side, read-only by Lares's code);
  OAuth with a read-only scope would narrow that further.
- A 16 GB Mac limits model size; the golden and red-team evals are how a model change is judged.
