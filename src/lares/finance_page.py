"""The Finance tab: net worth, cash flow, budgets, transactions with review, debts, and splits.

HTML only (no JavaScript). Every number comes from tested code in lares.finance; merchant names are
untrusted bank text, cleaned and escaped here. Forms post back to the Today app with its CSRF token.
"""

from __future__ import annotations

import html
import re
from datetime import date, timedelta
from decimal import Decimal
from urllib.parse import quote, urlencode

from . import ui
from .finance import analytics as A
from .finance import assets as AS
from .finance import budgets as BG
from .finance import categorize as C
from .finance import debts as D
from .finance import history as H
from .finance.ledger import Ledger
from .finance.overview import Overview
from .textsafe import clean_untrusted

E = html.escape
# Five tabs up front; the rest behind "More" (on a phone they sit at the end of the scrolling row).
TABS = (("/finance", "Overview"), ("/finance/transactions", "Transactions"), ("/finance/budgets", "Budgets"),
        ("/finance/reports", "Reports"), ("/finance/splits", "Splits"))
MORE = (("/finance/assets", "Assets"), ("/finance/debts", "Debts"), ("/finance/cards", "Cards"),
        ("/finance/forecast", "Forecast"))


def usd(d: Decimal | str | int, cents: bool = False, sign: bool = False) -> str:
    d = Decimal(d)
    neg = d < 0
    body = f"{abs(d):,.2f}" if cents else f"{abs(d):,.0f}"
    return ("−" if neg else ("+" if sign and d > 0 else "")) + "$" + body


def pretty(account: str) -> str:
    """Expenses:Food:Dining -> Food · Dining; Income:Salary -> Salary."""
    parts = [re.sub(r"(?<=[a-z])(?=[A-Z])", " ", x) for x in account.split(":")]
    return " · ".join(parts[1:]) if len(parts) > 1 else parts[0]


def ordinal(n: int) -> str:
    return f"{n}{'th' if 10 <= n % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"


def subnav(active: str, review: int = 0) -> str:
    """The Money sections (a sidebar on wide screens); see money_page.sidebar."""
    from .money_page import sidebar

    return sidebar(active, review)


def _chart(series: list[tuple[str, Decimal]]) -> str:
    if not series:
        return ""
    vals = [v for _, v in series]
    hi, lo = max(max(vals), Decimal(0)), min(min(vals), Decimal(0))
    span = (hi - lo) or Decimal(1)
    w, h, gap = 600, 120, 6
    bw = (w - gap * (len(vals) - 1)) / len(vals)
    zero = float(hi / span) * h
    bars = []
    for i, (when, v) in enumerate(series):
        bh = max(2.0, float(abs(v) / span) * h)
        y = zero - bh if v >= 0 else zero
        month = date.fromisoformat(when).strftime("%b %Y")
        bars.append(f'<rect x="{i * (bw + gap):.1f}" y="{y:.1f}" width="{bw:.1f}" height="{bh:.1f}" rx="3" '
                    f'class="{"pos" if v >= 0 else "neg"}{" last" if i == len(vals) - 1 else ""}">'
                    f"<title>{month}: {usd(v)}</title></rect>")
    first, last = date.fromisoformat(series[0][0]), date.fromisoformat(series[-1][0])
    label = f"Net worth by month, {first:%b %Y} {usd(vals[0])} to {last:%b %Y} {usd(vals[-1])}"
    return (f'<figure class=nwchart><svg viewBox="0 0 {w} {h}" preserveAspectRatio="none" role="img" '
            f'aria-label="{E(label)}">{"".join(bars)}</svg>'
            f"<figcaption><span>{first:%b %Y}</span><span>{last:%b %Y}</span></figcaption></figure>")


def _short(v: float) -> str:
    a = abs(v)
    if a >= 1_000_000:
        t = f"${a / 1_000_000:.2f}".rstrip("0").rstrip(".") + "M"
    elif a >= 10_000:
        t = f"${a / 1000:.1f}".rstrip("0").rstrip(".") + "K"
    elif a >= 1000:
        t = f"${a / 1000:.2f}".rstrip("0").rstrip(".") + "K"
    else:
        t = f"${a:,.0f}"
    return ("-" if v < 0 else "") + t


def _ticks(lo: float, hi: float, n: int = 5) -> list[float]:
    """Round y-axis values that cover lo..hi."""
    import math

    span = (hi - lo) or abs(hi) or 1.0
    raw = span / (n - 1)
    mag = 10 ** math.floor(math.log10(raw))
    step = next(m * mag for m in (1, 2, 2.5, 5, 10) if m * mag >= raw)
    start = math.floor(lo / step) * step
    out = [start]
    while out[-1] < hi - 1e-9:
        out.append(out[-1] + step)
    return out


def line_chart(points: list[tuple[date, Decimal]], chat_url: str = "") -> str:
    """Net worth over the chosen period. The script in /static/nwchart.js adds hover and tap; without it, the
    figure still reads as a chart with a text summary."""
    if len(points) < 2:
        return ""
    vals = [float(v) for _, v in points]
    pad = (max(vals) - min(vals)) * 0.08 or max(abs(vals[0]) * 0.02, 1.0)
    ticks = _ticks(min(vals) - pad, max(vals) + pad)
    lo, hi = ticks[0], ticks[-1]
    w, h = 1000.0, 300.0

    def xy(i: int, v: float) -> tuple[float, float]:
        return (i / (len(vals) - 1) * w, h - (v - lo) / (hi - lo) * h)

    pts = [xy(i, v) for i, v in enumerate(vals)]
    line = "M" + " L".join(f"{x:.1f},{y:.1f}" for x, y in pts)
    area = line + f" L{w:.0f},{h:.0f} L0,{h:.0f} Z"
    grid = "".join(f'<line x1=0 x2={w:.0f} y1="{xy(0, t)[1]:.1f}" y2="{xy(0, t)[1]:.1f}"/>' for t in ticks)
    yax = "".join(f'<li style="top:{(hi - t) / (hi - lo) * 100:.2f}%">{_short(t)}</li>' for t in ticks)
    n = len(points)
    idx = sorted({round(k * (n - 1) / 5) for k in range(6)})
    xax = "".join(f'<li style="left:{i / (n - 1) * 100:.2f}%">{points[i][0]:%b %-d}</li>' for i in idx)
    first, last = points[0], points[-1]
    change = last[1] - first[1]
    label = (f"Net worth from {first[0]:%b %-d, %Y} ({usd(first[1])}) to {last[0]:%b %-d, %Y} ({usd(last[1])}), "
             f"a change of {usd(change, sign=True)}")
    data = ";".join(f"{d.isoformat()},{v}" for d, v in points)
    return (f'<figure class=nwline data-points="{data}" data-chat="{E(chat_url)}" aria-label="{E(label)}">'
            f'<div class=nwplot tabindex=0 role=img aria-label="{E(label)}">'
            f'<ul class=yax aria-hidden=true>{yax}</ul>'
            f'<svg viewBox="0 0 {w:.0f} {h:.0f}" preserveAspectRatio="none" aria-hidden=true>'
            f'<defs><linearGradient id=nwfill x1=0 x2=0 y1=0 y2=1><stop offset=0 stop-color="currentColor" '
            f'stop-opacity=".22"/><stop offset=1 stop-color="currentColor" stop-opacity="0"/></linearGradient></defs>'
            f'<g class=grid>{grid}</g><path class=area d="{area}"/>'
            f'<path class=ln d="{line}" vector-effect=non-scaling-stroke /></svg>'
            f'<i class=guide hidden></i><i class=dot hidden></i>'
            f'<div class=tip hidden role=status aria-live=polite></div></div>'
            f'<ol class=xax aria-hidden=true>{xax}</ol></figure>')


def _parts(ex: dict) -> str:
    rows = [("Income", ex["parts"]["income"]), ("Spending", ex["parts"]["spending"]),
            ("Markets and valuations", ex["parts"]["market_and_valuation"]),
            ("Other entries", ex["parts"]["equity_entries"])]
    items = "".join(f"<div><dt>{E(k)}</dt><dd>{usd(v, sign=True)}</dd></div>" for k, v in rows
                    if Decimal(v) != 0 or k in ("Income", "Spending"))
    return f"<dl class=moved>{items}</dl>"


def _assets_vs_debts(assets: Decimal, debts: Decimal) -> str:
    total = assets + max(debts, Decimal(0))
    a = int(assets / total * 100) if total > 0 else 100
    return (f'<div class=avd role="img" aria-label="Assets {usd(assets)}, debts {usd(debts)}">'
            f'<i class=a style="width:{a}%"></i><i class=d style="width:{100 - a}%"></i></div>'
            f'<p class="avd-legend"><span><i class=a></i>Assets {usd(assets)}</span>'
            f"<span><i class=d></i>Debts {usd(debts)}</span></p>")


def _bar(pct: float, status: str = "") -> str:
    p = max(0, min(100, int(pct)))
    return f'<div class="bar {E(status)}" aria-hidden=true><i style="width:{p}%"></i></div>'


def overview_page(ov: Overview, ledger: Ledger, today: date, review: int, owed_to_you: Decimal,
                  debts: list[D.Debt], subs: dict, cfg=None, plan: BG.Plan | None = None, period: str = "1m",
                  chat_url: str = "") -> str:
    period = period if period in H.PERIODS else "1m"
    start = H.period_start(period, today, H.first_date(ledger, today))
    points = H.series(ledger, start, today)
    ex = H.explain_change(ledger, start, today)
    change, pct = Decimal(ex["change"]), ex["change_pct"]
    trend = "up" if change > 0 else "down" if change < 0 else "flat"
    arrow = {"up": "↗", "down": "↘", "flat": "→"}[trend]
    when = "since " + f"{start:%b %-d}" if period == "all" else H.PERIODS[period].lower() + " change"
    picker = "".join(f'<a href="/finance?period={k}"{" aria-current=true" if k == period else ""}>'
                     f'{"YTD" if k == "ytd" else "All" if k == "all" else k.upper()}</a>' for k in H.PERIODS)
    explain = ask_link(chat_url, f"Explain why my net worth changed from {start:%b %-d, %Y} to {today:%b %-d, %Y}.",
                       "Explain this change")
    hero = (f"<section class='card nwcard'><div class=nwhead><div class=nwfig><p class=lede>Net worth</p>"
            f"<p class=nwbig>{usd(ov.net, True)}</p>"
            f"<p class='nwchg {trend}'><b>{arrow} {usd(abs(change), True)}"
            + (f" ({'+' if change > 0 else '-' if change < 0 else ''}{abs(Decimal(pct)):.1f}%)" if pct else "")
            + f"</b> <span>{E(when)}</span></p></div>"
            f"<nav class=seg aria-label='Period'>{picker}</nav></div>"
            f"{line_chart(points, chat_url)}"
            f"<div class=nwfoot>{_parts(ex)}{explain}</div>"
            f"{_assets_vs_debts(ov.assets, ov.debts)}</section>"
            '<script src="/static/nwchart.js" defer></script>')
    groups = "".join(
        f"<details class=grp><summary><span>{E(g.name)}</span><b>{usd(g.total if g.name != 'Debts' else -g.total)}"
        f"</b></summary><ul>" + "".join(f"<li><span>{E(pretty(a))}</span><span>{usd(v if g.name != 'Debts' else -v, True)}"
                                        f"</span></li>" for a, v in g.accounts) + "</ul></details>"
        for g in ov.groups)
    unpriced = (f"<p class=muted>No price yet for {E(', '.join(ov.unpriced))}; counted at cost.</p>"
                if ov.unpriced else "")
    accounts = f"<section class='card panel'><h2>Accounts</h2>{groups}{unpriced}</section>"

    m = A.monthly_summary(ledger, None, today)
    last = A.monthly_summary(ledger, A.add_months(today.replace(day=1), -1).strftime("%Y-%m"), today)
    net = Decimal(m["net_saved"])
    if m["savings_rate_pct"] is None:
        rate = "no income yet"
    elif net >= 0:
        rate = f"{m['savings_rate_pct']}% saved"
    else:
        rate = "spent more than came in"
    flow = (f"<section class='card panel'><h2>Cash flow · {today:%B}</h2>"
            f"<dl class=glance><div><dt>Income</dt><dd>{usd(m['income'])}</dd></div>"
            f"<div><dt>Spent</dt><dd>{usd(m['spent'])}</dd></div>"
            f"<div><dt>Left over</dt><dd>{usd(m['net_saved'], sign=True)} · {E(rate)}</dd></div></dl>"
            f"<p class=muted>Last month you spent {usd(last['spent'])}; your 3-month average is "
            f"{usd(m['avg_spent_previous_3_months'])}.</p></section>")

    budgets = budget_card(ledger, today, plan or BG.Plan(), subs)

    cats = A.spending_by_category(ledger, today.replace(day=1), today + timedelta(days=1), 2)["categories"][:6]
    cat_rows = "".join(
        f'<li><a href="/finance/transactions?{urlencode({"cat": c["category"]})}">{E(pretty(c["category"]))}</a>'
        f"<span>{usd(c['amount'])}</span>{_bar(float(c['share_pct'] or 0))}</li>" for c in cats)
    spending = (f"<section class='card panel'><h2>Where it went</h2><ul class=cats>{cat_rows}</ul></section>"
                if cat_rows else "")

    soon = [s for s in subs.get("subscriptions", []) if s["status"] == "active"
            and today <= date.fromisoformat(s["next_expected"]) <= today + timedelta(days=30)]
    soon.sort(key=lambda s: s["next_expected"])
    rec_rows = "".join(f"<li><span class=when>{date.fromisoformat(s['next_expected']):%b %d}</span>"
                       f"<span class=grow>{E(clean_untrusted(s['merchant'], 60))}</span><span>{usd(s['amount'], True)}"
                       f"</span></li>" for s in soon[:8])
    recurring = (f"<section class='card panel'><h2>Coming up</h2><ul class=rec>{rec_rows}</ul>"
                 f"<p class=muted>{E(str(subs.get('active_subscriptions', 0)))} subscriptions, "
                 f"{usd(subs.get('subscriptions_per_year', '0'))} a year.</p></section>" if rec_rows else "")

    g_rows = "".join(
        f"<div class=prog><div class=row><b>{E(g['name'])}</b><span class=muted>{usd(g['current'])} of "
        f"{usd(g['target'])}</span></div>{_bar(float(g['pct_complete'] or 0))}"
        f"<p class=muted>{usd(g['required_per_month'])}/month to reach it by "
        f"{date.fromisoformat(g['deadline']):%b %Y} · {E(g['status'].replace('_', ' '))}</p></div>"
        for g in A.goal_progress(ledger, today)["goals"])
    goals = f"<section class='card panel'><h2>Goals</h2>{g_rows}</section>" if g_rows else ""

    t = D.totals(debts)
    debt_card = (f"<section class='card panel'><h2>Debts</h2><p class=big>{usd(t['owed'])}</p>"
                 f"<p class=muted>{len(debts)} account{'s' if len(debts) != 1 else ''} · "
                 f"{usd(t['monthly_payments'])}/month in payments"
                 + (f" · {usd(t['interest_left'])} interest left" if t["interest_left"] else "")
                 + "</p><p><a href=/finance/debts>See debts and payoff dates</a></p>"
                 + (f"<p class=muted>Friends owe you {usd(owed_to_you, True)}: <a href=/finance/splits>Splits</a></p>"
                    if owed_to_you > 0 else "") + "</section>")

    review_card = (f"<p class='card review-cta'><b>{review} transaction{'s need' if review != 1 else ' needs'} a "
                   f"category.</b> <a class='btn primary' href='/finance/transactions?review=1'>Review</a></p>"
                   if review else "")
    left = review_card + flow + budgets + spending + goals
    right = accounts + debt_card + recurring
    return (subnav("/finance", review) + hero + f"<div class=cols><div class=main>{left}</div>"
            f"<div class=side>{right}<p class=muted>Full ledger: Fava on this Mac at 127.0.0.1:5001.</p></div></div>")


def _month_nav(month: date, params: dict) -> str:
    prev = A.add_months(month, -1)
    nxt = A.add_months(month, 1)

    def link(d: date) -> str:
        return "/finance/transactions?" + urlencode({**params, "month": d.strftime("%Y-%m")})
    return (f'<p class=monthnav><a href="{E(link(prev))}" aria-label="Previous month">← {prev:%b}</a>'
            f"<b>{month:%B %Y}</b><a href=\"{E(link(nxt))}\" aria-label=\"Next month\">{nxt:%b} →</a></p>")


def _acct_cell(account: str) -> str:
    from .finance.logos import logo_url

    src = logo_url(account)
    img = f'<img class=alogo src="{E(src)}" alt="" width=18 height=18 loading=lazy>' if src else ""
    return f"{img}{E(pretty(account))}"


def _cat_options(cats: list[str], first: list[str], selected: str = "") -> str:
    opts = [f'<option value="{E(c)}"{" selected" if c == selected else ""}>{E(pretty(c))}</option>' for c in first]
    if first:
        opts.append("<option disabled>──────</option>")
    opts += [f'<option value="{E(c)}"{" selected" if c == selected and c not in first else ""}>{E(pretty(c))}</option>'
             for c in cats if c not in first]
    return "".join(opts)


def transactions_page(ledger: Ledger, today: date, csrf: str, memory: dict[str, str], month: str | None = None,
                      cat: str = "", query: str = "", review_only: bool = False, msg: str = "", tag: str = "",
                      rules: list[dict] | None = None, acct: str = "", all_time: bool = False,
                      cards: list | None = None, show_rewards: bool = False) -> str:
    from .finance import rewards as RW

    has_cards = bool(cards)
    if not show_rewards:
        cards = None  # card rewards are hidden unless the owner ticks "Card rewards"

    start, end = A.parse_month(month, today)
    if all_time:
        start, end = date(1900, 1, 1), date(9999, 1, 1)
    cats = C.categories(ledger)
    queue = C.review_queue(ledger, memory)
    parts = [subnav("/finance/transactions", len(queue))]
    from .money_page import head
    from .money_page import tabs as _tabs

    cur_tab = "/finance/transactions?review=1" if review_only else (
        "/finance/transactions?tag=receipt" if tag == "receipt" else "/finance/transactions")
    parts.append(head("Transactions", "", "", _tabs(
        [("/finance/transactions", "All"), ("/finance/transactions?review=1", f"Needs review ({len(queue)})"),
         ("/finance/transactions?tag=receipt", "Receipts")], cur_tab, "Show")))
    if msg:
        parts.append(f"<div class=flash role=status>{E(msg)}</div>")
    if queue:
        items = []
        for it in queue[:20]:
            same = len(C.same_merchant_ids(ledger, it.id))
            hint = ("Suggested from your history" if it.suggestions else "New merchant: pick a category")
            if not it.editable:
                items.append(f"<li class=card><div class=grow><b>{E(it.merchant)}</b><span class=muted>{it.date:%b %d}"
                             f" · {usd(it.amount, True)}</span><span class=muted>Hand-written entry: edit it in Fava."
                             f"</span></div></li>")
                continue
            items.append(
                f"<li class=card><form method=post action=/finance/categorize class=reviewform>"  # noqa: S608 (HTML, not SQL)
                f'<input type=hidden name=csrf value="{E(csrf)}"><input type=hidden name=id value="{E(it.id)}">'
                f"<div class=grow><b class=merchant>{E(it.merchant)}</b><span class=muted>{it.date:%b %d} · "
                f"{usd(it.amount, True)} · {E(hint)}</span></div>"
                f'<label class=sr for="c-{E(it.id)}">Category</label>'
                f'<select id="c-{E(it.id)}" name=account required>'
                + ("" if it.suggestions else "<option value='' selected disabled>Pick a category</option>")
                + _cat_options(cats, it.suggestions, (it.suggestions or [""])[0]) + "</select>"
                "<label class=opt><input type=checkbox name=always value=1 checked> Always for this merchant</label>"
                + (f"<label class=opt><input type=checkbox name=all value=1 checked> All {same} from it</label>"
                   if same > 1 else "")
                + "<button class=ok type=submit>Save</button></form></li>")
        add = ("<details class=newcat><summary>Need a new category?</summary>"
               f"<form method=post action=/finance/category><input type=hidden name=csrf value=\"{E(csrf)}\">"
               "<label class=sr for=newcat>New category</label><input id=newcat type=text name=account maxlength=80 "
               "placeholder='Expenses:Food:Bakery' required><button type=submit>Add category</button></form></details>")
        parts.append(f"<section class=sec><div class=sec-head><h2>To review</h2><span>{len(queue)} waiting · merchant "
                     f"names are bank text, shown as-is</span></div><ul class=review>{''.join(items)}</ul>{add}</section>")

    params = {k: v for k, v in (("cat", cat), ("q", query), ("tag", tag), ("acct", acct),
                                ("rw", "1" if show_rewards else "")) if v}
    accts = C.money_accounts(ledger)
    acct_select = ("<label class=sr for=acct>Account</label><select id=acct name=acct><option value=''>All accounts</option>"
                   + "".join(f'<option value="{E(a)}"{" selected" if a == acct else ""}>{E(pretty(a))}</option>'
                             for a in accts) + "</select>") if len(accts) > 1 else ""
    tags = C.all_tags(ledger)
    tag_select = ("<label class=sr for=tag>Tag</label><select id=tag name=tag><option value=''>All tags</option>"
                  + "".join(f'<option value="{E(x)}"{" selected" if x == tag else ""}>#{E(x)}</option>' for x in tags)
                  + "</select>") if tags else ""
    filters = ("<form method=get action=/finance/transactions class=filters>"
               + ("" if all_time else f'<input type=hidden name=month value="{start:%Y-%m}">')
               + f'<label class=sr for=cat>Category</label><select id=cat name=cat><option value="">All categories</option>'
               f'{_cat_options(cats + ["Transfer"], [], cat)}</select>{acct_select}{tag_select}'
               f'<label class=sr for=q>Search by name</label><input id=q type=search name=q value="{E(query)}" '
               f'maxlength=60 placeholder="Search by name">'
               f'<label class=opt><input type=checkbox name=all value=1{" checked" if all_time else ""}> All months</label>'
               + (f'<label class=opt><input type=checkbox name=rw value=1{" checked" if show_rewards else ""}> Card rewards'
                  '</label>' if has_cards else "")
               + '<button type=submit>Filter</button>'
               + ('<a class="btn quiet" href="/finance/transactions">Clear</a>' if params else "") + "</form>")
    from .finance.views import TxnSummary

    rows, total_in, total_out = [], Decimal(0), Decimal(0)
    summ = TxnSummary()
    days: dict[date, list[str]] = {}
    day_net: dict[date, Decimal] = {}
    needle = query.strip().lower()[:60]
    earned: dict[str, list] = {}
    if cards:
        for e in RW.earnings(ledger, cards, start if not all_time else date(1900, 1, 1), min(end, today + timedelta(days=1))):
            earned.setdefault(e.txn_id, []).append(e)
    for t in reversed(ledger.transactions):
        if not start <= t.date < end:
            continue
        c = C.category_of(t)
        if cat and not (c == cat or c.startswith(cat + ":")):
            continue
        payee = clean_untrusted(t.payee, 80)
        if needle and needle not in payee.lower() and needle not in clean_untrusted(t.narration or "", 120).lower():
            continue
        a_side = C.account_of(t)
        if acct:
            if not any(p.account == acct or p.account.startswith(acct + ":") for p in t.postings):
                continue
            a_side = acct
        if review_only and not C.needs_review(t):
            continue
        if tag and tag not in (t.entry.tags or ()):
            continue
        amount, kind = A._txn_amount(t)
        if kind == "income":
            total_in += amount
        elif kind in ("expense", "refund"):
            total_out += amount
        flag = " <span class=tag>review</span>" if C.needs_review(t) else ""
        flag += "".join(f" <span class='tag plain'>#{E(x)}</span>" for x in sorted(t.entry.tags or ()))
        cls = "in" if kind in ("income", "refund") else ("xfer" if kind == "transfer" else "")
        shown = usd(abs(amount), True) if kind != "expense" else usd(-amount, True)
        parts_ = C.split_parts(t)
        shown_cat = f"Split · {len(parts_)}" if len(parts_) > 1 else pretty(c)
        rw = ""
        if t.id in earned:
            got = sum((e.reward for e in earned[t.id]), Decimal(0))
            miss = sum((e.missed for e in earned[t.id]), Decimal(0))
            rw = f"<span class=rwd>+{usd(got, True)} back</span>" if got else ""
            if miss >= Decimal("0.05"):
                flag += f" <span class='tag plain'>{E(earned[t.id][0].best_card)} earns {usd(miss, True)} more</span>"
        elif cards and kind == "expense" and any(p.account.startswith("Assets:Bank") for p in t.postings):
            card, val = RW.best_for_txn(ledger, cards, t)
            if card is not None and val >= 1.5 and not c.startswith(RW.NOT_ON_CARDS):
                flag += f" <span class='tag plain'>{E(card.name)}: {val:g}% back</span>"
        summ.add(t)
        from .money_page import avatar
        rows.append(t.id)
        days.setdefault(t.date, []).append(
            f"<tr><td class=m><a href=\"/finance/t/{E(t.id)}\">{avatar(payee)}<span>{E(payee)}</span></a>{flag}"
            f"</td><td class=c>{E(shown_cat)}</td><td class='c acct'>{_acct_cell(a_side)}</td>"
            f"<td class='a {cls}'>{'+' if cls == 'in' else ''}{shown}{rw}</td>"
            f"<td class=go><a href=\"/finance/t/{E(t.id)}\" aria-label='Open'>›</a></td></tr>")
        day_net[t.date] = day_net.get(t.date, Decimal(0)) + (amount if kind in ("income", "refund") else
                                                               -amount if kind == "expense" else Decimal(0))
        if len(rows) >= 300:
            break
    groups = "".join(
        f"<tbody><tr class=dayhead><th colspan=3 scope=rowgroup>{d:%B %-d, %Y}</th>"
        f"<td class=a colspan=2>{usd(day_net[d], True, sign=True)}</td></tr>{''.join(rs)}</tbody>"
        for d, rs in days.items())
    table = (f"<table class='txns byday'><thead class=sr><tr><th>Merchant</th><th>Category</th><th>Account</th>"
             f"<th>Amount</th><th></th></tr></thead>{groups}</table>" if rows else
             "<p class='card muted'>No transactions match.</p>")
    csv_q = urlencode({**params, **({"all": "1"} if all_time else {"month": f"{start:%Y-%m}"})})
    largest = max(summ.largest_expense, summ.largest_income)
    summary = (
        "<section class='mcard side'><header><h3>Summary</h3></header><div class=mcbody><dl class=kv>"
        f"<div><dt>Total transactions</dt><dd>{summ.count}</dd></div>"
        f"<div><dt>Largest transaction</dt><dd>{usd(largest, True)}</dd></div>"
        f"<div><dt>Largest expense</dt><dd>{usd(summ.largest_expense, True)}</dd></div>"
        f"<div><dt>Average transaction</dt><dd>{usd(summ.average, True, sign=True)}</dd></div>"
        f"<div><dt>Total income</dt><dd class=pos>{usd(summ.income, True)}</dd></div>"
        f"<div><dt>Total spending</dt><dd>{usd(summ.spending, True)}</dd></div>"
        + (f"<div><dt>First transaction</dt><dd>{summ.first:%B %-d, %Y}</dd></div>"
           f"<div><dt>Last transaction</dt><dd>{summ.last:%B %-d, %Y}</dd></div>" if summ.first else "")
        + f"</dl><p class=center><a href=\"/finance/transactions.csv?{E(csv_q)}\" download>Download CSV</a></p>"
        "</div></section>")
    parts.append("<div class=twocol><div class=colmain><section class=sec>"
                 + ("<p class=muted>All months · newest first, up to 300</p>" if all_time else _month_nav(start, params))
                 + f"{filters}{table}</section></div><aside class=colside>{summary}</aside></div>")
    parts.append(receipt_form(csrf))
    parts.append(rules_section(rules or [], memory, cats, csrf))
    return "".join(parts)


def rules_section(rules: list[dict], memory: dict[str, str], cats: list[str], csrf: str) -> str:
    hidden = f'<input type=hidden name=csrf value="{E(csrf)}">'
    rule_items = "".join(
        f"<li><span>Contains <b>{E(r['contains'])}</b> → {E(pretty(r['account']))}</span>"
        f"<form method=post action=/finance/rule-delete>{hidden}<input type=hidden name=contains "
        f'value="{E(r["contains"])}"><button class=quiet type=submit>Remove</button></form></li>' for r in rules)
    mem_items = "".join(
        f"<li><span>{E(k)} → {E(pretty(v))}</span><form method=post action=/finance/merchant-forget>{hidden}"
        f'<input type=hidden name=key value="{E(k)}"><button class=quiet type=submit>Forget</button></form></li>'
        for k, v in sorted(memory.items())[:200])
    return (
        "<section class=sec><details class=later><summary>Rules · "
        f"{len(rules)} rule{'s' if len(rules) != 1 else ''}, {len(memory)} remembered merchant"
        f"{'s' if len(memory) != 1 else ''}</summary><div class=panel>"
        "<p class=muted>New imports use rules in import_rules.toml first, then these rules, then remembered merchants. "
        "Anything left waits for review.</p>"
        f"<form method=post action=/finance/rule-add class=filters>{hidden}<label class=sr for=rc>Description contains"
        "</label><input id=rc type=text name=contains maxlength=60 required placeholder='Description contains, e.g. UBER'>"
        f"<label class=sr for=ra>Category</label><select id=ra name=account required>{_cat_options(cats, [])}</select>"
        "<label class=opt><input type=checkbox name=apply value=1 checked> Apply to transactions waiting for review"
        "</label><button class=ok type=submit>Add rule</button></form>"
        + (f"<ul class=rules>{rule_items}</ul>" if rule_items else "")
        + (f"<h3>Remembered merchants</h3><ul class=rules>{mem_items}</ul>" if mem_items else "")
        + "</div></details></section>")


def _merchant_href(t) -> str:
    from .entities import href
    from .finance.categorize import merchant_key

    k = merchant_key(t.payee or t.narration)
    return href("merchant", k) if k else ""


def transaction_page(ledger: Ledger, t, csrf: str, msg: str = "", has_receipt: bool = False, chat_url: str = "",
                     cards: list | None = None) -> str:
    from .finance import categorize as C

    amount, kind = A._txn_amount(t)
    payee = clean_untrusted(t.payee, 120)
    editable = bool((t.entry.meta or {}).get("lares_id"))
    parts_ = C.split_parts(t)
    cats = C.categories(ledger)
    hidden = f'<input type=hidden name=csrf value="{E(csrf)}"><input type=hidden name=id value="{E(t.id)}">'
    out = [subnav("/finance/transactions"), f"<div class=flash role=status>{E(msg)}</div>" if msg else "",
           f"<section class='card panel'><p class=muted><a href=\"/finance/transactions?month={t.date:%Y-%m}\">"
           f"← {t.date:%B %Y}</a></p><h2 class=merchant>{E(payee)}</h2>"
           f"<p class=big>{usd(-amount if kind == 'expense' else amount, True)}</p>"
           f"<p class=muted>{t.date:%A %d %B %Y} · {E(kind)}"
           + "".join(f" · #{E(x)}" for x in sorted(t.entry.tags or ())) + "</p>"
           + "<ul class=rec>" + "".join(f"<li><span class=grow>{E(pretty(a))}</span><span>{usd(abs(v), True)}</span></li>"
                                        for a, v in parts_) + "</ul>"
           + "<p class=actions>"
           + (f'<a class="btn quiet" href="/finance/receipt/{E(t.id)}" target=_blank rel=noopener>Receipt</a>'
              if has_receipt else "")
           + ui.spark(chat_url, f"Tell me about my spending at {payee[:60]}: how often, how much, and the trend.",
                      payee[:60])
           + (f'<a class="btn quiet" href="{E(_merchant_href(t))}">Everything at this merchant</a>'
              if kind == "expense" and _merchant_href(t) else "")
           + "</p></section>"]
    if cards and kind == "expense":
        out.append(_reward_panel(ledger, cards, t))
    if not editable:
        out.append("<p class='card muted'>This entry was written by hand in the ledger; change it in Fava.</p>")
        return "".join(out)
    if kind in ("expense", "refund", "income") and parts_:
        out.append(
            f"<section class='card panel'><h2>Category</h2><form method=post action=/finance/categorize class=actions>"
            f"{hidden}<input type=hidden name=from value=detail><label class=sr for=cat1>Category</label>"
            f"<select id=cat1 name=account required>"
            f"{_cat_options(cats, [], parts_[0][0])}</select><button class=ok type=submit>Save</button></form>"
            + ("<p class=muted>Saving one category replaces the split.</p>" if len(parts_) > 1 else "") + "</section>")
        rows = parts_ + [("", Decimal(0))] * max(0, 4 - len(parts_))
        split_rows = "".join(
            f"<div class=splitrow><label class=sr for=sa{i}>Category {i + 1}</label><select id=sa{i} name=part_account>"
            f"<option value=''>—</option>{_cat_options(cats, [], a)}</select><label class=sr for=sv{i}>Amount {i + 1}"
            f"</label><input id=sv{i} type=text inputmode=decimal name=part_amount "
            f'value="{f"{abs(v):.2f}" if a else ""}" placeholder="0.00"></div>' for i, (a, v) in enumerate(rows[:8]))
        out.append(
            f"<section class='card panel'><h2>Split</h2><p class=muted>Spread this {usd(abs(amount), True)} across "
            f"categories, e.g. groceries and household from one store run. Parts must add up to the total.</p>"
            f"<form method=post action=/finance/split class=splitform>{hidden}{split_rows}"
            f"<button class=ok type=submit>Save split</button></form></section>")
    tag_text = " ".join(sorted(t.entry.tags or ()))
    out.append(
        f"<section class='card panel'><h2>Tags</h2><form method=post action=/finance/tags class=actions>{hidden}"
        f"<label class=sr for=tags>Tags</label><input id=tags type=text name=tags maxlength=200 value=\"{E(tag_text)}\" "
        "placeholder='trip-lisbon, wedding'><button class=ok type=submit>Save tags</button></form>"
        "<p class=muted>Group spending across categories, like a trip or a project. Filter by tag on Transactions."
        "</p></section>")
    return "".join(out)


def debts_page(items: list[D.Debt], today: date, csrf: str, review: int = 0, msg: str = "",
               extra: Decimal = Decimal(100)) -> str:
    t = D.totals(items)
    parts = [subnav("/finance/debts", review)]
    if msg:
        parts.append(f"<div class=flash role=status>{E(msg)}</div>")
    parts.append(f"<section class='hero nw'><div class=txt><p class=lede>You owe</p><h1><span class=greet>"
                 f"{usd(t['owed'])}</span></h1><p class=lede>" + (f"{usd(t['monthly_payments'])}/month in payments"
                 if t["monthly_payments"] else "Add each debt's monthly payment to see when it's paid off")
                 + (f" · {usd(t['interest_left'])} interest still to pay at this pace" if t["interest_left"] else "")
                 + "</p></div></section>")
    cards = []
    for d in items:
        kind = D.KINDS[d.kind][0]
        facts = [kind] if kind.lower() != d.name.strip().lower() else []
        if d.apr is not None:
            facts.append(f"{d.apr}% APR")
        if d.payment:
            facts.append(f"{usd(d.payment, True)}/month")
        if d.due_day:
            facts.append(f"due on the {ordinal(d.due_day)}")
        if d.payoff:
            plan = (f"Paid off by <b>{d.payoff:%B %Y}</b> ({d.months_left} months), "
                    f"{usd(d.interest_left or 0)} in interest at this payment.")
        else:
            plan = E(d.note.capitalize()) + "." if d.note else ""
        cards.append(
            f"<article class='card debt'><div class=row><h3>{E(d.name)}</h3><b class=big>{usd(d.owed, True)}</b></div>"
            f"<p class=muted>{E(' · '.join(facts))}</p><p>{plan}</p>"
            f"<details><summary>Update balance and details</summary>"
            f"<form method=post action=/finance/debt-update class=debtform>"
            f'<input type=hidden name=csrf value="{E(csrf)}"><input type=hidden name=account value="{E(d.account)}">'
            f'<label class=num>Owed today <input type=text inputmode=decimal name=owed required value="{d.owed:.2f}">'
            f'</label><label class=num>APR % <input type=text inputmode=decimal name=apr value="{E(str(d.apr or ""))}">'
            f'</label><label class=num>Monthly payment <input type=text inputmode=decimal name=payment '
            f'value="{E(f"{d.payment:.2f}" if d.payment else "")}"></label><label class=num>Due day <input type=number '
            f'name=due_day min=1 max=31 value="{d.due_day or ""}"></label>'
            f"<button class=ok type=submit>Save</button></form></details></article>")
    parts.append(payoff_section(items, today, extra))
    parts.append("<section class=sec><div class=sec-head><h2>Your debts</h2><span>Credit cards and loans in your "
                 "ledger</span></div>" + ("".join(cards) or "<p class='card muted'>No debts recorded.</p>") + "</section>")
    kinds = "".join(f'<option value="{k}">{E(v[0])}</option>' for k, v in D.KINDS.items())
    parts.append(
        "<section class='card panel'><h2>Record a debt</h2><p class=muted>A loan, mortgage, or money you borrowed. "
        "It's added to your ledger on this Mac; nothing leaves it.</p>"
        f"<form method=post action=/finance/debt-add class=debtform><input type=hidden name=csrf value=\"{E(csrf)}\">"
        "<label class=num>Name <input type=text name=name maxlength=40 required placeholder='Car loan'></label>"
        f"<label class=num>Kind <select name=kind>{kinds}</select></label>"
        "<label class=num>Owed now <input type=text inputmode=decimal name=owed required placeholder='12000'></label>"
        "<label class=num>APR % <input type=text inputmode=decimal name=apr placeholder='6.5'></label>"
        "<label class=num>Monthly payment <input type=text inputmode=decimal name=payment placeholder='350'></label>"
        "<label class=num>Due day <input type=number name=due_day min=1 max=31 placeholder='15'></label>"
        "<button class=ok type=submit>Add debt</button></form></section>")
    return "".join(parts)


WORDS = {"over": "over", "at_risk": "on pace to go over", "on_track": "on track", "under": "under", "unset": ""}


def _budget_row(r: BG.BudgetRow) -> str:
    carry = (f" · {usd(r.carry, sign=True)} rolled over" if r.rollover and r.carry else "")
    pct = float(r.actual / r.available * 100) if r.available > 0 else 100.0
    return (f"<div class=prog><div class=row><b>{E(pretty(r.account))}</b><span class=muted>{usd(r.actual)} of "
            f"{usd(r.available)} · {WORDS[r.status]}</span></div>{_bar(pct, r.status)}"
            + (f"<p class=muted>{usd(r.budget)} budget{carry}</p>" if carry else "") + "</div>")


def _flex_block(f: BG.Flex, compact: bool = False) -> str:
    fixed_pct = float(f.fixed_paid / f.fixed_expected * 100) if f.fixed_expected else 0.0
    if f.flexible_budget is None:
        flex_line = ("<p class=muted>Set a flexible amount on the Budgets tab.</p>")
    else:
        left = f.flexible_budget - f.flexible_spent
        flex_line = (f"<div class=prog><div class=row><b>Flexible</b><span class=muted>{usd(f.flexible_spent)} of "
                     f"{usd(f.flexible_budget)} · {WORDS[f.status]}</span></div>"
                     f"{_bar(float(f.flexible_spent / f.flexible_budget * 100) if f.flexible_budget else 100, f.status)}"
                     f"<p class=muted>{usd(left) if left >= 0 else usd(-left) + ' over'}"
                     f"{' left' if left >= 0 else ''} with {f.days_left} day{'s' if f.days_left != 1 else ''} to go"
                     + (f" (about {usd(left / max(f.days_left, 1))}/day)" if left > 0 and f.days_left else "")
                     + "</p></div>")
    out = (f"<div class=prog><div class=row><b>Fixed bills</b><span class=muted>{usd(f.fixed_paid)} of "
           f"{usd(f.fixed_expected)} paid</span></div>{_bar(fixed_pct)}</div>"
           f"<div class=prog><div class=row><b>Non-monthly</b><span class=muted>set aside "
           f"{usd(f.nonmonthly_set_aside)}/month</span></div></div>{flex_line}")
    if not compact:
        if f.fixed_items:
            out += ("<details class=grp><summary><span>Fixed bills found</span><b>"
                    f"{usd(f.fixed_expected)}</b></summary><ul>" + "".join(
                        f"<li><span>{E(clean_untrusted(m, 60))}</span><span>{usd(a, True)}</span></li>"
                        for m, a in f.fixed_items) + "</ul></details>")
        if f.nonmonthly_items:
            out += ("<details class=grp><summary><span>Yearly and quarterly</span><b>"
                    f"{usd(f.nonmonthly_set_aside)}/mo</b></summary><ul>" + "".join(
                        f"<li><span>{E(clean_untrusted(m, 60))}</span><span>{usd(a, True)}/yr</span></li>"
                        for m, a in f.nonmonthly_items) + "</ul></details>")
    return out


def budget_card(ledger: Ledger, today: date, plan: BG.Plan, subs: dict) -> str:
    if plan.mode == "flex":
        body = _flex_block(BG.flex(ledger, today, plan, subs), compact=True)
    else:
        body = "".join(_budget_row(r) for r in BG.category_budgets(ledger, today, plan))
    if not body:
        return ""
    return (f"<section class='card panel'><h2>Budgets · {'flex' if plan.mode == 'flex' else 'by category'}</h2>{body}"
            f"<p class=muted><a href=/finance/budgets>Change budgets</a></p></section>")


def budgets_page(ledger: Ledger, today: date, csrf: str, plan: BG.Plan, subs: dict, review: int = 0,
                 msg: str = "") -> str:
    from .finance import categorize as C

    parts = [subnav("/finance/budgets", review)]
    if msg:
        parts.append(f"<div class=flash role=status>{E(msg)}</div>")
    flex_val = f"{plan.flex_amount:.0f}" if plan.flex_amount else f"{BG.suggest_flex(ledger, today, subs):.0f}"
    parts.append(
        "<section class='card panel'><h2>How you budget</h2>"
        f"<form method=post action=/finance/budget-mode class=actions><input type=hidden name=csrf value=\"{E(csrf)}\">"
        "<span class=seg role=radiogroup aria-label='Budget style'>"
        f"<label><input type=radio name=mode value=category{' checked' if plan.mode == 'category' else ''}>"
        "By category</label>"
        f"<label><input type=radio name=mode value=flex{' checked' if plan.mode == 'flex' else ''}>Flex</label></span>"
        f"<label class=num>Flexible per month <input type=text inputmode=decimal name=flex_amount value=\"{E(flex_val)}\">"
        "</label><button class=ok type=submit>Save</button></form>"
        "<p class=muted>By category: a limit per category, with leftovers rolled into next month where you tick "
        "rollover. Flex: fixed bills and yearly costs are worked out from your ledger; everything else shares one "
        "flexible number" + ("" if plan.flex_amount else " (filled in with your 3-month average)") + ".</p></section>")
    if plan.mode == "flex":
        parts.append(f"<section class='card panel'><h2>{today:%B}</h2>{_flex_block(BG.flex(ledger, today, plan, subs))}"
                     "</section>")
    rows = BG.category_budgets(ledger, today, plan)
    spent = {c["category"]: Decimal(c["amount"]) for c in
             A.spending_by_category(ledger, today.replace(day=1), today + timedelta(days=1), 3)["categories"]}
    items = []
    for r in rows:
        items.append(
            f"<li class=card><form method=post action=/finance/budget-set class=budgetform>"
            f'<input type=hidden name=csrf value="{E(csrf)}"><input type=hidden name=account value="{E(r.account)}">'
            f"<input type=hidden name=has_rollover value=1><div class=grow>{_budget_row(r)}</div>"
            f'<label class=num>Monthly <input type=text inputmode=decimal name=amount value="{r.budget:.0f}"></label>'
            f"<label class=opt><input type=checkbox name=rollover value=1{' checked' if r.rollover else ''}> Rollover</label>"
            "<button class=quiet type=submit>Save</button></form></li>")
    cats = [c for c in C.categories(ledger) if c.startswith("Expenses:")]
    have = {r.account for r in rows}
    opts = "".join(f'<option value="{E(c)}">{E(pretty(c))}'
                   + (f" ({usd(spent[c])} this month)" if c in spent else "") + "</option>"
                   for c in cats if c not in have)
    parts.append(
        f"<section class=sec><div class=sec-head><h2>{'Category limits' if plan.mode == 'flex' else 'By category'}</h2>"
        f"<span>{today:%B} · day {today.day}</span></div><ul class=review>{''.join(items)}</ul>"
        "<details class=newcat><summary>Add a budget</summary><form method=post action=/finance/budget-set>"
        f'<input type=hidden name=csrf value="{E(csrf)}"><label class=sr for=bcat>Category</label>'
        f"<select id=bcat name=account required>{opts}</select><label class=sr for=bamt>Monthly amount</label>"
        "<input id=bamt type=text inputmode=decimal name=amount placeholder='Monthly amount' required>"
        "<button type=submit>Add</button></form></details></section>")
    return "".join(parts)


ALLOC_COLORS = ("var(--band)", "var(--info)", "var(--good)", "var(--accent)", "var(--muted)", "var(--danger)", "var(--line)")


def assets_page(ledger: Ledger, today: date, csrf: str, finance_dir, review: int = 0, msg: str = "") -> str:
    hidden = f'<input type=hidden name=csrf value="{E(csrf)}">'
    hold = AS.holdings(ledger, today, finance_dir)
    alloc = AS.allocation(hold)
    total = sum((h.value for h in hold), Decimal(0))
    gain = sum((h.gain for h in hold if h.gain is not None and h.commodity != "USD"), Decimal(0))
    cost = sum((h.cost for h in hold if h.cost is not None and h.commodity != "USD"), Decimal(0))
    year = AS.contributions(ledger, today.replace(month=1, day=1), today + timedelta(days=1))
    parts = [subnav("/finance/assets", review)]
    if msg:
        parts.append(f"<div class=flash role=status>{E(msg)}</div>")
    bar = "".join(f'<i style="width:{float(pct):.1f}%;background:{ALLOC_COLORS[i % len(ALLOC_COLORS)]}"></i>'
                  for i, (_, _, pct) in enumerate(alloc))
    legend = "".join(f'<span><i style="background:{ALLOC_COLORS[i % len(ALLOC_COLORS)]}"></i>{E(k)} {pct}%</span>'
                     for i, (k, _, pct) in enumerate(alloc))
    parts.append(
        f"<section class='mcard'><header><h3>Allocation <span class=muted>{usd(total)}</span></h3></header>"
        f"<p class=muted>{usd(gain, sign=True)} unrealised"
        + (f" ({(gain / cost * 100).quantize(Decimal('0.1'))}% on {usd(cost)} cost)" if cost else "")
        + f" · {usd(year, sign=True)} put in this year</p>"
        f"<div class='avd alloc' role=img aria-label=\"Allocation: {E(', '.join(f'{k} {p}%' for k, _, p in alloc))}\">{bar}</div>"
        f"<p class='avd-legend'>{legend}</p></section>")
    cls_opts = lambda cur: "".join(f'<option{" selected" if c == cur else ""}>{E(c)}</option>' for c in AS.CLASSES)  # noqa: E731
    rows = []
    for h in hold:
        if h.commodity == "USD":
            rows.append(f"<tr><td class=m>Cash<span class=muted> · {E(pretty(h.account))}</span></td><td class=a></td>"
                        f"<td class=a>{usd(h.value, True)}</td><td class=a></td><td>Cash</td></tr>")
            continue
        g = h.gain
        price = (f"{usd(h.price, True)}<span class=muted> {h.price_date:%b %d}</span>" if h.price is not None
                 else "<span class=muted>no price</span>")
        rows.append(
            f"<tr><td class=m><b>{E(h.commodity)}</b><span class=muted> · {E(clean_untrusted(h.name, 60))}</span></td>"
            f"<td class=a>{h.units.normalize():,} @ {price}</td><td class=a>{usd(h.value, True)}</td>"
            f"<td class='a {'in' if g and g > 0 else ''}'>{usd(g, True, sign=True) if g is not None else ''}</td>"
            f"<td><form method=post action=/finance/asset-class class=inline>{hidden}<input type=hidden name=commodity "
            f'value="{E(h.commodity)}"><label class=sr for="ac-{E(h.commodity)}">Asset class</label>'
            f'<select id="ac-{E(h.commodity)}" name=asset_class>{cls_opts(h.asset_class)}</select>'
            "<button class=quiet type=submit>Set</button></form></td></tr>")
    parts.append(
        "<section class=sec><div class=sec-head><h2>Asset classes</h2><span>Choose how each holding is grouped</span></div>"
        + ("<table class=txns><thead><tr><th>Holding</th><th class=a>Units</th><th class=a>Value</th><th class=a>Gain</th>"
           f"<th>Class</th></tr></thead><tbody>{''.join(rows)}</tbody></table>" if rows else
           "<p class='card muted'>No investment accounts yet (Assets:Brokerage, Investments, Retirement or Crypto).</p>")
        + "</section>")
    manual = AS.manual_assets(ledger, today)
    cards = "".join(
        f"<article class='card debt'><div class=row><h3>{E(m.name)}</h3><b class=big>{usd(m.value)}</b></div>"
        f"<p class=muted>{E(AS.KINDS[m.kind][0])}"
        + (f" · valued {m.valued_on:%b %d, %Y}" + (" · worth a fresh look" if (today - m.valued_on).days > 180 else "")
           if m.valued_on else "") + "</p>"
        f"<details><summary>Update value</summary><form method=post action=/finance/asset-value class=actions>{hidden}"
        f'<input type=hidden name=account value="{E(m.account)}"><label class=num>Worth today <input type=text '
        f'inputmode=decimal name=value required value="{m.value:.0f}"></label><button class=ok type=submit>Save</button>'
        "</form></details></article>" for m in manual)
    kinds = "".join(f'<option value="{k}">{E(v[0])}</option>' for k, v in AS.KINDS.items())
    parts.append(
        "<section class=sec><div class=sec-head><h2>Things you own</h2><span>Valued by you; nothing is looked up online"  # noqa: S608 (HTML, not SQL)
        f"</span></div>{cards}<section class='card panel' id=add><h3>Add an asset</h3>"
        f"<form method=post action=/finance/asset-add class=debtform>{hidden}"
        "<label class=num>Name <input type=text name=name maxlength=40 required placeholder='Home'></label>"
        f"<label class=num>Kind <select name=kind>{kinds}</select></label>"
        "<label class=num>Worth today <input type=text inputmode=decimal name=value required placeholder='450000'></label>"
        "<button class=ok type=submit>Add asset</button></form><p class=muted>For a home, a recent estimate from a "
        "listing site or appraisal works; update it every few months. A car loan or mortgage goes under Debts.</p>"
        "</section></section>")
    return "".join(parts)


def payoff_section(items: list[D.Debt], today: date, extra: Decimal) -> str:
    live = [d for d in items if d.owed > 0 and d.payment]
    missing = [d.name for d in items if d.owed > 0 and not d.payment]
    if len(live) < 1:
        return ""
    res = D.compare(items, extra, today)
    labels = {"avalanche": ("Avalanche", "highest rate first: least interest"),
              "snowball": ("Snowball", "smallest balance first: quickest wins"),
              "minimums": ("Minimums only", "no extra, for comparison")}
    rows = []
    for how in ("avalanche", "snowball", "minimums"):
        r = res[how]
        when = f"{r.debt_free:%b %Y}" if r.debt_free else "not within 50 years"
        order = " → ".join(f"{E(n)} ({m} mo)" for n, m in r.order)
        rows.append(f"<tr><td class=m><b>{labels[how][0]}</b><span class=muted> · {labels[how][1]}</span>"
                    f"<br><span class=muted>{order}</span></td><td class=a>{when}</td>"
                    f"<td class=a>{usd(r.interest)}</td></tr>")
    a, b = res["avalanche"], res["snowball"]
    saving = b.interest - a.interest
    verdict = (f"Avalanche saves {usd(saving)} in interest over snowball." if saving > 0 else
               "Both orders cost the same here; snowball clears a debt sooner, which some people find motivating.")
    m = res["minimums"]
    if m.months and a.months:
        verdict += f" Adding {usd(extra)}/month gets you debt-free {m.months - a.months} months sooner than minimums."
    return (
        "<section class=sec><div class=sec-head><h2>Pay off faster</h2><span>Worked out month by month at each APR"
        "</span></div><form method=get action=/finance/debts class=filters><label class=num>Extra each month "
        f'<input type=text inputmode=decimal name=extra value="{extra:.0f}"></label><button type=submit>Compare</button>'
        f"</form><table class=txns><thead><tr><th>Plan</th><th class=a>Debt-free</th><th class=a>Interest</th></tr></thead>"
        f"<tbody>{''.join(rows)}</tbody></table><p class=muted>{E(verdict)}"
        + (f" Not included until they have a monthly payment: {E(', '.join(missing))}." if missing else "")
        + " A projection from the numbers you entered, not advice.</p></section>")


SANKEY_TOP = 8


def _sankey(rep) -> str:
    """Money flow: income sources on the left, where it went on the right (top categories, other, saved)."""
    income = list(rep.income.items())
    total_in = rep.total_income
    outs = list(rep.spending.items())
    if len(outs) > SANKEY_TOP:
        rest = sum((v for _, v in outs[SANKEY_TOP - 1:]), Decimal(0))
        outs = outs[:SANKEY_TOP - 1] + [("Other", rest)]
    saved = rep.saved
    if saved > 0:
        outs.append(("Saved", saved))
    elif saved < 0:
        income.append(("From savings", -saved))
    left_total = sum((v for _, v in income), Decimal(0))
    right_total = sum((v for _, v in outs), Decimal(0))
    if not left_total or not right_total or not total_in and not rep.spending:
        return ""
    w, h, node_w, gap = 640, 300, 12, 6
    lx, rx = 150, w - 150 - node_w

    def stack(items, total):
        usable = h - gap * (len(items) - 1)
        y, out = 0.0, []
        for name, v in items:
            hh = max(2.0, float(v / total) * usable)
            out.append((name, v, y, hh))
            y += hh + gap
        return out

    L, R = stack(income, left_total), stack(outs, right_total)
    paths, l_off, r_off = [], [0.0] * len(L), [0.0] * len(R)
    for i, (ln, lv, ly, _) in enumerate(L):
        for j, (rn, rv, ry, _) in enumerate(R):
            share = float(lv / left_total) * float(rv / right_total)
            th_l, th_r = share * (h - gap * (len(L) - 1)), share * (h - gap * (len(R) - 1))
            y0, y1 = ly + l_off[i], ry + r_off[j]
            l_off[i] += th_l
            r_off[j] += th_r
            if th_l < 0.3:
                continue
            x0, x1, mid = lx + node_w, rx, (lx + node_w + rx) / 2
            cls = "saved" if rn == "Saved" else ("over" if ln == "From savings" else "flow")
            paths.append(
                f'<path class="{cls}" d="M{x0},{y0:.1f} C{mid},{y0:.1f} {mid},{y1:.1f} {x1},{y1:.1f} '
                f'L{x1},{y1 + th_r:.1f} C{mid},{y1 + th_r:.1f} {mid},{y0 + th_l:.1f} {x0},{y0 + th_l:.1f} Z">'
                f"<title>{E(ln)} → {E(rn)}: {usd(Decimal(share) * right_total)}</title></path>")
    def spread(items, step=16.0):
        """Label positions at each node's middle, pushed apart so small categories don't overlap."""
        ys = [y + hh / 2 for _, _, y, hh in items]
        for k in range(1, len(ys)):
            ys[k] = max(ys[k], ys[k - 1] + step)
        over = ys[-1] - (h - 6) if ys else 0
        if over > 0:
            ys[-1] -= over
            for k in range(len(ys) - 2, -1, -1):
                ys[k] = min(ys[k], ys[k + 1] - step)
        return ys

    nodes, labels = [], []
    ly_, ry_ = spread(L), spread(R)
    for (name, v, y, hh), ty in zip(L, ly_, strict=True):
        nodes.append(f'<rect class=in x="{lx}" y="{y:.1f}" width="{node_w}" height="{hh:.1f}" rx=2></rect>')
        labels.append(f'<text x="{lx - 8}" y="{ty:.1f}" text-anchor=end dominant-baseline=middle>'
                      f"{E(pretty(name) if ':' in name else name)} <tspan class=v>{usd(v)}</tspan></text>")
    for (name, v, y, hh), ty in zip(R, ry_, strict=True):
        nodes.append(f'<rect class="{"saved" if name == "Saved" else "out"}" x="{rx}" y="{y:.1f}" width="{node_w}" '
                     f'height="{hh:.1f}" rx=2></rect>')
        labels.append(f'<text x="{rx + node_w + 8}" y="{ty:.1f}" dominant-baseline=middle>'
                      f"{E(pretty(name) if ':' in name else name)} <tspan class=v>{usd(v)}</tspan></text>")
    aria = (f"Money flow: {usd(total_in)} in from {len(rep.income)} source(s); "
            + ", ".join(f"{pretty(n) if ':' in n else n} {usd(v)}" for n, v, _, _ in R))
    return (f'<figure class=sankey><svg viewBox="0 0 {w} {h}" width="{w}" role=img aria-label="{E(aria)}">'
            f'{"".join(paths)}{"".join(nodes)}{"".join(labels)}</svg>'
            + _flow_list(L, R) + "</figure>")


def _flow_list(L, R) -> str:
    """The same money flow as two short lists, shown instead of the chart on narrow screens."""
    def side(title, items):
        rows = "".join(f"<li><span>{E(pretty(n) if ':' in n else n)}</span><b>{usd(v)}</b></li>" for n, v, _, _ in items)
        return f"<div><h4>{title}</h4><ul>{rows}</ul></div>"
    return f"<div class=flowlist>{side('Money in', L)}{side('Where it went', R)}</div>"


def _month_bars(months) -> str:
    if not months:
        return ""
    hi = max([max(i, s) for _, i, s in months] + [Decimal(1)])
    w, h = 600, 120
    slot = w / len(months)
    bw = max(3.0, slot * 0.34)
    out = []
    for k, (m, inc, sp) in enumerate(months):
        x = k * slot + slot / 2
        for cls, v, dx in (("in", inc, -bw - 1), ("out", sp, 1)):
            bh = max(1.5, float(v / hi) * h) if v > 0 else 0
            out.append(f'<rect class={cls} x="{x + dx:.1f}" y="{h - bh:.1f}" width="{bw:.1f}" height="{bh:.1f}" rx=2>'
                       f"<title>{m:%b %Y} {'income' if cls == 'in' else 'spending'}: {usd(v)}</title></rect>")
    first, last = months[0][0], months[-1][0]
    return (f'<figure class="nwchart months"><svg viewBox="0 0 {w} {h}" preserveAspectRatio="none" role=img '
            f'aria-label="Income and spending by month, {first:%b %Y} to {last:%b %Y}">{"".join(out)}</svg>'
            f"<figcaption><span>{first:%b %Y}</span><span class=key><i class=in></i>In <i class=out></i>Out</span>"
            f"<span>{last:%b %Y}</span></figcaption></figure>")


def _range_q(rep, **extra) -> str:
    q = {"start": rep.start.isoformat(), "end": (rep.end - timedelta(days=1)).isoformat()}
    if rep.tag:
        q["tag"] = rep.tag
    q.update({k: v for k, v in extra.items() if v})
    return "/finance/reports?" + urlencode(q)


def reports_page(ledger: Ledger, rep, today: date, preset: str, review: int = 0, tags: list[str] | None = None) -> str:
    from .finance import reports as RP

    base = {k: v for k, v in (("tag", rep.tag), ("within", rep.within)) if v}
    chips = "".join(
        f'<a href="/finance/reports?{E(urlencode({"preset": k, **base}))}"'
        f'{" aria-current=page" if k == preset else ""}>{E(v)}</a>' for k, v in RP.PRESETS.items())
    tag_opts = "".join(f'<option value="{E(t)}"{" selected" if t == rep.tag else ""}>#{E(t)}</option>' for t in tags or [])
    form = (
        "<form method=get action=/finance/reports class=filters>"
        f'<label class=num>From <input type=date name=start value="{rep.start.isoformat()}" required></label>'
        f'<label class=num>To <input type=date name=end value="{(rep.end - timedelta(days=1)).isoformat()}" required></label>'
        + (f"<label class=num>Tag <select name=tag><option value=''>All</option>{tag_opts}</select></label>" if tags else "")
        + (f'<input type=hidden name=within value="{E(rep.within)}">' if rep.within else "")
        + "<button type=submit>Show</button></form>")
    span = f"{rep.start:%b %d, %Y} – {rep.end - timedelta(days=1):%b %d, %Y}"
    rate = (rep.saved / rep.total_income * 100).quantize(Decimal("1")) if rep.total_income > 0 else None
    parts = [subnav("/finance/reports", review),
             f"<nav class=chips aria-label='Date range'>{chips}</nav>{form}"]
    title = f"{pretty(rep.within)}" if rep.within else "Cash flow"
    parts.append(
        f"<section class='hero nw'><div class=txt><p class=lede>{E(title)} · {E(span)}"
        + (f" · #{E(rep.tag)}" if rep.tag else "") + "</p>"
        + (f"<h1><span class=greet>{usd(rep.total_spending)}</span> spent</h1>" if rep.within else
           f"<h1><span class=greet>{usd(rep.saved, sign=True)}</span> {'saved' if rep.saved >= 0 else 'more out than in'}</h1>"
           f"<p class=lede>{usd(rep.total_income)} in · {usd(rep.total_spending)} out"
           + (f" · {rate}% savings rate" if rate is not None else "") + "</p>")
        + "</div></section>")
    if rep.within:
        parts.append(f'<p class=muted><a href="{E(_range_q(rep))}">← All categories</a></p>')
    else:
        sk = _sankey(rep)
        if sk:
            parts.append(f"<section class=sec><div class=sec-head><h2>Where it went</h2><span>Hover or tap a band for the amount"
                         f"</span></div>{sk}</section>")
    if len(rep.months) > 1:
        parts.append(f"<section class=sec><div class=sec-head><h2>By month</h2></div>{_month_bars(rep.months)}</section>")
    rows = []
    total = rep.total_spending or Decimal(1)
    for cat, v in rep.spending.items():
        prev = rep.previous.get(cat, Decimal(0))
        change = ""
        if prev > 0:
            pct = ((v - prev) / prev * 100).quantize(Decimal("1"))
            change = f"<span class='{'up' if pct > 0 else 'down'}'>{'+' if pct > 0 else ''}{pct}%</span>"
        elif v > 0:
            change = "<span class=muted>new</span>"
        deeper = any(a.startswith(cat + ":") for a in ledger.open_accounts)
        link = (f'<a href="{E(_range_q(rep, within=cat))}">{E(pretty(cat))}</a>'
                if deeper and cat != rep.within else E(pretty(cat)))
        share = float(v / total * 100)
        rows.append(f"<li><span class=grow>{link}</span><span class=bar aria-hidden=true><i style='width:{share:.1f}%'>"
                    f"</i></span><span class=a>{usd(v)}</span><span class='a chg'>{change}</span></li>")
    parts.append(
        "<section class=sec><div class=sec-head><h2>By category</h2><span>Change vs the same length of time before"
        "</span></div>"
        + (f"<ul class='rec cats report'>{''.join(rows)}</ul>" if rows
           else "<p class='card muted'>No spending in this range.</p>")
        + "</section>")
    if not rep.within and rep.income:
        inc = "".join(f"<li><span class=grow>{E(pretty(k))}</span><span>{usd(v)}</span></li>" for k, v in rep.income.items())
        parts.append(f"<section class=sec><div class=sec-head><h2>Income</h2></div><ul class=rec>{inc}</ul></section>")
    return "".join(parts)


def forecast_page(fc, ret, plan, csrf: str, review: int = 0, msg: str = "") -> str:
    hidden = f'<input type=hidden name=csrf value="{E(csrf)}">'
    parts = [subnav("/finance/forecast", review)]
    if msg:
        parts.append(f"<div class=flash role=status>{E(msg)}</div>")
    low = fc.lowest
    end = fc.months[-1]
    parts.append(
        f"<section class='hero nw'><div class=txt><p class=lede>Cash in 12 months, if things go like the last three</p>"
        f"<h1><span class=greet>{usd(end.balance)}</span></h1><p class=lede>From {usd(fc.start_balance)} today · "
        f"{usd(fc.avg_income)} in and {usd(fc.avg_spending)} out a month"
        + (f" · lowest {usd(low.balance)} in {low.month:%B}" if low.balance < fc.start_balance else "")
        + "</p></div></section>")
    series = [(m.month.isoformat(), m.balance) for m in fc.months]
    rows = "".join(
        f"<tr><td class=d>{m.month:%b %Y}</td><td class='a in'>+{usd(m.income)}</td><td class=a>−{usd(m.spending)}</td>"
        f"<td class='m c'>{E(', '.join(f'{clean_untrusted(n, 30)} {usd(v)}' for n, v in m.lumps))}</td>"
        f"<td class=a><b>{usd(m.balance)}</b></td></tr>" for m in fc.months)
    parts.append(
        "<section class=sec><div class=sec-head><h2>Cash flow, next 12 months</h2><span>Bank and cash accounts</span></div>"
        f"{_chart(series)}<table class=txns><thead><tr><th>Month</th><th class=a>In</th><th class=a>Out</th>"
        f"<th class=c>Yearly bills due</th><th class=a>Cash</th></tr></thead><tbody>{rows}</tbody></table>"
        "<p class=muted>Averages of your last three full months; yearly and quarterly subscriptions land in the month "
        "they're due. A projection, not a promise.</p></section>")

    def val(x, blank):
        return "" if x == blank else f"{x:.0f}"
    form = (
        f"<form method=post action=/finance/retirement class=debtform>{hidden}"
        f'<label class=num>Your age <input type=number name=age min=18 max=79 required value="{plan.age or ""}"></label>'
        f'<label class=num>Retire at <input type=number name=retire_age min=19 max=80 required value="{plan.retire_age}">'
        "</label>"
        f'<label class=num>Invested now <input type=text inputmode=decimal name=invested value="{val(plan.invested, 0)}" '
        "placeholder='from your ledger'></label>"
        f'<label class=num>Add each month <input type=text inputmode=decimal name=monthly value="{val(plan.monthly, -1)}" '
        "placeholder='last 12 months'></label>"
        f'<label class=num>Spend a year in retirement <input type=text inputmode=decimal name=yearly_spend '
        f'value="{val(plan.yearly_spend, 0)}" placeholder="last 12 months"></label>'
        "<button class=ok type=submit>Update</button></form>")
    if ret is None:
        parts.append("<section class=sec><div class=sec-head><h2>Retirement</h2></div><section class='card panel'>"
                     "<p class=muted>Enter your age to see where your savings could be at retirement. Blank fields use "
                     f"what your ledger shows. Kept only on this Mac.</p>{form}</section></section>")
        return "".join(parts)
    rows = "".join(
        f"<tr><td class=m><b>{E(s.name)}</b><span class=muted> · {s.rate * 100:.0f}% a year after inflation</span></td>"
        f"<td class=a>{usd(Decimal(str(s.at_retirement)))}</td><td class=a>"
        + ("lasts past 95" if s.lasts_to is None else f"runs out at {s.lasts_to}") + "</td></tr>"
        for s in ret.scenarios)
    pct = round(ret.success * 100)
    parts.append(
        "<section class=sec><div class=sec-head><h2>Retirement</h2><span>In today's dollars</span></div>"
        f"<section class='card panel'><div class=row><h3>Money lasts to 95 in {pct}% of 2,000 simulated markets</h3></div>"
        f"<div class=bar aria-hidden=true><i style='width:{pct}%'></i></div>"
        f"<p class=muted>Starting from {usd(Decimal(str(ret.invested)))} invested, adding {usd(Decimal(str(ret.monthly)))}"
        f" a month for {ret.years} years, then spending {usd(Decimal(str(ret.yearly_spend)))} a year. A common rule of "
        f"thumb is 25× yearly spending: {usd(Decimal(str(ret.target)))}.</p></section>"
        f"<table class=txns><thead><tr><th>Returns</th><th class=a>At {ret.plan.retire_age}</th><th class=a>Then</th></tr>"
        f"</thead><tbody>{rows}</tbody></table>"
        "<p class=muted>Leaves out Social Security, pensions, taxes and home equity. Markets vary a lot; treat this as a "
        "way to compare choices, not as advice. A fee-only planner can check it against your full picture.</p>"
        f"<details><summary>Change the inputs</summary>{form}</details></section>")
    return "".join(parts)


def ask_link(chat_url: str, question: str, label: str = "Ask") -> str:
    """Opens Lares chat with a question filled in (after "#", so it never reaches a server log). You press Send."""
    if not chat_url:
        return ""
    return f'<a class=ask href="{E(chat_url)}#q={E(quote(question[:300]))}">{E(label)}</a>'


def receipt_form(csrf: str) -> str:
    return (
        "<section class=sec><details class=later><summary>Add a receipt</summary><div class=panel>"
        "<p class=muted>A photo or PDF is read on this Mac (Apple's text recognition), or paste an e-receipt's text. "
        "Lares finds the matching charge so you can attach it, or split it by its line items.</p>"
        "<form method=post action=/finance/receipt enctype=multipart/form-data class=splitform>"
        f'<input type=hidden name=csrf value="{E(csrf)}">'
        "<label class=num>Photo or PDF <input type=file name=file accept='image/jpeg,image/png,image/heic,application/pdf'>"
        "</label><label class=num>Or paste the text <textarea name=text rows=4 maxlength=8000></textarea></label>"
        "<button class=ok type=submit>Find the charge</button></form></div></details></section>")


def receipt_page(r, matches, token: str, csrf: str, review: int = 0) -> str:
    hidden = f'<input type=hidden name=csrf value="{E(csrf)}"><input type=hidden name=token value="{E(token)}">'
    head = (f"<section class='card panel'><p class=muted>Receipt · text from the receipt, shown as-is</p>"
            f"<h2 class=merchant>{E(r.merchant or 'Unknown store')}</h2>"
            f"<p class=big>{usd(r.total, True) if r.total is not None else 'No total found'}</p>"
            f"<p class=muted>{f'{r.when:%A %d %B %Y}' if r.when else 'No date found'}</p>"
            + ("<details><summary>Line items</summary><ul class=rec>" + "".join(
                f"<li><span class=grow>{E(n)}</span><span>{usd(v, True)}</span></li>" for n, v in r.items)
               + "</ul></details>" if r.items else "") + "</section>")
    if matches:
        cards = "".join(
            f"<li class=card><form method=post action=/finance/receipt-attach class=reviewform>{hidden}"
            f'<input type=hidden name=id value="{E(m.id)}"><div class=grow><b class=merchant>{E(m.payee)}</b>'
            f"<span class=muted>{m.when:%b %d} · {usd(m.amount, True)} · {E(m.why)}</span></div>"
            + ("<button class=ok type=submit>Attach here</button>" if token else
               "<button class=ok type=submit>Tag #receipt</button>")
            + f'<a class="btn quiet" href="/finance/t/{E(m.id)}">Open to split</a></form></li>' for m in matches)
        body = (f"<section class=sec><div class=sec-head><h2>Likely matches</h2><span>Best first</span></div>"
                f"<ul class=review>{cards}</ul></section>")
    else:
        body = ("<p class='card muted'>No charge matches yet. Bank imports can lag a few days; add the receipt again "
                "after your next import, or search Transactions by name.</p>")
    return subnav("/finance/transactions", review) + head + body


RULE_ROWS = 4


def _card_form(csrf: str, cats: list[str], accounts: list[str], card=None) -> str:
    from .finance import rewards as RW

    c = card or RW.Card("")
    rules = list(c.rules) + [RW.Rule([], 0)] * max(0, RULE_ROWS - len(c.rules))
    acct_opts = "<option value=''>Not in my ledger yet</option>" + "".join(
        f'<option value="{E(a)}"{" selected" if a == c.account else ""}>{E(pretty(a))}</option>' for a in accounts)
    uid = E(re.sub(r"\W", "", c.name) or "new")
    rows = []
    for i, r in enumerate(rules[:RULE_ROWS]):
        opts = "".join(f'<option value="{E(x)}"{" selected" if x in r.categories else ""}>{E(pretty(x))}</option>'
                       for x in cats)
        per = "".join(f'<option{" selected" if p == r.period else ""}>{p}</option>' for p in RW.PERIODS)
        rows.append(
            f"<fieldset class=rule><legend>Bonus {i + 1}</legend>"
            f"<label class=num>Categories <select name=r{i}_cats multiple size=4>{opts}</select></label>"
            f'<label class=num>Rate <input type=text inputmode=decimal name=r{i}_rate value="{r.rate or ""}" '
            "placeholder='3'></label>"
            f'<label class=num>Cap (spend) <input type=text inputmode=decimal name=r{i}_cap value="{r.cap or ""}" '
            f"placeholder='none'></label><label class=num>per <select name=r{i}_period>{per}</select></label></fieldset>")
    return (
        f"<form method=post action=/finance/card-save class=cardform>"
        f'<input type=hidden name=csrf value="{E(csrf)}"><input type=hidden name=old_name value="{E(c.name)}">'
        f'<label class=num>Name <input type=text name=name maxlength=40 required value="{E(c.name)}" '
        "placeholder='Everyday Cash'></label>"
        f"<label class=num>Account <select name=account id=acct-{uid}>{acct_opts}</select></label>"
        f'<label class=num>Base rate % <input type=text inputmode=decimal name=base required value="{c.base:g}"></label>'
        f'<label class=num>Point value (¢) <input type=text inputmode=decimal name=cpp value="{c.cpp:g}"></label>'
        f'<label class=num>Annual fee <input type=text inputmode=decimal name=fee value="{c.fee:g}"></label>'
        f"<div class=rules-grid>{''.join(rows)}</div>"
        "<p class=muted>Rates are per dollar: 3 means 3% back, or 3 points a dollar worth the point value each. "
        "Pick your own categories for each bonus (hold ⌘ or Ctrl for several).</p>"
        "<button class=ok type=submit>Save card</button></form>")


def cards_page(ledger: Ledger, s, cards, fees, bank_extra, csrf: str, review: int = 0, msg: str = "") -> str:
    cats = [c for c in C.categories(ledger) if c.startswith("Expenses:")]
    accounts = sorted(a for a in ledger.open_accounts if a.startswith("Liabilities:")
                      and not any(b.startswith(a + ":") for b in ledger.open_accounts))
    parts = [subnav("/finance/cards", review)]
    if msg:
        parts.append(f"<div class=flash role=status>{E(msg)}</div>")
    if not cards:
        parts.append(
            "<section class='hero nw'><div class=txt><p class=lede>Card rewards</p><h1><span class=greet>Add your cards"
            "</span></h1><p class=lede>Tell Lares each card's rates once. It works out what you earned, which card to "
            "use for what, and flags charges that would have earned more on another card.</p></div></section>"
            f"<section class='card panel'><h2>Add a card</h2>{_card_form(csrf, cats, accounts)}</section>")
        return "".join(parts)
    rate = (s.earned / sum((c.spend for c in s.cards), Decimal(0)) * 100) if any(c.spend for c in s.cards) else Decimal(0)
    parts.append(
        f"<section class='hero nw'><div class=txt><p class=lede>Rewards earned · {s.start:%b %d} – "
        f"{s.end - timedelta(days=1):%b %d, %Y}</p><h1><span class=greet>{usd(s.earned, True)}</span></h1>"
        f"<p class=lede>{rate:.2f}% back on card spending"
        + (f" · {usd(s.missed, True)} more with the right card each time"
           + (" (before annual fees)" if any(c.fee for c in cards) else "") if s.missed > 0
           else " · you used the best card")
        + "</p></div></section>")
    best_rows = "".join(
        f"<tr><td class=m>{E(pretty(cat))}</td><td class=a>{usd(sp)}</td><td><b>{E(card)}</b></td>"
        f"<td class=a>{v:g}%</td></tr>" for cat, sp, card, v in s.best_by_category[:12])
    parts.append(
        "<section class=sec><div class=sec-head><h2>Which card for what</h2><span>Your categories, by what you spend"
        "</span></div><table class=txns><thead><tr><th>Category</th><th class=a>Spent</th><th>Use</th>"
        f"<th class=a>Back</th></tr></thead><tbody>{best_rows}</tbody></table>"
        "<p class=muted>Bonus caps aside: once a capped bonus is used up, the base rate applies.</p></section>")
    if s.missed_by_category:
        miss = "".join(f"<li><span class=grow>{E(pretty(cat))} <span class=muted>→ use {E(card)}</span></span>"
                       f"<span>{usd(v, True)}</span></li>" for cat, v, card in s.missed_by_category[:8])
        parts.append("<section class=sec><div class=sec-head><h2>Left on the table</h2><span>Paid with a card that "
                     f"earns less</span></div><ul class=rec>{miss}</ul></section>")
    if bank_extra > 0:
        parts.append(f"<p class='card muted'>Spending paid straight from your bank account (rent and taxes aside) "
                     f"could have earned about {usd(bank_extra, True)} on your best cards, if you pay the card off "
                     "in full each month.</p>")
    fee_by = {f.card: f for f in fees}
    cards_html = []
    for cs in s.cards:
        c = cs.card
        f = fee_by.get(c.name)
        fee_line = (f"<p class=muted>Annual fee {usd(f.fee)} · its bonuses add about {usd(f.extra)} a year over your "
                    f"other cards: {'worth it' if f.worth_it else 'not covering the fee at your current spending'}</p>"
                    if f else "")
        bonuses = "; ".join(f"{r.rate:g}% on {', '.join(pretty(x) for x in r.categories)}"
                            + (f" (first {usd(Decimal(str(r.cap)))} a {r.period})" if r.cap else "") for r in c.rules)
        cards_html.append(
            f"<article class='card debt'><div class=row><h3>{E(c.name)}</h3><b class=big>{usd(cs.earned, True)}</b></div>"
            f"<p class=muted>{E(pretty(c.account)) if c.account else 'Not linked to an account'} · {c.base:g}% base"
            + (f" · points worth {c.cpp:g}¢" if c.cpp != 1 else "")
            + (f" · {usd(cs.spend)} spent, {cs.effective:.2f}% back" if cs.spend else "") + "</p>"
            + (f"<p class=muted>{E(bonuses)}</p>" if bonuses else "") + fee_line
            + f"<details><summary>Edit</summary>{_card_form(csrf, cats, accounts, c)}"
            f"<form method=post action=/finance/card-remove class=actions><input type=hidden name=csrf value=\"{E(csrf)}\">"
            f'<input type=hidden name=name value="{E(c.name)}"><button class=quiet type=submit>Remove card</button>'
            "</form></details></article>")
    parts.append("<section class=sec><div class=sec-head><h2>Your cards</h2><span>Estimates from your rules; your "
                 f"statement is the source of truth</span></div>{''.join(cards_html)}"
                 f"<details class=later><summary>Add a card</summary><div class=panel>{_card_form(csrf, cats, accounts)}"
                 "</div></details></section>")
    return "".join(parts)


def _reward_panel(ledger: Ledger, cards, t) -> str:
    from .finance import rewards as RW

    rows = RW.for_transaction(ledger, cards, t)
    if rows:
        got = sum((e.reward for e in rows), Decimal(0))
        best = max(rows, key=lambda e: e.missed)
        line = f"{E(rows[0].card)} earned {usd(got, True)} ({rows[0].rate:g}% back)."
        if best.missed >= Decimal("0.01"):
            line += f" {E(best.best_card)} would have earned {usd(got + sum((e.missed for e in rows), Decimal(0)), True)}" \
                    f" ({best.best_rate:g}%)."
        else:
            line += " That's your best card for this."
    else:
        card, val = RW.best_for_txn(ledger, cards, t)
        if card is None:
            return ""
        amount, _ = A._txn_amount(t)
        line = (f"Paid from a bank account. {E(card.name)} would have earned about "
                f"{usd(amount * Decimal(str(val)) / 100, True)} ({val:g}% back).")
    return f"<section class='card panel'><h2>Card rewards</h2><p>{line}</p><p class=muted>Estimated from your card " \
           "rules on the Cards tab.</p></section>"
