# Lares UX brief (redesign, December 2026)

Method: Intent (`/intent-strategize`, `/intent-organize`, `/intent-journey`, `/intent-evaluate`). Evidence is
the owner's own answers (2026-12-15) and an evaluation of the pages as built; there is one user, so
there is no wider research to cite.

## Context
Lares is one person's private life layer on a Mac: money, documents, health, people, journal. Code
works out every number and flag; a local model explains them. The owner opens it on an iPhone between
things in the morning, on the couch in the evening, and sometimes at the Mac. Visits are short.

The owner uses it for four jobs, equally often:
1. **See what needs me**: approvals, bills due, flags; act and leave.
2. **Money**: net worth, spending, budgets, transactions, cards.
3. **Ask the model** about anything in their life.
4. **Log something**: journal, check-in, quick notes.

Comparable products each do one job: Monarch (money), Day One (journal), ChatGPT (asking), Apple
Health (health). None joins them, and none keeps everything on the owner's own machine.

## Gap (what is wrong today)
Findings from evaluating the current pages, worst first:

| Severity | Finding | Heuristic |
|---|---|---|
| Major | Seven top-level destinations (Today, Chat, Finance, Reports, Check-in, Journal, Face ID) plus ten Finance tabs. On a phone the top bar overflows and "Journal" is cut off. | Recognition over recall; aesthetic and minimalist design |
| Major | Asking and logging, two of the four jobs, have no entry point on most pages. Ask links are scattered; logging means finding Journal or Check-in. | Flexibility and efficiency of use |
| Major | Chat lives on a different address (port 8443), so it feels like a second app, with its own header. | Consistency and standards |
| Minor | Face ID setup sits in the main navigation although it is a one-time setting. | Minimalist design |
| Minor | "Reports" means weekly reviews at the top level and money reports inside Finance. | Consistency (one word, two meanings) |
| Minor | The record-sleeve look reads as a costume (owner: "too themed"). | Aesthetic and minimalist design |

## Audience
One owner: comfortable with technology, likes music (Tame Impala, Linkin Park) and memes, wants the
app to be "innovative but clean, fun and intuitive". Mostly one-handed on an iPhone.

## Scope of the redesign
In:
- **Structure**: four destinations, the same everywhere: **Today, Money, Ask, Journal**. Settings
  (Face ID, personality, appearance) move behind a "Settings" item. On a phone they become a bottom
  tab bar within thumb reach; on the Mac a top bar.
- **Ask and log from anywhere**: every page ends its header with one "Ask or log" field. Typing a
  question opens Ask with it filled in; starting with "log" or picking "Log it" saves a journal note.
  Nothing is sent until the owner presses the button.
- **Money**: ten tabs become five primary ones (Overview, Transactions, Budgets, Reports, Splits)
  plus "More" (Assets, Debts, Cards, Forecast). Same pages, fewer choices up front.
- **Journal**: Write, Check-in and Weekly reviews together (the old top-level "Reports" becomes
  "Weekly reviews").
- **A new visual world** replacing Side A / Side B, with the day/evening switch kept as a calmer
  light/dark change.

Out (unchanged): every calculation, approval flow, privacy rule and URL (old URLs keep working).
Chat stays its own server for safety; the redesign makes it look and navigate like the same app.

## Constraints
- Privacy copy stays plain: say what stayed on the Mac.
- No jokes on health, wellbeing, money warnings, approvals or errors; personality stays optional.
- Operate mode: standard controls, clear states, fast pages, no client framework.
- Fonts and assets ship with the app or come from the OS; nothing is fetched from the internet.

## Key journeys
- **Morning check (phone, 30 seconds)**: open Today → "Needs you" list → approve a split with Face ID
  → see "nothing else needs you" → leave.
- **Ask from anywhere**: on Money → type "why is dining up?" in the header field → Ask opens with the
  question ready → Send.
- **Evening log (couch, dark)**: open the app → Today in evening mode leads with "Write two lines" →
  save → mood picks it up later.
- **Money glance**: Money → net worth and this month's spending → tap a category → its transactions.

## Success signals (local only, never sent anywhere)
- The four jobs are each one tap from any page.
- A morning check finishes in under a minute.
- Nothing on the phone overflows or needs sideways scrolling, except wide charts.
