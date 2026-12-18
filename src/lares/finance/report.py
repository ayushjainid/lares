"""Weekly finance report: plain Markdown built by code from the analytics functions.

The report stays on the Mac (data_dir/reports). Only a fixed-wording notification
leaves the machine; you read the report on the tailnet-only reports page.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from pathlib import Path

from ..textsafe import clean_untrusted
from . import analytics as A
from .ledger import Ledger


@dataclass
class WeeklyReport:
    path: Path
    attention_items: int


def build_weekly(ledger: Ledger, today: date) -> tuple[str, int]:
    s = A.monthly_summary(ledger, None, today)
    b = A.budget_status(ledger, None, today)
    g = A.goal_progress(ledger, today)
    an = A.anomalies(ledger, None, today)

    over = [x for x in b["budgets"] if x["status"] in ("over", "at_risk")]
    behind = [x for x in g["goals"] if x["status"] not in ("on_track", "complete")]
    findings = an["findings"]
    attention = len(over) + len(behind) + len(findings) + len(ledger.errors) + \
        sum(1 for t in ledger.transactions if t.flag == "!")

    lines = [
        f"# Weekly finance report, {today.isoformat()}",
        "",
        f"## {s['month']} so far (as of {s['as_of']})",
        f"- Income: ${s['income']}",
        f"- Spent: ${s['spent']} (previous 3-month average ${s['avg_spent_previous_3_months']})",
        f"- Net saved: {_money(s['net_saved'])} (savings rate {s['savings_rate_pct']}%)",
        "",
        "## Budgets over or at risk",
    ]
    lines += [f"- {x['account']}: ${x['actual']} of ${x['budget']} ({x['pct_used']}%), "
              f"projected ${x['projected_month_end']} by month end: **{x['status'].replace('_', ' ')}**"
              for x in over] or ["- None"]
    lines += ["", "## Goals"]
    lines += [f"- {x['name']}: {x['pct_complete']}% of ${x['target']}, needs ${x['required_per_month']}/month, "
              f"saving ${x['avg_saved_per_month_last_3_months']}/month: **{x['status'].replace('_', ' ')}**"
              for x in g["goals"]] or ["- No goals set"]
    lines += ["", "## Things to check (merchant text is from the bank and untrusted)"]
    lines += [f"- {f['date']} {f['type'].replace('_', ' ')}: {clean_untrusted(f['payee'] or '', 60)} "
              f"${f['amount']}. {f['detail']}" for f in findings] or ["- Nothing unusual"]
    review = sum(1 for t in ledger.transactions if t.flag == "!")
    if review or ledger.errors:
        lines += ["", "## Ledger housekeeping",
                  f"- {review} transaction(s) flagged `!` need a category (fix in Fava).",
                  f"- {len(ledger.errors)} ledger error(s)."]
    return "\n".join(lines) + "\n", attention


def write_weekly(ledger: Ledger, today: date, reports_dir: Path) -> WeeklyReport:
    text, attention = build_weekly(ledger, today)
    reports_dir.mkdir(parents=True, exist_ok=True)
    path = reports_dir / f"finance-weekly-{today.isoformat()}.md"
    path.write_text(text)
    path.chmod(0o600)
    return WeeklyReport(path, attention)


def _money(v) -> str:
    """$1,234.50, or -$1,234.50 when negative (never $-1234.50)."""
    from decimal import Decimal

    d = Decimal(str(v))
    return f"{'-' if d < 0 else ''}${abs(d):,.2f}"
