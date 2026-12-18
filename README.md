<p align="center">
  <img src="docs/assets/lares-hero.svg" width="100%" alt="Lares: a small household shrine with a flickering flame, surrounded by your ledger, health, vault, journal and memory, inside a boundary marked 'your Mac'. A request heading for a cloud model is stopped at the boundary.">
</p>

<p align="center">
  <b>Your life's records, guarded by an AI that never leaves the house.</b><br>
  Money, health, documents, mail, journal and memory, worked out by tested code on your own Mac<br>
  and explained by a local LLM. Anything that leaves needs your one-time code.
</p>

<p align="center">
  <a href="../../actions/workflows/ci.yml"><img alt="CI" src="../../actions/workflows/ci.yml/badge.svg"></a>
  <img alt="Python 3.12+" src="https://img.shields.io/badge/python-3.12%2B-e9c48f?style=flat-square&labelColor=1a130d">
  <img alt="Runs on your Mac" src="https://img.shields.io/badge/runs-on%20your%20Mac-e9c48f?style=flat-square&labelColor=1a130d">
  <img alt="Cloud LLMs off by default" src="https://img.shields.io/badge/cloud%20LLMs-off%20by%20default-e9c48f?style=flat-square&labelColor=1a130d">
  <img alt="800+ tests" src="https://img.shields.io/badge/tests-800%2B-e9c48f?style=flat-square&labelColor=1a130d">
</p>

<p align="center">
  <a href="#what-it-looks-after">What it does</a> ·
  <a href="#the-house-rules">House rules</a> ·
  <a href="#try-it-in-five-minutes">Try it</a> ·
  <a href="docs/ARCHITECTURE.md">Architecture</a> ·
  <a href="docs/SETUP.md">Setup</a>
</p>

---

Every Roman home kept a small shrine, the *lararium*, for its **Lares**: the household spirits who
watched over one family, knew its business, and never left the house.

Lares is that idea for the age of language models. It knows your bank balance, your blood work,
your passport's expiry date and what you wrote in your journal last Tuesday, and it can talk about
all of it. But it lives on your Mac, it answers to you alone, and it cannot send anything anywhere
on its own.

> **Not "private mode". Private by construction.** The model can read and explain. It cannot
> approve, send, delete or publish. Those tools don't exist, and a test fails the build if anyone
> adds one.

## What it looks after

| | Area | What Lares does |
|---|---|---|
| 💰 | **Money** | A [Beancount](https://github.com/beancount/beancount) ledger it keeps for you. It reads statements, sorts them into categories, learns from your corrections, and shows budgets, goals, net worth, cash flow, investments and forecasts. Splitwise splits go out only after you approve the exact amount. |
| 🗄️ | **Vault** | Drop in any document and it's filed (passport, insurance, transcripts) into your folder or a family member's. Everything is encrypted with [age](https://age-encryption.org). Reminders come 12, 9 and 6 months before anything expires. Ask "where's mum's passport?" in chat. |
| 🩺 | **Health** | Yearly lab reports with trends and reference ranges, medicines, Apple Health and workouts, plus a weekly skin and hair check-in. Your photos never leave the Mac. It describes your data and suggests a clinician, and never diagnoses. |
| 📬 | **Mail and calendar** | Reads Gmail and Google Calendar and sorts out what needs a reply, what you're waiting on, and invites. Read-only: it never sends, moves or deletes. |
| 📓 | **Journal** | Mood, check-ins and weekly reviews. Journal text only ever meets the local model, enforced by code, not by policy. |
| 🧠 | **Second brain** | An Obsidian vault plus Readwise highlights, compiled by the local model into a wiki whose citations are checked against the source. |
| ☀️ | **Today** | One page for what needs you now, this week, and later: a morning brief, an inbox, upcoming events with prep notes, patterns across areas. Bright by day, calm in the evening. |
| 📱 | **iPhone** | Add it to your Home Screen, log things by voice through Shortcuts, approve with Face ID. Reached only over your own private [Tailscale](https://tailscale.com) network. |

## The house rules

These are enforced by code and tests, not by good intentions. The full list lives in
[`CLAUDE.md`](CLAUDE.md), and every design choice in [the architecture doc](docs/ARCHITECTURE.md)
traces back to one of them.

1. **Code computes, the model narrates.** Balances, flags and trends come from tested code. A
   number check catches figures the model made up and makes it try again.
2. **The model can't act alone.** Tools are read-only or *propose*-only. Anything leaving the Mac
   becomes a proposal you approve on a separate page with a one-time code or a passkey.
3. **Least information out.** Every outside host is on one allowlist
   ([`egress.py`](src/lares/egress.py)), each goes through one narrow, audited client, and a test
   fails if code names a host that isn't listed.
4. **Untrusted text stays data.** Bank descriptions, emails and documents can contain
   instructions. They're cleaned and labelled untrusted, and a red-team test suite tries to
   hijack the model through every text source.
5. **The audit log records metadata, not content.** Tool names, sizes and outcomes go in a
   hash-chained log. Your journal and lab values never do.
6. **No default data folder, no secrets in files.** Secrets live in the macOS Keychain. The guard
   in [`scripts/guard_sensitive.py`](scripts/guard_sensitive.py) blocks commits with keys, card
   numbers or personal data.

```mermaid
flowchart LR
    you(["You<br/>Mac or iPhone"]) -- "Tailscale only" --> pages["Lares pages<br/>Today · Money · Vault · Health · Ask"]
    pages --> model["Local LLM<br/>(Ollama)"]
    model -- "read-only tools" --> mcp["MCP servers"]
    mcp --> data[("Your data<br/>ledger · vault · notes<br/>encrypted at rest")]
    model -. "proposes" .-> broker["Approval broker"]
    you -- "one-time code / passkey" --> broker
    broker -- "only the approved payload" --> out["Allowlisted service<br/>e.g. Splitwise"]
```

## What leaves the house

Almost nothing, and only on terms you can read in one table:

| Direction | Examples | What's sent |
|---|---|---|
| **Pull** (read-only) | bank sync (SimpleFIN), Gmail over IMAP, a calendar's private address, Readwise, Hevy, weather | your credentials and the minimum query. Nothing is written back. |
| **Push, after your approval** | a Splitwise expense, a document you chose to release | the exact payload you approved, once |
| **Push, content-free** | phone notifications, a health-check ping | fixed wording and a count |
| **Cloud LLM** (off by default) | asking a frontier model for help | one redacted prompt you read and approved. Journal text and photos are never eligible. |

## Try it in five minutes

Everything runs on synthetic data first, so you can poke at it before it ever sees yours.

```bash
git clone https://github.com/ayushjainid/lares && cd lares
uv sync                                   # Python 3.12+, managed by uv
uv run pytest -q                          # 800+ tests, all on fake data, network blocked
```

To see the pages with a real local model answering:

```bash
brew install ollama && brew services start ollama
ollama pull qwen3.5:9b
ollama create lares-qwen -f deploy/ollama/Modelfile
scripts/demo-up.sh                        # fake household in ~/lares-demo, all pages on 127.0.0.1
```

When you're ready for real data, [`docs/SETUP.md`](docs/SETUP.md) walks through it step by step:
FileVault, a separate macOS user, Tailscale, Keychain secrets, backups and the iPhone.

## Under the hood

- **Python 3.12** with Starlette pages: no JavaScript framework, no build step, strict CSP.
- **Ollama** for local models. A 9B Qwen runs comfortably on a 16 GB MacBook Air, with a smaller
  model for quick tasks.
- **MCP servers** (finance, documents, health, lifestyle, memory) that any MCP client can use.
- **Beancount + Fava** for money, **SQLCipher** and **age** for data at rest, **restic** for backups.
- **Golden and red-team evals** measure each model change before it ships.

The [architecture doc](docs/ARCHITECTURE.md) goes from the big picture down to each module: trust
boundaries, data at rest, every outside host, the model layer, threat model, and known limits.

## Status

A working personal system, built and used by one person on one Mac. It's opinionated: macOS,
Tailscale, Beancount and a single owner. Issues and ideas are welcome. If you build your own
household gods with it, I'd love to hear about it.

<sub>The name comes from the <i>Lares familiares</i>, the Roman spirits of the household. Each
family had its own, kept at a shrine by the hearth. They guarded the home and everything in it,
and they stayed put.</sub>
