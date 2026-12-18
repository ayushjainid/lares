"""`lares init`: create an empty data folder skeleton from templates.

Creates only what is missing and never overwrites or reads existing files, so it is
safe to run on a folder you have already started filling in. Everything it writes is a
blank template: no personal data comes from the repo.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

CONFIG_TEMPLATE = """\
# Lares settings. Secrets are NOT stored here: they live in the macOS Keychain.
secret_backend = "keychain"

[approval]
# Fill these in when you set up Tailscale (docs/SETUP.md, part F):
# owner_login = "your-tailscale-login"
# extra_allowed_hosts = ["node-a.your-tailnet.ts.net"]

[splitwise]
mode = "manual"              # splits stay on this Mac; add one lump per friend to Splitwise yourself
# my_name = "Your Name"      # as Splitwise shows you, for `lares splits import-splitwise`

[policy]
max_cost = "300.00"          # largest single split
max_pushes_per_day = 5

[notify]
backend = "none"             # "macos" (banner on this Mac) or "ntfy" (push to your phone)
# ntfy_url = "https://ntfy.sh/<long-random-topic>"
# click_url = "https://node-a.your-tailnet.ts.net:8443/reports"

[fitness]
hevy_enabled = false         # true after `lares fitness set-key` (needs Hevy Pro): hourly read-only sync

[health]
receiver_enabled = false     # true after `lares health set-token`: receives Health Auto Export posts

[backup]
# restic repositories; see docs/SETUP.md, "Backups"
# repositories = ["/Volumes/LifeBackup/lares-restic", "b2:your-bucket:lares"]
keep_daily = 7
keep_weekly = 8
keep_monthly = 24
"""

LEDGER_TEMPLATE = """\
; Lares ledger. Replace the example accounts with yours. Keep Assets:Receivables:Splitwise.
option "title" "Lares"
option "operating_currency" "USD"

2020-01-01 open Assets:Bank:Checking           USD
2020-01-01 open Assets:Bank:Savings            USD
2020-01-01 open Assets:Receivables:Splitwise   USD
2020-01-01 open Liabilities:CreditCard:Main    USD
2020-01-01 open Income:Salary                  USD
2020-01-01 open Income:Other                   USD
2020-01-01 open Equity:Opening-Balances        USD
2020-01-01 open Expenses:Home:Rent             USD
2020-01-01 open Expenses:Utilities             USD
2020-01-01 open Expenses:Food:Groceries        USD
2020-01-01 open Expenses:Food:Dining           USD
2020-01-01 open Expenses:Food:Coffee           USD
2020-01-01 open Expenses:Transport             USD
2020-01-01 open Expenses:Shopping              USD
2020-01-01 open Expenses:Entertainment         USD
2020-01-01 open Expenses:Health                USD
2020-01-01 open Expenses:Subscriptions         USD
2020-01-01 open Expenses:Travel                USD
2020-01-01 open Expenses:Uncategorized         USD

; Opening balances: date it the day before your first imported transaction.
; 2026-05-31 * "Opening balances"
;   Assets:Bank:Checking            0.00 USD
;   Liabilities:CreditCard:Main     0.00 USD
;   Equity:Opening-Balances

; Monthly budgets (Fava format) and goals (name, account, target, deadline).
; 2026-01-01 custom "budget" Expenses:Food:Dining "monthly" 300.00 USD
; 2026-01-01 custom "goal" "Emergency fund" Assets:Bank:Savings 15000.00 USD 2027-12-31

include "splitwise.beancount"
include "investments.beancount"
include "imports/*.beancount"
"""

RULES_TEMPLATE = """\
# Import profiles, one per bank export format. Open your CSV and match the header names.
[profiles.checking]
account = "Assets:Bank:Checking"
date_column = "Date"
date_format = "%m/%d/%Y"
description_column = "Description"
amount_column = "Amount"          # or debit_column / credit_column
amount_sign = 1                   # -1 if the bank shows spending as positive numbers

[defaults]
expense = "Expenses:Uncategorized"
income = "Income:Other"

# Rules: first match wins. `pattern` is a case-insensitive regex on the description.
[[rules]]
pattern = "PAYROLL|DIRECT DEP"
account = "Income:Salary"

[[rules]]
pattern = "TRANSFER TO SAVINGS"
skip = true
"""

MEDICATIONS_TEMPLATE = """\
# Your medicines, one block each, with the start date and every dose change. Lares only
# reads this file, to check results at the right time; it never suggests changes.
# class: statin | levothyroxine | glucose_lowering | other (other needs target + recheck_weeks)
#
# [[medication]]
# name = "Atorvastatin"
# class = "statin"
# intensity = "moderate"
# doses = [
#   { date = 2026-03-02, dose = "10 mg" },
# ]
"""

GOALS_TEMPLATE = """\
# Fitness goals. kinds: workouts_per_week (target), e1rm (exercise, target_kg), body_weight (target_kg)
#
# [[goal]]
# kind = "workouts_per_week"
# target = 4
#
# [[goal]]
# kind = "e1rm"
# exercise = "Bench Press (Barbell)"    # exact name as in Hevy
# target_kg = 100
# deadline = 2027-06-30
"""

WARDROBE_TEMPLATE = """\
# Your clothes, one [[item]] each. Only name and category are required.
# category: top, bottom, dress, mid, outer, shoes, underwear, socks, sleep, swim, active, accessory
# warmth 1 (very light) .. 5 (very warm); formality 1 (athletic) .. 5 (formal)
# tags help the packer: travel, formal (shoes), hike, gym, sandals, hot-weather
#
# [[item]]
# name = "Navy merino tee"
# category = "top"
# warmth = 2
# formality = 2
# colors = ["navy"]
# weight_g = 150
# tags = ["travel"]
"""

PREFERENCES_TEMPLATE = """\
[food]
diet = []          # e.g. ["vegetarian"]
allergies = []     # always respected in suggestions
dislikes = []
loves = []

[style]
palette = []
avoid = []
notes = ""

[packing]
default_bag = "carry_on"   # checked | carry_on | personal_item
laundry_ok = true
always_pack = ["Phone charger", "Passport or ID", "Medications"]

# Your own dating course-correction rules (defaults shown).
# [dating_rules]
# max_active_chats = 5
# max_first_dates_per_week = 2
"""

PEOPLE_TEMPLATE = """\
# Minimal personal CRM. Use aliases you'd be comfortable with the people seeing.
# relation: family | friend | colleague | date. cadence_days: how often you'd like to be in touch.
# birthday: MM-DD.
#
# [[person]]
# alias = "Mom"
# relation = "family"
# cadence_days = 7
# birthday = "01-31"
"""

HOBBY_GOALS_TEMPLATE = """\
# [guitar]
# minutes_per_week = 150
# [guitar.bpm_targets]
# "G-C-D changes" = 100
"""

FILES: dict[str, str] = {
    "config.toml": CONFIG_TEMPLATE,
    "finance/main.beancount": LEDGER_TEMPLATE,
    "finance/import_rules.toml": RULES_TEMPLATE,
    "finance/splitwise.beancount": "; Splitwise broker write-backs (appended by lares)\n",
    "finance/investments.beancount": "; Investment accounts, commodities and prices\n",
    "finance/imports/0000-placeholder.beancount": "; Imported bank transactions land in this folder\n",
    "health/medications.toml": MEDICATIONS_TEMPLATE,
    "fitness/goals.toml": GOALS_TEMPLATE,
    "health/labs-template.csv": "date,test,value,unit,ref_low,ref_high,flag,lab,fasting,loinc\n",
    "wardrobe/items.toml": WARDROBE_TEMPLATE,
    "notes/preferences.toml": PREFERENCES_TEMPLATE,
    "relationships/people.toml": PEOPLE_TEMPLATE,
    "hobbies/goals.toml": HOBBY_GOALS_TEMPLATE,
}
DIRS = ("finance/imports", "broker", "audit", "reports", "logs", "health", "fitness", "documents",
        "notes", "journal", "lifestyle", "wardrobe", "relationships", "hobbies")


@dataclass
class InitResult:
    root: Path
    created: list[str] = field(default_factory=list)
    kept: list[str] = field(default_factory=list)


def init_data_dir(root: Path) -> InitResult:
    root = root.expanduser()
    res = InitResult(root)
    root.mkdir(parents=True, exist_ok=True)
    os.chmod(root, 0o700)
    for d in DIRS:
        p = root / d
        if not p.exists():
            p.mkdir(parents=True)
            os.chmod(p, 0o700)
            res.created.append(d + "/")
    for rel, text in FILES.items():
        p = root / rel
        if p.exists():
            res.kept.append(rel)
            continue
        p.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as fh:
            fh.write(text)
        res.created.append(rel)
    return res
