"""Money, laid out like a personal-finance app: a sidebar of sections, a dashboard of cards you choose and order,
accounts grouped by type with sparklines, cash flow by month, quarter or year, reports drawn as a pie, bars,
treemap or trend, a budget table, recurring bills and income by month, and goals.

HTML and inline SVG only; the one script on these pages is /static/nwchart.js for the net worth chart. Every number
comes from tested code in lares.finance. Merchant names are untrusted bank text, cleaned there and escaped here.
"""

from __future__ import annotations

import html
import json
import math
from datetime import date, timedelta
from decimal import Decimal
from urllib.parse import urlencode

from .finance import analytics as A
from .finance import budgets as BG
from .finance import categorize as C
from .finance import debts as D
from .finance import history as H
from .finance import views as V
from .finance.ledger import Ledger
from .finance_page import _parts, _short, _ticks, ask_link, line_chart, pretty, usd
from .textsafe import clean_untrusted

E = html.escape
ZERO = Decimal(0)
MARK = "<!--/mnav-->"
ASK = "<!--ask-->"

# 24px stroke icons for the sidebar.
_I = {
    "home": "M3 11l9-7 9 7v9a1 1 0 0 1-1 1h-5v-6H9v6H4a1 1 0 0 1-1-1z",
    "inbox": "M4 4h16v10h-5l-1.5 3h-3L9 14H4zM4 14v6h16v-6",
    "spark": "M12 3v4M12 17v4M3 12h4M17 12h4M6 6l2.5 2.5M15.5 15.5L18 18M6 18l2.5-2.5M15.5 8.5L18 6",
    "layers": "M12 3l9 5-9 5-9-5 9-5zM3 13l9 5 9-5M3 17.5l9 5 9-5",
    "card": "M3 6h18a1 1 0 0 1 1 1v10a1 1 0 0 1-1 1H3a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1zM2 10h20",
    "bars": "M5 20V10M10 20V4M15 20v-7M20 20v-4",
    "pie": "M12 3a9 9 0 1 0 9 9h-9zM15 3.5A8 8 0 0 1 20.5 9H15z",
    "map": "M9 4L3 6v14l6-2 6 2 6-2V4l-6 2-6-2zM9 4v14M15 6v14",
    "repeat": "M17 2l4 4-4 4M3 11V9a3 3 0 0 1 3-3h15M7 22l-4-4 4-4M21 13v2a3 3 0 0 1-3 3H3",
    "target": "M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18zM12 16a4 4 0 1 0 0-8 4 4 0 0 0 0 8zM12 12h.01",
    "trend": "M3 17l6-6 4 4 8-8M15 7h6v6",
    "debt": "M12 2v20M17 6H9.5a3.5 3.5 0 0 0 0 7h5a3.5 3.5 0 0 1 0 7H6",
    "split": "M16 3h5v5M8 3H3v5M21 3l-7 7M3 3l7 7M12 14v7",
    "compass": "M12 21a9 9 0 1 0 0-18 9 9 0 0 0 0 18zM15.5 8.5l-2 5-5 2 2-5z",
    "download": "M12 3v12M7 10l5 5 5-5M4 21h16",
    "sliders": "M4 6h10M18 6h2M4 12h4M12 12h8M4 18h12M20 18h0M14 4v4M8 10v4M16 16v4",
}


def svg_icon(name: str, size: int = 18) -> str:
    return (f'<svg class=ic width={size} height={size} viewBox="0 0 24 24" fill=none stroke=currentColor '
            f'stroke-width=1.8 stroke-linecap=round stroke-linejoin=round aria-hidden=true><path d="{_I[name]}"/></svg>')


SECTIONS = (
    ("/finance", "Dashboard", "home"),
    ("/finance/accounts", "Accounts", "layers"),
    ("/finance/transactions", "Transactions", "card"),
    ("/finance/review", "Review", "inbox"),
    ("/finance/cashflow", "Cash flow", "bars"),
    ("/finance/reports", "Reports", "pie"),
    ("/finance/budgets", "Budget", "map"),
    ("/finance/recurring", "Recurring", "repeat"),
    ("/finance/goals", "Goals", "target"),
    ("/finance/assets", "Investments", "trend"),
    ("/finance/debts", "Debts", "debt"),
    ("/finance/cards", "Cards", "card"),
    ("/finance/splits", "Splits", "split"),
    ("/finance/forecast", "Forecasting", "compass"),
    ("/finance/setup", "Set up", "spark"),
)


def sidebar(active: str, review: int = 0) -> str:
    """The Money sections: a sidebar on a wide screen, a scrolling row on a phone."""
    items = []
    for href, label, ic in SECTIONS:
        cur = " aria-current=page" if href == active else ""
        badge = f" <span class=count>{review}</span>" if href == "/finance/review" and review else ""
        items.append(f'<a href="{href}"{cur}>{svg_icon(ic)}<span>{label}</span>{badge}</a>')
    return f'<nav class=moneynav aria-label=Money>{"".join(items)}</nav>{MARK}'


def frame(body: str) -> str:
    """Moves the Money sidebar next to the page's content: <main> holds the sidebar and one content column."""
    if MARK not in body:
        return body
    i = body.find("<nav class=moneynav")
    j = body.find(MARK) + len(MARK)
    nav = body[i:j - len(MARK)]
    body = body[:i] + body[j:]
    start = body.find("<main class='prose finance")
    if start < 0:
        return body
    k = body.find(">", start) + 1
    m = body.rfind("</main>")
    inner = body[k:m].replace(ASK, "")
    return body[:k] + f"<div class=mlayout>{nav}<div class=mbody>{inner}</div></div>" + body[m:]


def head(title: str, sub: str = "", actions: str = "", tabs: str = "") -> str:
    """Page title row: title, a quiet subtitle, section tabs and actions on the right (Ask goes there)."""
    return (f"<header class=mhead><div class=mtitle><h2>{E(title)}</h2>"
            + (f"<span>{sub}</span>" if sub else "") + f"{tabs}</div>"
            f"<div class=mact>{actions}{ASK}</div></header>")


def tabs(items: list[tuple[str, str]], current: str, label: str) -> str:
    return (f"<nav class=mtabs aria-label='{E(label)}'>" + "".join(
        f'<a href="{E(h)}"{" aria-current=page" if h == current else ""}>{t}</a>' for h, t in items) + "</nav>")


def seg(items: list[tuple[str, str]], current: str, label: str) -> str:
    return (f"<nav class=seg aria-label='{E(label)}'>" + "".join(
        f'<a href="{E(h)}"{" aria-current=true" if h == current else ""}>{E(t)}</a>' for h, t in items) + "</nav>")


def card(title: str, body: str, sub: str = "", extra: str = "", cls: str = "") -> str:
    return (f"<section class='mcard {cls}'><header><h3>{title}</h3>"
            + (f"<span class=muted>{sub}</span>" if sub else "") + f"<span class=grow></span>{extra}</header>"
            f"<div class=mcbody>{body}</div></section>")


def ask_icon(chat_url: str, question: str) -> str:
    from .ui import spark

    return spark(chat_url, question, "this card")


def avatar(name: str, account: str = "") -> str:
    from .finance.logos import logo_url

    src = logo_url(account) if account else None
    if src:
        return f'<img class="av logo" src="{E(src)}" alt="" width=30 height=30 loading=lazy>'
    letter = next((ch for ch in name if ch.isalnum()), "?").upper()
    hue = sum(ord(c) for c in name) % 8
    return f'<i class="av c{hue}" aria-hidden=true>{E(letter)}</i>'


def name_of(account: str) -> str:
    parts = account.split(":")
    return pretty(":".join(parts[-2:])) if len(parts) > 2 else pretty(account)


def ago(d: date | None, today: date) -> str:
    if d is None:
        return "no activity"
    days = (today - d).days
    if days <= 0:
        return "today"
    if days == 1:
        return "yesterday"
    if days < 60:
        return f"{days} days ago"
    months = days // 30
    return f"{months} months ago" if months < 24 else f"{days // 365} years ago"


def change_text(change: Decimal, base: Decimal | None = None, words: str = "") -> str:
    trend = "up" if change > 0 else "down" if change < 0 else "flat"
    arrow = {"up": "↗", "down": "↘", "flat": ""}[trend]
    pct = ""
    if base:
        p = (change / abs(base) * 100).quantize(Decimal("0.1"))
        pct = f" ({'+' if p > 0 else ''}{p}%)"
    return (f"<span class='chg {trend}'>{arrow} {usd(abs(change), True) if change else '$0.00'}{pct}</span>"
            + (f" <span class=muted>{E(words)}</span>" if words else ""))


# ----------------------------------------------------------------------------- small charts

def spark(values: list[Decimal], cls: str = "", label: str = "", step: str = "month") -> str:
    if len(values) < 2:
        return "<span class=spark></span>"
    v = [float(x) for x in values]
    lo, hi = min(v), max(v)
    span = (hi - lo) or 1.0
    pts = " ".join(f"{i / (len(v) - 1) * 100:.1f},{28 - (x - lo) / span * 24:.1f}" for i, x in enumerate(v))
    flat = " flat" if hi == lo else ""
    vals = ",".join(f"{x:.2f}" for x in v)
    return (f'<svg class="spark{flat} {cls}" viewBox="0 0 100 30" preserveAspectRatio=none aria-hidden=true '
            f'data-vals="{vals}" data-label="{E(label)}">'
            f'<polyline points="{pts}" vector-effect=non-scaling-stroke /></svg>')


def meter(pct: float, mark: float | None = None, status: str = "") -> str:
    """A progress bar; `mark` is where "today" falls in the month (a thin line), as a percent."""
    p = max(0.0, min(100.0, pct))
    m = f'<b style="left:{max(0.0, min(100.0, mark)):.1f}%"></b>' if mark is not None else ""
    return f'<span class="meter {E(status)}" aria-hidden=true><i style="width:{p:.1f}%"></i>{m}</span>'


def trace(xs: list[str], series: list[tuple[str, str, list]], fmt: str = "usd", mid: bool = False) -> str:
    """The numbers behind a chart, for /static/charts.js to show on hover (escaped for an attribute)."""
    data = {"x": xs, "s": [{"n": n, "c": c, "v": [None if v is None else round(float(v), 2) for v in vals]}
                           for n, c, vals in series], "f": fmt, "mid": mid}
    return E(json.dumps(data, separators=(",", ":")))


def lines_chart(series: list[tuple[str, list[Decimal]]], n: int, xlabels: list[tuple[int, str]], label: str,
                height: int = 200, names: dict[str, str] | None = None, xs: list[str] | None = None) -> str:
    """Line chart with a y axis in dollars; series are (css class, values by x index from 0)."""
    vals = [float(x) for _, s in series for x in s] or [0.0]
    ticks = _ticks(min(0.0, min(vals)), max(vals) * 1.05 or 1.0)
    lo, hi = ticks[0], ticks[-1]
    w, h = 1000.0, 300.0

    def y(v: float) -> float:
        return h - (v - lo) / (hi - lo) * h

    paths = []
    for cls, s in series:
        if len(s) < 1:
            continue
        pts = [(i / max(n - 1, 1) * w, y(float(v))) for i, v in enumerate(s)]
        d = "M" + " L".join(f"{a:.1f},{b:.1f}" for a, b in pts)
        if cls == "now":
            paths.append(f'<path class="area" d="{d} L{pts[-1][0]:.1f},{h:.0f} L0,{h:.0f} Z"/>')
        paths.append(f'<path class="ln {cls}" d="{d}" vector-effect=non-scaling-stroke />')
        if cls == "now":
            paths.append(f'<circle class=end cx="{pts[-1][0]:.1f}" cy="{pts[-1][1]:.1f}" r=5 '
                         f'vector-effect=non-scaling-stroke />')
    grid = "".join(f'<line x1=0 x2={w:.0f} y1="{y(t):.1f}" y2="{y(t):.1f}"/>' for t in ticks)
    yax = "".join(f'<li style="top:{(hi - t) / (hi - lo) * 100:.2f}%">{_short(t)}</li>' for t in ticks)
    xax = "".join(f'<li style="left:{i / max(n - 1, 1) * 100:.2f}%">{E(t)}</li>' for i, t in xlabels)
    data = ""
    if names and xs:
        data = f' data-trace="{trace(xs, [(names.get(c, c), c, list(v)) for c, v in series])}"'
    return (f'<figure class="mline" role=img aria-label="{E(label)}"{data}><div class=plot style="height:{height}px">'
            f'<ul class=yax aria-hidden=true>{yax}</ul>'
            f'<svg viewBox="0 0 {w:.0f} {h:.0f}" preserveAspectRatio=none aria-hidden=true><g class=grid>{grid}</g>'
            f'{"".join(paths)}</svg></div><ol class=xax aria-hidden=true>{xax}</ol></figure>')


def pace_chart(p: dict, today: date) -> str:
    n = max(len(p["last_month"]), 28)
    labels = [(i, f"Day {i + 1}") for i in sorted({0, 7, 14, 21, n - 1}) if i < n]
    label = (f"Spending so far this month {usd(p['total'])}; by the same day last month "
             f"{usd(p['last_month_same_day'])}; all of last month {usd(p['last_month_total'])}")
    return (lines_chart([("before", p["last_month"]), ("now", p["this_month"])], n, labels, label, 190,
                        {"now": "This month", "before": "Last month"}, [f"Day {i + 1}" for i in range(n)])
            + "<p class=legend><span class=now>This month</span><span class=before>Last month</span></p>")


PALETTE = 8


def donut(rows: list[tuple[str, Decimal]], center_label: str) -> str:
    total = sum((v for _, v in rows), ZERO)
    if total <= 0:
        return ""
    c = 2 * math.pi * 70.0
    off, segs = 0.0, []
    for i, (name, v) in enumerate(rows):
        frac = float(v / total)
        segs.append(f'<circle class="sl c{i % PALETTE}" r=70 cx=90 cy=90 stroke-dasharray="{frac * c:.2f} {c:.2f}" '
                    f'stroke-dashoffset="{-off * c:.2f}"><title>{E(name)}: {usd(v, True)}</title></circle>')
        off += frac
    aria = ", ".join(f"{n} {usd(v)} ({float(v / total * 100):.1f}%)" for n, v in rows)
    return (f'<figure class=donut role=img aria-label="{E(center_label)} {usd(total, True)}: {E(aria)}">'
            f'<svg viewBox="0 0 180 180" aria-hidden=true><g transform="rotate(-90 90 90)">{"".join(segs)}</g></svg>'
            f'<figcaption><b>{usd(total, True)}</b><span>{E(center_label)}</span></figcaption></figure>')


def legend(rows: list[tuple[str, Decimal]], link=None) -> str:
    total = sum((v for _, v in rows), ZERO) or Decimal(1)
    items = []
    for i, (name, v) in enumerate(rows):
        label = E(name)
        if link and (href := link(name)):
            label = f'<a href="{E(href)}">{label}</a>'
        items.append(f"<li><i class='sw c{i % PALETTE}'></i><span>{label}<b>{usd(v, True)} "
                     f"<small>({float(v / total * 100):.1f}%)</small></b></span></li>")
    return f"<ul class=mlegend>{''.join(items)}</ul>"


def hbars(rows: list[tuple[str, Decimal]], side: str, link=None) -> str:
    """Biggest first; each row's bar is its share of the largest, with the share of the total alongside."""
    if not rows:
        return "<p class=muted>Nothing in this period.</p>"
    top = max(v for _, v in rows) or Decimal(1)
    total = sum((v for _, v in rows), ZERO) or Decimal(1)
    items = []
    for name, v in rows:
        label = E(name)
        if link and (href := link(name)):
            label = f'<a href="{E(href)}">{label}</a>'
        items.append(f'<li class={side} style="--w:{float(v / top * 100):.1f}%"><span class=nm>{label}</span>'
                     f"<span class=v>{usd(v, True)} <small>({float(v / total * 100):.1f}%)</small></span></li>")
    return f"<ul class=hbars>{''.join(items)}</ul>"


def _squarify(vals: list[float], x: float, y: float, w: float, h: float) -> list[tuple[float, float, float, float]]:
    """Squarified treemap rectangles for values sorted largest first."""
    out: list[tuple[float, float, float, float]] = []
    vals = list(vals)
    total = sum(vals) or 1.0
    scale = w * h / total
    areas = [v * scale for v in vals]

    def worst(row: list[float], side: float) -> float:
        s = sum(row)
        return max(max(side * side * r / (s * s), (s * s) / (side * side * r)) for r in row) if s and side else 1e9

    while areas:
        side = min(w, h)
        row = [areas.pop(0)]
        while areas and worst(row + [areas[0]], side) <= worst(row, side):
            row.append(areas.pop(0))
        s = sum(row)
        if w >= h:
            cw = s / h if h else 0
            yy = y
            for r in row:
                rh = r / cw if cw else 0
                out.append((x, yy, cw, rh))
                yy += rh
            x, w = x + cw, w - cw
        else:
            rh = s / w if w else 0
            xx = x
            for r in row:
                cw = r / rh if rh else 0
                out.append((xx, y, cw, rh))
                xx += cw
            y, h = y + rh, h - rh
    return out


def treemap(rows: list[tuple[str, Decimal]]) -> str:
    total = sum((v for _, v in rows), ZERO)
    if total <= 0:
        return ""
    rects = _squarify([float(v) for _, v in rows], 0, 0, 100, 100)
    cells = []
    for i, ((name, v), (x, y, w, h)) in enumerate(zip(rows, rects, strict=False)):
        small = " small" if w * h < 60 else ""
        cells.append(f'<div class="cell c{i % PALETTE}{small}" style="left:{x:.2f}%;top:{y:.2f}%;width:{w:.2f}%;'
                     f'height:{h:.2f}%" title="{E(name)}: {usd(v, True)}"><span>{E(name)}</span>'
                     f"<b>{usd(v)} · {float(v / total * 100):.1f}%</b></div>")
    return (f'<figure class=treemap role=img aria-label="{E(", ".join(f"{n} {usd(v)}" for n, v in rows))}">'
            f'{"".join(cells)}</figure>')


def stacked_months(months: list[tuple[date, list[tuple[str, Decimal]]]], names: list[str], label: str) -> str:
    """Bars per month split into the top categories (same colours as the legend)."""
    if not months:
        return ""
    hi = max([sum((v for _, v in rows), ZERO) for _, rows in months] + [Decimal(1)])
    cols = []
    for m, rows in months:
        by = dict(rows)
        segs = "".join(f'<i class="c{names.index(n) % PALETTE}" style="height:{float(by[n] / hi * 100):.2f}%" '
                       f'title="{E(n)} {m:%b %Y}: {usd(by[n], True)}"></i>' for n in names if by.get(n))
        tot = sum((v for _, v in rows), ZERO)
        cols.append(f"<li><span class=stack>{segs}</span><small>{m:%b}</small><span class=sr>{m:%B %Y}: "
                    f"{usd(tot)}</span></li>")
    return f'<figure class=trend aria-label="{E(label)}"><ol>{"".join(cols)}</ol></figure>'


def flow_bars(periods: list[V.Period], grain: str, chosen: date, base: str) -> str:
    """Cash flow: income up in green, spending down in red, a line for what was left; click a bar to pick it."""
    if not periods:
        return ""
    inc = [float(p.income) for p in periods]
    out = [float(p.spending) for p in periods]
    net = [float(p.saved) for p in periods]
    ticks = _ticks(min([0.0] + [-x for x in out] + net), max([0.0] + inc + net) or 1.0)
    lo, hi = ticks[0], ticks[-1]
    w, h = 1000.0, 300.0
    slot = w / len(periods)
    bw = slot * 0.56

    def y(v: float) -> float:
        return h - (v - lo) / (hi - lo) * h

    bars, pts = [], []
    for k, p in enumerate(periods):
        x = k * slot + (slot - bw) / 2
        cur = " cur" if p.start == chosen else ""
        href = base + urlencode({"g": grain, "p": p.start.isoformat()})
        lab = f"{V.period_label(p.start, grain)}: in {usd(p.income)}, out {usd(p.spending)}, left {usd(p.saved, sign=True)}"
        bars.append(f'<a href="{E(href)}" aria-label="{E(lab)}"><rect class="in{cur}" x="{x:.1f}" y="{y(inc[k]):.1f}" '
                    f'width="{bw:.1f}" height="{max(0.0, y(0) - y(inc[k])):.1f}" rx=3 />'
                    f'<rect class="out{cur}" x="{x:.1f}" y="{y(0):.1f}" width="{bw:.1f}" '
                    f'height="{max(0.0, y(-out[k]) - y(0)):.1f}" rx=3 /><rect class=hit x="{k * slot:.1f}" y=0 '
                    f'width="{slot:.1f}" height="{h:.0f}"/></a>')
        pts.append((k * slot + slot / 2, y(net[k])))
    line = "M" + " L".join(f"{a:.1f},{b:.1f}" for a, b in pts)
    grid = "".join(f'<line x1=0 x2={w:.0f} y1="{y(t):.1f}" y2="{y(t):.1f}"{" class=zero" if t == 0 else ""}/>'
                   for t in ticks)
    yax = "".join(f'<li style="top:{(hi - t) / (hi - lo) * 100:.2f}%">{_short(t)}</li>' for t in ticks)
    xax = "".join(f'<li style="left:{(k + .5) / len(periods) * 100:.2f}%"'
                  f'{" class=cur" if p.start == chosen else ""}>{E(V.period_label(p.start, grain, True))}</li>'
                  for k, p in enumerate(periods))
    data = trace([V.period_label(p.start, grain) for p in periods],
                 [("Income", "in", inc), ("Spending", "out", out), ("Left over", "net", net)], mid=True)
    return (f'<figure class="mline flow" data-trace="{data}"><div class=plot style="height:240px">'
            f'<ul class=yax aria-hidden=true>{yax}</ul>'
            f'<svg viewBox="0 0 {w:.0f} {h:.0f}" preserveAspectRatio=none><g class=grid>{grid}</g>{"".join(bars)}'
            f'<path class="ln net" d="{line}" vector-effect=non-scaling-stroke /></svg></div>'
            f'<ol class="xax even" aria-hidden=true>{xax}</ol>'
            "<p class=legend><span class=inc>Income</span><span class=exp>Spending</span><span class=net>Left over</span>"
            "</p></figure>")


def tiles(items: list[tuple[str, str, str]]) -> str:
    return "<dl class=tiles>" + "".join(f"<div><dd class='{c}'>{v}</dd><dt>{E(k)}</dt></div>" for k, v, c in items) + "</dl>"


# ----------------------------------------------------------------------------- net worth card

def networth_card(ledger: Ledger, today: date, period: str, chat_url: str, base: str, assets: Decimal,
                  debts: Decimal, compact: bool = False) -> str:
    period = period if period in H.PERIODS else "1m"
    start = H.period_start(period, today, H.first_date(ledger, today))
    points = H.series(ledger, start, today)
    ex = H.explain_change(ledger, start, today)
    change = Decimal(ex["change"])
    when = f"since {start:%b %-d}" if period == "all" else H.PERIODS[period].lower() + " change"
    picker = "".join(f'<a href="{base}period={k}"{" aria-current=true" if k == period else ""}>'
                     f'{"YTD" if k == "ytd" else "All" if k == "all" else k.upper()}</a>' for k in H.PERIODS)
    explain = ask_link(chat_url, f"Explain why my net worth changed from {start:%b %-d, %Y} to {today:%b %-d, %Y}.",
                       "Explain this change")
    net = assets - debts
    pct = Decimal(ex["change_pct"]) if ex["change_pct"] else None
    return (f"<section class='card nwcard{' compact' if compact else ''}'><div class=nwhead><div class=nwfig>"
            f"<p class=lede>Net worth</p><p class=nwbig>{usd(net, True)}</p>"
            f"<p class='nwchg'>{change_text(change, None)}"
            + (f"<span class='chg {'up' if change > 0 else 'down'}'>({'+' if pct > 0 else ''}{pct:.1f}%)</span>" if pct else "")
            + f" <span>{E(when)}</span></p></div>"
            f"<nav class=seg aria-label='Period'>{picker}</nav></div>"
            f"{line_chart(points, chat_url)}"
            + (f"<div class=nwfoot>{explain}</div>" if compact else f"<div class=nwfoot>{_parts(ex)}{explain}</div>")
            + '<script src="/static/nwchart.js" defer></script></section>')


# ----------------------------------------------------------------------------- dashboard

def dashboard_page(ledger: Ledger, today: date, csrf: str, review: int, widgets: list[str], ov, debts: list[D.Debt],
                   subs: dict, plan: BG.Plan, period: str, chat_url: str, holdings=None) -> str:
    cards: dict[str, str] = {}
    hidden = f'<input type=hidden name=csrf value="{E(csrf)}">'

    if review:
        cards["review"] = (f"<p class='mcard review-cta'><b>{review} transaction{'s need' if review != 1 else ' needs'} "
                           "a category.</b> <a class='btn primary' href='/finance/transactions?view=review'>Review</a></p>")

    p = V.spending_pace(ledger, today)
    diff = p["total"] - p["last_month_same_day"]
    cards["spending"] = card(
        f"Spending <span class=muted>{usd(p['total'], True)} this month</span>",
        pace_chart(p, today) + f"<p class=muted>{usd(abs(diff), True)} {'more' if diff > 0 else 'less'} than by this day "
        f"last month ({usd(p['last_month_same_day'], True)}).</p>",
        extra=ask_icon(chat_url, "How is my spending this month compared with last month, and what's driving it?"))

    cards["networth"] = networth_card(ledger, today, period, chat_url, "/finance?", ov.assets, ov.debts, compact=True)

    month_mark = today.day / ((A.add_months(today.replace(day=1), 1) - today.replace(day=1)).days) * 100
    if plan.mode == "flex":
        f = BG.flex(ledger, today, plan, subs)
        rows = [("Fixed", f.fixed_paid, f.fixed_expected), ("Non-monthly", f.nonmonthly_paid, f.nonmonthly_set_aside)]
        if f.flexible_budget is not None:
            rows.insert(1, ("Flexible", f.flexible_spent, f.flexible_budget))
    else:
        rows = [(pretty(r.account), r.actual, r.available) for r in BG.category_budgets(ledger, today, plan)[:4]]
    budget_rows = "".join(
        f"<div class=brow><div class=row><b>{E(n)}</b><span class=muted>{usd(planned)} planned</span></div>"
        f"{meter(float(spent / planned * 100) if planned else 0, month_mark, 'over' if spent > planned else '')}"
        f"<div class=row><span>{usd(spent)} spent</span><span class='{'neg' if spent > planned else 'pos'}'>"
        f"{usd(abs(planned - spent))} {'over' if spent > planned else 'remaining'}</span></div></div>"
        for n, spent, planned in rows)
    cards["budget"] = card(f"Budget <span class=muted>{today:%B %Y}</span>",
                           budget_rows or "<p class=muted>No budgets yet. <a href=/finance/budgets>Set one</a>.</p>",
                           extra=ask_icon(chat_url, "Am I on track with my budget this month?"))

    recent = []
    for t in reversed(ledger.transactions):
        if t.date > today:
            continue
        amount, kind = A._txn_amount(t)
        if kind == "transfer" and len(recent) > 0 and not C.needs_review(t):
            pass
        payee = clean_untrusted(t.payee, 60)
        cls = "in" if kind in ("income", "refund") else ""
        recent.append(f"<li><a href='/finance/t/{E(t.id)}'>{avatar(payee)}<span class=nm>{E(payee)}</span>"
                      f"<span class=cat>{E(pretty(C.category_of(t)))}</span><span class='amt {cls}'>"
                      f"{'+' if cls else ''}{usd(abs(amount), True)}</span></a></li>")
        if len(recent) >= 6:
            break
    cards["transactions"] = card("Transactions <span class=muted>Most recent</span>",
                                 f"<ul class=tlist>{''.join(recent)}</ul>" if recent else "<p class=muted>None yet.</p>",
                                 extra="<a class=more href=/finance/transactions>All</a>")

    soon = [s for s in subs.get("subscriptions", []) if s["status"] == "active" and s.get("next_expected")
            and today <= date.fromisoformat(s["next_expected"]) <= today + timedelta(days=30)]
    soon.sort(key=lambda s: s["next_expected"])
    due = sum((Decimal(s["amount"] or 0) for s in soon), ZERO)
    rec = "".join(f"<li>{avatar(s['merchant'])}<span class=nm>{E(clean_untrusted(s['merchant'], 60))}"
                  f"<small>{E(s['cadence'].capitalize())}</small></span><span class=amt>{usd(s['amount'] or 0, True)}"
                  f"<small>{date.fromisoformat(s['next_expected']):%b %-d}</small></span></li>" for s in soon[:4])
    more = f"<p><a href=/finance/recurring>+{len(soon) - 4} more in the next 30 days</a></p>" if len(soon) > 4 else ""
    cards["recurring"] = card(f"Recurring <span class=muted>{usd(due, True)} due in next 30 days</span>",
                              (f"<ul class=tlist>{rec}</ul>{more}" if rec else "<p class=muted>Nothing due in the next "
                               "30 days.</p>"), extra="<a class=more href=/finance/recurring>All</a>")

    cf = V.cash_flow(ledger, today, "month", 6)
    cur = cf[-1]
    cards["cashflow"] = card(
        f"Cash flow <span class=muted>{today:%B}</span>",
        tiles([("Income", usd(cur.income), "pos"), ("Spending", usd(cur.spending), "neg"),
               ("Left over", usd(cur.saved, sign=True), ""),
               ("Savings rate", f"{cur.rate}%" if cur.rate is not None else "—", "")])
        + flow_bars(cf, "month", cur.start, "/finance/cashflow?"),
        extra="<a class=more href=/finance/cashflow>Details</a>")

    groups = V.accounts(ledger, today)
    acc = "".join(f"<li><span class=nm>{E(g.name)}</span><span class=amt>{usd(g.total if not g.liability else -g.total)}"
                  f"<small>{change_text(g.change if not g.liability else -g.change)}</small></span></li>" for g in groups)
    cards["accounts"] = card("Accounts", f"<ul class=tlist>{acc}</ul>",
                             extra="<a class=more href=/finance/accounts>All</a>")

    if holdings:
        total = sum((h.value for h in holdings), ZERO)
        gain = sum((h.gain for h in holdings if h.gain is not None and h.commodity != "USD"), ZERO)
        top = sorted((h for h in holdings if h.commodity != "USD"), key=lambda h: -h.value)[:4]
        rows_ = "".join(f"<li><b class=tick>{E(h.commodity)}</b><span class=nm>{E(clean_untrusted(h.name, 40))}</span>"
                        f"<span class=amt>{usd(h.value)}<small>{change_text(h.gain) if h.gain is not None else ''}</small>"
                        "</span></li>" for h in top)
        cards["investments"] = card(f"{usd(total)} investments <span class=muted>{change_text(gain)} unrealised</span>",
                                    f"<ul class=tlist>{rows_}</ul>", extra="<a class=more href=/finance/assets>All</a>")

    goals = A.goal_progress(ledger, today)["goals"]
    if goals:
        cards["goals"] = card("Goals", "".join(
            f"<div class=brow><div class=row><b>{E(g['name'])}</b><span class=muted>{usd(g['current'])} of "
            f"{usd(g['target'])}</span></div>{meter(float(g['pct_complete'] or 0))}</div>" for g in goals[:4]),
            extra="<a class=more href=/finance/goals>All</a>")
    if debts:
        t = D.totals(debts)
        cards["debts"] = card(f"Debts <span class=muted>{usd(t['owed'])} owed</span>",
                              f"<p class=muted>{len(debts)} account{'s' if len(debts) != 1 else ''} · "
                              f"{usd(t['monthly_payments'])}/month in payments</p>",
                              extra="<a class=more href=/finance/debts>Payoff plan</a>")

    order = [w for w in widgets if w in cards]
    boxes = "".join(f"<label class=opt><input type=checkbox name=w value={k}{' checked' if k in widgets else ''}> "
                    f"<span>{E(lbl)}</span><input class=ord type=number name=o_{k} min=1 max=20 "
                    f"value={widgets.index(k) + 1 if k in widgets else len(widgets) + 1} aria-label='Position of {E(lbl)}'>"
                    "</label>" for k, lbl in V.WIDGETS.items())
    customize = ("<details class=customize><summary class='btn quiet'>" + svg_icon("sliders", 16) + "Customize</summary>"
                 f"<form method=post action=/finance/dashboard class=dashform>{hidden}<p class=muted>Tick the cards to show "
                 f"and number them in the order you want.</p><div class=boxes>{boxes}</div>"
                 "<button class=ok type=submit>Save layout</button></form></details>")
    main = masonry([(cards[w], w in FULL_WIDTH) for w in order]) or (
        "<p class='mcard muted'>No cards picked. Use Customize to add some.</p>")
    return (sidebar("/finance", review) + head("Dashboard", f"{today:%A, %B %-d}", customize)
            + f"<div class=dash>{main}</div>")


FULL_WIDTH = {"review", "networth"}


def masonry(items: list[tuple[str, bool]]) -> str:
    """Cards flow into two columns that the browser balances by their real height, so a short card never
    leaves a hole beside a tall one. Wide cards span both columns; the chosen order runs down each column."""
    out: list[str] = []
    run: list[str] = []

    def flush() -> None:
        if len(run) == 1:
            out.append(run[0])
        elif run:
            out.append("<div class=dflow>" + "".join(run) + "</div>")
        run.clear()

    for html_, wide in items:
        if wide:
            flush()
            out.append(html_)
        else:
            run.append(html_)
    flush()
    return "".join(out)


# ----------------------------------------------------------------------------- accounts

def accounts_page(ledger: Ledger, today: date, review: int, period: str, chat_url: str, ov) -> str:
    groups = V.accounts(ledger, today)
    sections = []
    for g in groups:
        sign = -1 if g.liability else 1
        rows = "".join(
            f"<li>{avatar(name_of(r.account), r.account)}<span class=nm><b>{E(name_of(r.account))}</b>"
            f"<small>{E(pretty(r.account))}</small></span>{spark(r.spark, 'neg' if g.liability else '', pretty(r.account))}"
            f"<span class=amt>{usd(r.balance, True)}<small>{E(ago(r.last_activity, today))}</small></span></li>"
            for r in g.rows)
        base = g.total - g.change
        sections.append(
            f"<details class=agroup open><summary><span class=nm>{E(g.name)}</span>"
            f"{change_text(g.change * sign, base if base else None, '1 month change')}"
            f"<b>{usd(g.total, True)}</b></summary><ul class=alist>{rows}</ul></details>")
    asset_groups = [g for g in groups if not g.liability and g.total > 0]
    debt_groups = [g for g in groups if g.liability and g.total > 0]

    def stack(gs, total):
        if total <= 0:
            return "<p class=muted>None</p>"
        bar = "".join(f'<i class=c{i % PALETTE} style="width:{float(g.total / total * 100):.2f}%"></i>'
                      for i, g in enumerate(gs))
        leg = "".join(f"<li><i class='sw c{i % PALETTE}'></i><span>{E(g.name)}</span><b>{usd(g.total, True)}</b></li>"
                      for i, g in enumerate(gs))
        return f"<div class=stackbar>{bar}</div><ul class=slegend>{leg}</ul>"

    at = sum((g.total for g in asset_groups), ZERO)
    dt = sum((g.total for g in debt_groups), ZERO)
    summary = card("Summary",
                   f"<div class=srow><b>Assets</b><span>{usd(at, True)}</span></div>{stack(asset_groups, at)}"
                   f"<div class=srow><b>Liabilities</b><span>{usd(dt, True)}</span></div>"
                   f"{stack([g for g in debt_groups], dt)}"
                   "<p class=center><a href=/finance/accounts.csv download>" + svg_icon("download", 15) + " Download CSV</a></p>",
                   extra=ask_icon(chat_url, "Summarize my accounts: what moved this month and why?"), cls="side")
    actions = ("<a class='btn quiet' href=/finance/assets#add>Add an asset</a>"
               "<a class='btn quiet' href=/finance/debts>Add a debt</a>")
    return (sidebar("/finance/accounts", review) + head("Accounts", "", actions)
            + networth_card(ledger, today, period, chat_url, "/finance/accounts?", ov.assets, ov.debts)
            + f"<div class=twocol><div class=colmain>{''.join(sections) or '<p class=mcard>No accounts yet.</p>'}</div>"
            f"<aside class=colside>{summary}</aside></div>")


def accounts_csv(ledger: Ledger, today: date) -> str:
    lines = ["Group,Account,Balance,Change 30 days,Last activity"]
    for g in V.accounts(ledger, today):
        for r in g.rows:
            lines.append(f"{csv_cell(g.name)},{csv_cell(r.account)},{r.balance:.2f},{r.change:.2f},"
                         f"{r.last_activity.isoformat() if r.last_activity else ''}")
    return "\n".join(lines) + "\n"


def csv_cell(text: str) -> str:
    """One CSV field; text that a spreadsheet would run as a formula is prefixed with an apostrophe."""
    t = str(text)
    if t[:1] in ("=", "+", "-", "@", "\t", "\r"):
        t = "'" + t
    return '"' + t.replace('"', '""') + '"' if any(c in t for c in ',"\n') else t


def transactions_csv(ledger: Ledger, today: date, month: str | None, cat: str, query: str, tag: str, acct: str,
                     all_time: bool) -> str:
    """The transactions the page shows for these filters, as CSV (merchant names are bank text)."""
    start, end = A.parse_month(month, today)
    if all_time:
        start, end = date(1900, 1, 1), date(9999, 1, 1)
    needle = query.strip().lower()
    lines = ["Date,Merchant,Category,Account,Amount,Tags"]
    for t in reversed(ledger.transactions):
        if not start <= t.date < end:
            continue
        c = C.category_of(t)
        if cat and not (c == cat or c.startswith(cat + ":")):
            continue
        payee = clean_untrusted(t.payee, 80)
        if needle and needle not in payee.lower() and needle not in clean_untrusted(t.narration or "", 120).lower():
            continue
        if acct and not any(p.account == acct or p.account.startswith(acct + ":") for p in t.postings):
            continue
        if tag and tag not in (t.entry.tags or ()):
            continue
        amount, kind = A._txn_amount(t)
        signed = -amount if kind == "expense" else amount
        lines.append(f"{t.date.isoformat()},{csv_cell(payee)},{csv_cell(c)},{csv_cell(acct or C.account_of(t))},"
                     f"{signed:.2f},{csv_cell(' '.join(sorted(t.entry.tags or ())))}")
    return "\n".join(lines) + "\n"


# ----------------------------------------------------------------------------- cash flow

def cashflow_page(ledger: Ledger, today: date, review: int, grain: str, chosen: str, by_in: str, by_out: str,
                  chat_url: str) -> str:
    grain = grain if grain in V.GRAINS else "month"
    count = {"month": 15, "quarter": 8, "year": 5}[grain]
    periods = V.cash_flow(ledger, today, grain, count)
    while len(periods) > 1 and not periods[0].income and not periods[0].spending:
        periods = periods[1:]
    try:
        pick = V.period_start(date.fromisoformat(chosen), grain) if chosen else periods[-1].start
    except ValueError:
        pick = periods[-1].start
    sel = next((p for p in periods if p.start == pick), periods[-1])
    by_in = by_in if by_in in V.BY else "category"
    by_out = by_out if by_out in V.BY else "category"
    base = {"g": grain, "p": sel.start.isoformat()}

    def by_tabs(side: str, cur: str) -> str:
        other = {"in": by_out, "out": by_in}[side]
        key, okey = ("bi", "bo") if side == "in" else ("bo", "bi")
        return seg([("/finance/cashflow?" + urlencode({**base, key: k, okey: other}), v) for k, v in V.BY.items()],
                   "/finance/cashflow?" + urlencode({**base, key: cur, okey: other}), "Group by")

    def link_for(by: str):
        def f(name: str) -> str | None:
            if by == "merchant" or name == "Everything else" or grain != "month":
                return None
            return "/finance/transactions?" + urlencode({"cat": name, "month": sel.start.strftime("%Y-%m")})
        return f

    def label(by: str, rows):
        return [(pretty(n) if by != "merchant" and ":" in n else n, v) for n, v in rows], {
            (pretty(n) if by != "merchant" and ":" in n else n): n for n, _ in rows}

    inc_rows, inc_map = label(by_in, V.breakdown(ledger, sel.start, sel.end, "income", by_in))
    out_rows, out_map = label(by_out, V.breakdown(ledger, sel.start, sel.end, "expense", by_out))
    lk_in, lk_out = link_for(by_in), link_for(by_out)
    grains = seg([("/finance/cashflow?" + urlencode({"g": k}), v[0]) for k, v in V.GRAINS.items()],
                 "/finance/cashflow?" + urlencode({"g": grain}), "Period")
    title = V.period_label(sel.start, grain)
    return (sidebar("/finance/cashflow", review) + head("Cash flow", "", grains)
            + f"<section class=mcard>{flow_bars(periods, grain, sel.start, '/finance/cashflow?')}</section>"
            + f"<div class=phead><h2>{E(title)}</h2>{ask_icon(chat_url, f'Explain my cash flow for {title}.')}</div>"
            + tiles([("Income", usd(sel.income), "pos"), ("Spending", usd(sel.spending), "neg"),
                     ("Total saved", usd(sel.saved, sign=True), ""),
                     ("Savings rate", f"{sel.rate}%" if sel.rate is not None else "—", "")])
            + card("Income", hbars(inc_rows, "in", lambda n: lk_in(inc_map.get(n, n))), extra=by_tabs("in", by_in))
            + card("Spending", hbars(out_rows, "out", lambda n: lk_out(out_map.get(n, n))), extra=by_tabs("out", by_out)))


# ----------------------------------------------------------------------------- reports

CHARTS = {"pie": "Pie", "breakdown": "Breakdown", "treemap": "Treemap", "trend": "Trend"}


def reports_page(ledger: Ledger, rep, today: date, preset: str, view: str, chart: str, by: str, review: int,
                 tags: list[str], chat_url: str, cashflow_html: str) -> str:
    from .finance import reports as RP

    view = view if view in ("cashflow", "spending", "income") else "cashflow"
    if getattr(rep, "within", "") and view == "cashflow":
        view = "spending"
    chart = chart if chart in CHARTS else "pie"
    by = by if by in ("category", "group") else "category"
    keep = {k: v for k, v in (("tag", rep.tag),) if v}
    rng = ({"preset": preset} if preset else
           {"start": rep.start.isoformat(), "end": (rep.end - timedelta(days=1)).isoformat()})

    def q(**kw) -> str:
        return "/finance/reports?" + urlencode({**rng, **keep, "view": view, "chart": chart, "by": by, **kw})

    vtabs = tabs([(q(view=k), v) for k, v in (("cashflow", "Cash flow"), ("spending", "Spending"),
                                               ("income", "Income"))], q(), "Report")
    chips = "".join(f'<a href="{E("/finance/reports?" + urlencode({"preset": k, **keep, "view": view, "chart": chart, "by": by}))}"'  # noqa: E501
                    f'{" aria-current=page" if k == preset else ""}>{E(v)}</a>' for k, v in RP.PRESETS.items())
    tag_opts = "".join(f'<option value="{E(t)}"{" selected" if t == rep.tag else ""}>#{E(t)}</option>' for t in tags)
    form = ("<form method=get action=/finance/reports class=filters>"
            f'<input type=hidden name=view value="{view}"><input type=hidden name=chart value="{chart}">'
            f'<input type=hidden name=by value="{by}">'
            f'<label class=num>From <input type=date name=start value="{rep.start.isoformat()}" required></label>'
            f'<label class=num>To <input type=date name=end value="{(rep.end - timedelta(days=1)).isoformat()}" required></label>'
            + (f"<label class=num>Tag <select name=tag><option value=''>All</option>{tag_opts}</select></label>" if tags else "")
            + "<button type=submit>Show</button></form>")
    span = f"{rep.start:%b %-d, %Y} – {rep.end - timedelta(days=1):%b %-d, %Y}"
    rate = (rep.saved / rep.total_income * 100).quantize(Decimal("0.1")) if rep.total_income > 0 else None
    parts = [sidebar("/finance/reports", review), head("Reports", E(span), "", vtabs),
             f"<div class=rangebar><nav class=chips aria-label='Date range'>{chips}</nav>{form}</div>"]
    if view == "cashflow":
        parts.append(tiles([("Total income", usd(rep.total_income, True), "pos"),
                            ("Total spending", usd(rep.total_spending, True), "neg"),
                            ("Total saved", usd(rep.saved, True, sign=True), ""),
                            ("Savings rate", f"{rate}%" if rate is not None else "—", "")]))
        parts.append(cashflow_html)
        return "".join(parts)

    side = "income" if view == "income" else "expense"
    rows = V.breakdown(ledger, rep.start, rep.end, side, by, limit=12)
    if getattr(rep, "within", ""):
        rows = sorted(((k, v) for k, v in rep.spending.items() if v > 0), key=lambda kv: -kv[1])[:12]
        parts.append(f"<p><a href=\"{E(q(view='spending'))}\">← All categories</a> · inside "
                     f"<b>{E(pretty(rep.within))}</b></p>")
    named = [(pretty(n) if ":" in n else n, v) for n, v in rows]
    back = {pretty(n) if ":" in n else n: n for n, _ in rows}

    def drill(name: str) -> str | None:
        acct = back.get(name, "")
        if not acct or ":" not in acct or side == "income":
            return None
        return "/finance/reports?" + urlencode({**rng, **keep, "within": acct})

    pickers = (seg([(q(chart=k), v) for k, v in CHARTS.items()], q(), "Chart")
               + seg([(q(by=k), v) for k, v in (("category", "Category"), ("group", "Group"))], q(), "Group by"))
    if chart == "pie":
        figure = f"<div class=piewrap>{donut(named, 'Total')}{legend(named, drill)}</div>"
    elif chart == "treemap":
        figure = treemap(named) + legend(named, drill)
    elif chart == "trend":
        months = []
        m = rep.start.replace(day=1)
        names = [n for n, _ in named][:7]
        while m < rep.end:
            nxt = A.add_months(m, 1)
            got = V.breakdown(ledger, max(m, rep.start), min(nxt, rep.end), side, by, limit=99)
            mrows = [(pretty(n) if ":" in n else n, v) for n, v in got]
            keep_rows = [(n, v) for n, v in mrows if n in names]
            other = sum((v for n, v in mrows if n not in names), ZERO)
            if other:
                keep_rows.append(("Everything else", other))
            months.append((m, keep_rows))
            m = nxt
        if any(n == "Everything else" for _, r in months for n, _ in r) and "Everything else" not in names:
            names.append("Everything else")
        figure = stacked_months(months, names, f"{view.capitalize()} by month") + legend(
            [(n, sum((dict(r).get(n, ZERO) for _, r in months), ZERO)) for n in names], drill)
    else:
        figure = hbars(named, "out" if side == "expense" else "in", drill)
    total = sum((v for _, v in rows), ZERO)
    parts.append(card(f"{'Spending' if side == 'expense' else 'Income'} <span class=muted>{usd(total, True)}</span>",
                      figure, extra=pickers + ask_icon(chat_url, f"Explain my {view} from {span}.")))
    if side == "expense" and rep.previous:
        changes = []
        for cat, v in list(rep.spending.items())[:12]:
            prev = rep.previous.get(cat, ZERO)
            if prev > 0:
                pct = ((v - prev) / prev * 100).quantize(Decimal("1"))
                chg = f"<span class='chg {'down' if pct > 0 else 'up'}'>{'+' if pct > 0 else ''}{pct}%</span>"
            else:
                chg = "<span class=muted>new</span>"
            changes.append(f"<li><span class=nm>{E(pretty(cat))}</span><span class=amt>{usd(v)}<small>{chg}</small>"
                           "</span></li>")
        parts.append(card("Compared with before <span class=muted>the same length of time</span>",
                          f"<ul class=tlist>{''.join(changes)}</ul>"))
    return "".join(parts)


# ----------------------------------------------------------------------------- budget

def budget_page(ledger: Ledger, today: date, csrf: str, plan: BG.Plan, subs: dict, month: str, review: int,
                msg: str, chat_url: str) -> str:
    start, end = A.parse_month(month or None, today)
    current = start <= today < end
    hidden = f'<input type=hidden name=csrf value="{E(csrf)}">'
    days = (end - start).days
    mark = (today.day / days * 100) if current else (100.0 if end <= today else 0.0)
    rows = BG.category_budgets(ledger, today, plan, start.strftime("%Y-%m"))
    incomes = BG.income_budgets(ledger, today, start.strftime("%Y-%m"))
    spent = {c: v for c, v in V.breakdown(ledger, start, end, "expense", "category", limit=999)}

    def amt_cell(account: str, value: Decimal) -> str:
        if not current:
            return f"<td class=a>{usd(value)}</td>"
        return (f"<td class=a><form method=post action=/finance/budget-set class=cell>{hidden}"
                f'<input type=hidden name=account value="{E(account)}"><input type=hidden name=keep_rollover value=1>'
                f'<label class=sr for="b-{E(account)}">Planned for {E(pretty(account))}</label>'
                f'<input id="b-{E(account)}" type=text inputmode=decimal name=amount value="{value:.0f}" size=6>'
                "<button class='quiet sr-btn' type=submit>Save</button></form></td>")

    def rem(v: Decimal, income: bool = False) -> str:
        good = v >= 0 if not income else v <= 0
        return f"<td class=a><span class='pill {'pos' if good else 'neg'}'>{usd(v, sign=v < 0)}</span></td>"

    inc_rows, inc_plan, inc_act = [], ZERO, ZERO
    for acct, planned, actual in incomes:
        inc_plan += planned
        inc_act += actual
        inc_rows.append(f"<tr><th scope=row>{E(pretty(acct))}</th><td class=prog>"
                        f"{meter(float(actual / planned * 100) if planned else 100, mark, 'good')}</td>"
                        f"{amt_cell(acct, planned)}<td class=a>{usd(actual)}</td>{rem(planned - actual, True)}</tr>")
    groups: dict[str, list[BG.BudgetRow]] = {}
    for r in rows:
        groups.setdefault(A.category(r.account, 1), []).append(r)
    exp_html, exp_plan, exp_act = [], ZERO, ZERO
    for g, rs in sorted(groups.items(), key=lambda kv: -sum((r.available for r in kv[1]), ZERO)):
        gp = sum((r.available for r in rs), ZERO)
        ga = sum((r.actual for r in rs), ZERO)
        exp_plan += gp
        exp_act += ga
        body = "".join(
            f"<tr><th scope=row>{E(pretty(r.account).split(' · ')[-1])}"
            + (f"<small>{usd(r.carry, sign=True)} rolled over</small>" if r.rollover and r.carry else "")
            + f"</th><td class=prog>{meter(float(r.actual / r.available * 100) if r.available > 0 else 100, mark, r.status)}"
            f"</td>{amt_cell(r.account, r.budget)}<td class=a>{usd(r.actual)}</td>{rem(r.remaining)}</tr>" for r in rs)
        if len(rs) == 1 and rs[0].account == g:  # a group that is one category: one row, not two
            exp_html.append(f"<tbody>{body}</tbody>")
            continue
        exp_html.append(f"<tbody><tr class=ghead><th scope=rowgroup>{E(pretty(g))}</th><td class=prog>"
                        f"{meter(float(ga / gp * 100) if gp else 100, mark, 'over' if ga > gp else '')}</td>"
                        f"<td class=a>{usd(gp)}</td><td class=a>{usd(ga)}</td>{rem(gp - ga)}</tr>{body}</tbody>")
    have = {r.account for r in rows}
    unbudgeted = [(c, v) for c, v in spent.items() if c not in have and not any(c.startswith(h + ":") for h in have)
                  and c.startswith("Expenses:")]
    unb = ""
    if unbudgeted:
        unb = (f"<details class=unb><summary>Show {len(unbudgeted)} unbudgeted</summary><table class=btable><tbody>"
               + "".join(f"<tr><th scope=row>{E(pretty(c))}</th><td class=prog></td>{amt_cell(c, ZERO)}"
                         f"<td class=a>{usd(v)}</td><td class=a></td></tr>" for c, v in unbudgeted)
               + "</tbody></table></details>")
    cols = "<thead><tr><th>{}</th><th class=prog>Progress</th><th class=a>Planned</th><th class=a>Actual</th><th class=a>Remaining</th></tr></thead>"  # noqa: E501
    income_tbl = (f"<table class=btable>{cols.format('Income')}<tbody>{''.join(inc_rows)}</tbody>"
                  f"<tfoot><tr><th scope=row>Total income</th><td class=prog>{meter(float(inc_act / inc_plan * 100) if inc_plan else 0, mark, 'good')}"  # noqa: E501
                  f"</td><td class=a>{usd(inc_plan)}</td><td class=a>{usd(inc_act)}</td>{rem(inc_plan - inc_act, True)}</tr></tfoot>"  # noqa: E501
                  "</table>") if inc_rows else (
        "<p class=muted>No planned income. Add it below to see what's left to budget.</p>")
    exp_tbl = (f"<table class=btable>{cols.format('Expenses')}{''.join(exp_html)}"
               f"<tfoot><tr><th scope=row>Total expenses</th><td class=prog>{meter(float(exp_act / exp_plan * 100) if exp_plan else 0, mark, 'over' if exp_act > exp_plan else '')}"  # noqa: E501
               f"</td><td class=a>{usd(exp_plan)}</td><td class=a>{usd(exp_act)}</td>{rem(exp_plan - exp_act)}</tr></tfoot>"
               "</table>") if exp_html else "<p class=muted>No category budgets yet.</p>"
    left = inc_plan - exp_plan
    side = (f"<div class='ltb {'pos' if left >= 0 else 'neg'}'><b>{usd(left, sign=left < 0)}</b><span>Left to budget</span></div>"
            f"<div class=brow><div class=row><b>Income</b><span class=muted>{usd(inc_plan)} planned</span></div>"
            f"{meter(float(inc_act / inc_plan * 100) if inc_plan else 0, mark, 'good')}<div class=row>"
            f"<span>{usd(inc_act)} earned</span><span class=pos>{usd(max(inc_plan - inc_act, ZERO))} to come</span></div></div>"
            f"<div class=brow><div class=row><b>Expenses</b><span class=muted>{usd(exp_plan)} planned</span></div>"
            f"{meter(float(exp_act / exp_plan * 100) if exp_plan else 0, mark, 'over' if exp_act > exp_plan else '')}"
            f"<div class=row><span>{usd(exp_act)} spent</span><span class='{'neg' if exp_act > exp_plan else 'pos'}'>"
            f"{usd(exp_plan - exp_act, sign=exp_plan < exp_act)} remaining</span></div></div>")
    if plan.mode == "flex" and current:
        f = BG.flex(ledger, today, plan, subs)
        side += "".join(
            f"<div class=brow><div class=row><b>{n}</b><span class=muted>{usd(p)} planned</span></div>"
            f"{meter(float(s / p * 100) if p else 0, mark, 'over' if s > p else '')}</div>"
            for n, s, p in (("Fixed", f.fixed_paid, f.fixed_expected),
                            ("Flexible", f.flexible_spent, f.flexible_budget or ZERO),
                            ("Non-monthly", f.nonmonthly_paid, f.nonmonthly_set_aside)))
    prev, nxt = A.add_months(start, -1), A.add_months(start, 1)
    nav = (f"<nav class=monthnav aria-label=Month><a href='/finance/budgets?month={prev:%Y-%m}' aria-label='Previous month'>←</a>"
           f"<a href='/finance/budgets?month={nxt:%Y-%m}' aria-label='Next month'>→</a>"
           f"<a class='btn quiet' href=/finance/budgets>This month</a></nav>")
    flex_val = f"{plan.flex_amount:.0f}" if plan.flex_amount else f"{BG.suggest_flex(ledger, today, subs):.0f}"
    cats = [c for c in C.categories(ledger) if c.startswith(("Expenses:", "Income:"))]
    opts = "".join(f'<option value="{E(c)}">{E(pretty(c))}</option>' for c in cats if c not in have)
    settings = (
        "<details class=customize><summary class='btn quiet'>" + svg_icon("sliders", 16) + "Settings</summary>"
        f"<div class=dashform><form method=post action=/finance/budget-mode class=actions>{hidden}"
        "<span class=seg role=radiogroup aria-label='Budget style'>"
        f"<label><input type=radio name=mode value=category{' checked' if plan.mode == 'category' else ''}>By category</label>"
        f"<label><input type=radio name=mode value=flex{' checked' if plan.mode == 'flex' else ''}>Flex</label></span>"
        f"<label class=num>Flexible per month <input type=text inputmode=decimal name=flex_amount value=\"{E(flex_val)}\">"
        "</label><button class=ok type=submit>Save</button></form>"
        f"<form method=post action=/finance/budget-set class=actions>{hidden}<label class=num>Add a line "
        f"<select name=account required>{opts}</select></label><label class=num>Monthly <input type=text "
        "inputmode=decimal name=amount required placeholder=500></label><button type=submit>Add</button></form>"
        "<p class=muted>Rollover: carry a category's leftover into next month.</p>"
        + "".join(f"<form method=post action=/finance/budget-set class=inline>{hidden}<input type=hidden name=account "
                  f"value=\"{E(r.account)}\"><input type=hidden name=amount value=\"{r.budget:.0f}\">"
                  "<input type=hidden name=has_rollover value=1><label class=opt><input type=checkbox name=rollover "
                  f"value=1{' checked' if r.rollover else ''}> {E(pretty(r.account))}</label>"
                  "<button class=quiet type=submit>Save</button></form>" for r in rows)
        + "</div></details>")
    flash = f"<div class=flash role=status>{E(msg)}</div>" if msg else ""
    return (sidebar("/finance/budgets", review) + head(f"{start:%B %Y}", "Budget", nav + settings) + flash
            + f"<div class=twocol><div class=colmain>{card('Income', income_tbl)}{card('Expenses', exp_tbl + unb)}</div>"
            f"<aside class=colside>{card('Summary', side, extra=ask_icon(chat_url, 'Am I on track with my budget this month?'), cls='side')}"  # noqa: E501
            "</aside></div>")


# ----------------------------------------------------------------------------- recurring

def _history_bars(vals: list[Decimal]) -> str:
    if not vals:
        return ""
    hi = max(vals) or Decimal(1)
    return ("<span class=hist aria-hidden=true>" + "".join(
        f'<i style="height:{max(8.0, float(v / hi * 100)):.0f}%"></i>' for v in vals) + "</span>")


def recurring_page(ledger: Ledger, today: date, subs: dict, view: str, month: str, review: int, chat_url: str) -> str:
    try:
        start = date.fromisoformat(month + "-01") if month else today.replace(day=1)
    except ValueError:
        start = today.replace(day=1)
    view = view if view in ("month", "all", "calendar") else "month"
    items = V.recurring(ledger, today, start)
    qs = lambda **kw: "/finance/recurring?" + urlencode({"view": view, "month": f"{start:%Y-%m}", **kw})  # noqa: E731
    vt = tabs([(f"/finance/recurring?view={k}&month={start:%Y-%m}", v) for k, v in
               (("month", "By month"), ("all", "All"), ("calendar", "Calendar"))],
              f"/finance/recurring?view={view}&month={start:%Y-%m}", "View")
    prev, nxt = A.add_months(start, -1), A.add_months(start, 1)
    nav = (f"<nav class=monthnav aria-label=Month><a href='{E(qs(month=f'{prev:%Y-%m}'))}' aria-label='Previous month'>←</a>"
           f"<a href='{E(qs(month=f'{nxt:%Y-%m}'))}' aria-label='Next month'>→</a>"
           f"<a class='btn quiet' href='/finance/recurring?view={view}'>Today</a></nav>")

    def status(r: V.Recurring) -> str:
        if r.status == "paid":
            return f"<span class='st paid'>✓ {'Received' if r.kind == 'income' else 'Paid'} {r.paid[-1][0]:%b %-d}</span>"
        if r.status == "partial":
            return f"<span class='st part'>{len(r.paid)} of {r.due} {'received' if r.kind == 'income' else 'paid'}</span>"
        nxt_d = r.expected[0]
        late = nxt_d < today
        return (f"<span class='st {'late' if late else 'due'}'>{'Not seen since' if late else 'Due'} {nxt_d:%b %-d}</span>")

    def rows_for(kind: str) -> str:
        out = []
        for r in (x for x in items if x.kind == kind):
            chg = ""
            if r.change:
                chg = f"<small class='chg {'down' if (r.change > 0) == (kind == 'expense') else 'up'}'>" \
                      f"{'↗' if r.change > 0 else '↘'} {usd(abs(r.change), True)}</small>"
            out.append(f"<tr><th scope=row>{avatar(r.merchant)}<span class=nm><b>{E(r.merchant)}</b>"
                       f"<small>{E(r.cadence.capitalize())}</small></span></th><td>{status(r)}</td>"
                       f"<td class=hist>{_history_bars(r.history)}</td><td class='a {'in' if kind == 'income' else ''}'>"
                       f"{'+' if kind == 'income' else ''}{usd(r.total, True)}{chg}</td></tr>")
        return "".join(out)

    exp = [x for x in items if x.kind == "expense"]
    inc = [x for x in items if x.kind == "income"]
    e_tot = sum((x.total for x in exp), ZERO)
    e_paid = sum((sum((a for _, a in x.paid), ZERO) for x in exp), ZERO)
    i_tot = sum((x.total for x in inc), ZERO)
    i_paid = sum((sum((a for _, a in x.paid), ZERO) for x in inc), ZERO)
    summary = card("Summary",
                   f"<div class=brow><div class=row><b>Expenses</b><span>{usd(min(e_paid, e_tot), True)} of {usd(e_tot, True)}"
                   f"</span></div>{meter(float(e_paid / e_tot * 100) if e_tot else 0)}<div class=row><span></span>"
                   f"<span class=pos>{'Paid' if e_paid >= e_tot and e_tot else usd(max(e_tot - e_paid, ZERO)) + ' left'}</span></div></div>"  # noqa: E501
                   f"<div class=brow><div class=row><b>Income</b><span>{usd(min(i_paid, i_tot), True)} of {usd(i_tot, True)}"
                   f"</span></div>{meter(float(i_paid / i_tot * 100) if i_tot else 0, None, 'good')}<div class=row><span>"
                   f"</span><span class=pos>{usd(max(i_tot - i_paid, ZERO))} left</span></div></div>"
                   f"<p class=muted>{E(str(subs.get('active_subscriptions', 0)))} subscriptions cost "
                   f"{usd(subs.get('subscriptions_per_year', '0'))} a year.</p>",
                   extra=ask_icon(chat_url, "Review my recurring bills and subscriptions: anything I should cancel or "
                                            "that changed price?"), cls="side")
    thead = "<thead><tr><th>Name</th><th>Status</th><th class=hist>History</th><th class=a>Amount</th></tr></thead>"
    if view == "month":
        main = (card(f"Expenses <span class=muted>{len(exp)}</span>",
                     f"<table class=rtable>{thead}<tbody>{rows_for('expense')}</tbody></table>" if exp else
                     "<p class=muted>No recurring bills expected this month.</p>")
                + card(f"Income <span class=muted>{len(inc)}</span>",
                       f"<table class=rtable>{thead}<tbody>{rows_for('income')}</tbody></table>" if inc else
                       "<p class=muted>No steady income found for this month.</p>"))
    elif view == "all":
        rows = []
        for s in subs.get("subscriptions", []):
            rows.append(f"<tr><th scope=row>{avatar(s['merchant'])}<span class=nm><b>{E(clean_untrusted(s['merchant'], 60))}</b>"
                        f"<small>{E(s['cadence'].capitalize())} · {E(s['kind'])}</small></span></th>"
                        f"<td>{'<span class=\"st late\">Looks stopped</span>' if s['status'] != 'active' else ''}"
                        f"{E(s['price_change'] or '')}</td><td class=a>{usd(s['amount'] or 0, True)}</td>"
                        f"<td class=a>{usd(s['per_year'] or 0)}/yr</td></tr>")
        main = card("All recurring", (f"<table class=rtable><thead><tr><th>Name</th><th>Note</th><th class=a>Amount</th>"
                                      f"<th class=a>A year</th></tr></thead><tbody>{''.join(rows)}</tbody></table>")
                    if rows else "<p class=muted>Nothing recurring found yet.</p>")
    else:
        by_day: dict[int, list[str]] = {}
        for r in items:
            for d in (r.expected or [p[0] for p in r.paid]):
                by_day.setdefault(d.day, []).append(
                    f"<li class='{r.kind}{' done' if r.paid else ''}'>{E(r.merchant)} <b>{usd(r.amount)}</b></li>")
        cells = ["<li class=pad></li>"] * start.weekday()
        days_in = (A.add_months(start, 1) - start).days
        for d in range(1, days_in + 1):
            today_cls = " today" if start.replace(day=d) == today else ""
            cells.append(f"<li class='day{today_cls}'><span class=dn>{d}</span><ul>{''.join(by_day.get(d, []))}</ul></li>")
        heads = "".join(f"<li>{w}</li>" for w in ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"))
        main = card(f"{start:%B %Y}", f"<ol class=calhead aria-hidden=true>{heads}</ol><ol class=cal>{''.join(cells)}</ol>")
    note = "<p class=muted>Found by code from steady amounts on a steady rhythm. Names are bank text.</p>"
    return (sidebar("/finance/recurring", review) + head("Recurring", f"{start:%B %Y}", nav, vt)
            + f"<div class=twocol><div class=colmain>{main}{note}</div><aside class=colside>{summary}</aside></div>")


# ----------------------------------------------------------------------------- goals

def goals_page(ledger: Ledger, today: date, debts: list[D.Debt], review: int, chat_url: str) -> str:
    goals = A.goal_progress(ledger, today)["goals"]
    blocks = "".join(
        f"<section class='mcard goal'><header><h3>{E(g['name'])}</h3><span class=grow></span>"
        f"<span class='st {'paid' if g['status'] in ('reached', 'on_track') else 'late'}'>"
        f"{E(g['status'].replace('_', ' ').capitalize())}</span></header><div class=mcbody>"
        f"<p class=gbig>{usd(g['current'])} <span class=muted>of {usd(g['target'])}</span></p>"
        f"{meter(float(g['pct_complete'] or 0), None, 'good')}"
        f"<p class=muted>{usd(g['required_per_month'])}/month to reach it by {date.fromisoformat(g['deadline']):%B %Y} · "
        f"saving into {E(pretty(g['account']))}</p></div></section>" for g in goals)
    t = D.totals(debts) if debts else None
    debt_block = (card(f"Debt payoff <span class=muted>{usd(t['owed'])} owed</span>",
                       "".join(f"<div class=brow><div class=row><b>{E(d.name)}</b><span class=muted>{usd(d.owed)}"
                               + (f" · paid off {d.payoff:%b %Y}" if d.payoff else "") + "</span></div></div>"
                               for d in debts)
                       + "<p><a href=/finance/debts>Compare avalanche and snowball</a></p>") if t else "")
    how = ("<p class=muted>Add a savings goal to your ledger with a line like "
           "<code>2026-01-01 custom \"goal\" \"Emergency fund\" Assets:Bank:Savings:Emergency 15000 USD 2027-06-30</code>"
           " (name, account, target, date). Lares tracks it from the account's balance.</p>")
    return (sidebar("/finance/goals", review)
            + head("Goals", "", ask_icon(chat_url, "Am I on track for my savings goals? What would get me there sooner?"))
            + f"<div class=goals>{blocks or '<p class=mcard>No goals yet.</p>'}</div>{debt_block}{how}")


# ----------------------------------------------------------------------------- investments

def investments_section(ledger: Ledger, today: date, holdings: list, period: str, compare: list[str],
                        chat_url: str) -> str:
    period = period if period in V.INVEST_PERIODS else "3m"
    start = V.invest_start(period, today)
    held = {h.commodity for h in holdings}
    choices = [c for c in V.priced_commodities(ledger) if c not in held]
    compare = [c for c in compare if c in choices][:3]
    bt = V.backtest(ledger, holdings, start, today, compare)
    base = "/finance/assets?"

    def q(**kw) -> str:
        return base + urlencode([("period", kw.get("period", period))] +
                                [("vs", c) for c in kw.get("vs", compare)])

    picker = seg([(q(period=k), "YTD" if k == "ytd" else k.upper()) for k in V.INVEST_PERIODS], q(), "Period")
    cards = []
    names = {"portfolio": "Your portfolio"}
    series = []
    if bt["portfolio"]:
        series.append(("port", bt["portfolio"]))
        cards.append(("port", "Your portfolio", bt["portfolio"][-1], ""))
    for i, (c, s) in enumerate(bt["compare"].items()):
        series.append((f"cmp{i}", s))
        names[c] = c
        cards.append((f"cmp{i}", ledger.commodity_meta.get(c, {}).get("name", c), s[-1],
                      f'<a class=quiet href="{E(q(vs=[x for x in compare if x != c]))}">Remove</a>'))
    tiles_html = "".join(
        f"<div class='bt {k}'><p><i aria-hidden=true></i>{E(n)}</p><b class='chg {'up' if v > 0 else 'down' if v < 0 else 'flat'}'>"  # noqa: E501
        f"{'+' if v > 0 else ''}{v}%</b><small>{E(H.PERIODS.get(period, period) if period in H.PERIODS else period)}</small>{x}</div>"  # noqa: E501
        for k, n, v, x in cards)
    add = ""
    if len(compare) < 3 and [c for c in choices if c not in compare]:
        opts = "".join(f'<option value="{E(c)}">{E(c)}</option>' for c in choices if c not in compare)
        hidden = "".join(f'<input type=hidden name=vs value="{E(c)}">' for c in compare)
        add = (f"<form method=get action=/finance/assets class=inline><input type=hidden name=period value={period}>"
               f"{hidden}<label class=sr for=vs>Compare with</label><select id=vs name=vs>{opts}</select>"
               "<button class=quiet type=submit>Compare</button></form>")
    elif not choices:
        add = ("<p class=muted>To compare with an index, add its prices to your ledger, e.g. "
               "<code>2026-12-01 price VTI 290.10 USD</code>. Nothing is looked up online.</p>")
    chart = ""
    if bt["portfolio"]:
        n = len(bt["dates"])
        idx = sorted({round(k * (n - 1) / 5) for k in range(6)})
        vals = [float(x) for _, s in series for x in s]
        ticks = _ticks(min(vals + [0.0]), max(vals + [0.0]))
        lo, hi = ticks[0], ticks[-1]
        w, h = 1000.0, 300.0

        def y(v: float) -> float:
            return h - (v - lo) / ((hi - lo) or 1) * h

        paths = "".join(f'<path class="ln {k}" d="M' + " L".join(f"{i / max(n - 1, 1) * w:.1f},{y(float(v)):.1f}"
                                                                 for i, v in enumerate(s)) + '" vector-effect=non-scaling-stroke />'  # noqa: E501
                        for k, s in series)
        grid = "".join(f'<line x1=0 x2={w:.0f} y1="{y(t):.1f}" y2="{y(t):.1f}"{" class=zero" if t == 0 else ""}/>'
                       for t in ticks)
        yax = "".join(f'<li style="top:{(hi - t) / ((hi - lo) or 1) * 100:.2f}%">{t:g}%</li>' for t in ticks)
        xax = "".join(f'<li style="left:{i / max(n - 1, 1) * 100:.2f}%">{bt["dates"][i]:%b %-d}</li>' for i in idx)
        label = "; ".join(f"{n_} {s[-1]}%" for (k, s), (_, n_, _, _) in zip(series, cards, strict=False))
        data = trace([f"{x:%b %-d, %Y}" for x in bt["dates"]],
                     [(n_, k, list(s)) for (k, s), (_, n_, _, _) in zip(series, cards, strict=False)], "pct")
        chart = (f'<figure class="mline perf" role=img aria-label="{E(label)}" data-trace="{data}">'
                 f'<div class=plot style="height:260px">'
                 f'<ul class=yax aria-hidden=true>{yax}</ul><svg viewBox="0 0 {w:.0f} {h:.0f}" preserveAspectRatio=none '
                 f'aria-hidden=true><g class=grid>{grid}</g>{paths}</svg></div><ol class=xax aria-hidden=true>{xax}</ol>'
                 "</figure>")
    perf = card("Backtested performance",
                (f"<div class=bttiles>{tiles_html}</div>{chart}" if chart else
                 "<p class=muted>No priced holdings yet. Prices come from <code>price</code> lines in your ledger.</p>")
                + add + "<p class=muted>Today's holdings valued at past prices, so deposits and sales don't move the "
                "line. Past performance isn't a forecast.</p>",
                extra=picker + ask_icon(chat_url, f"How has my portfolio performed over the last {period}, and what drove it?"))

    total = sum((h.value for h in holdings), ZERO)
    by: dict[str, list] = {}
    for h in holdings:
        by.setdefault(h.asset_class, []).append(h)
    groups = []
    for cls in sorted(by, key=lambda c: -sum((h.value for h in by[c]), ZERO)):
        rows = []
        for h in sorted(by[cls], key=lambda h: -h.value):
            chg = V.price_change(ledger, h.commodity, start, today)
            chg_html = (f"<span class='pill {'pos' if chg > 0 else 'neg' if chg < 0 else ''}'>{'↑' if chg > 0 else '↓' if chg < 0 else ''}"  # noqa: E501
                        f" {abs(chg)}%</span>" if chg is not None else "<span class=muted>–</span>")
            weight = (h.value / total * 100).quantize(Decimal("0.01")) if total else ZERO
            price = usd(h.price, True) if h.price is not None else "–"
            rows.append(f"<tr><th scope=row><span class=nm><b>{E(h.commodity)}</b><small>{E(clean_untrusted(h.name, 60))}"
                        f" · {E(name_of(h.account))}</small></span></th><td class='a opt'>{price}</td><td class='a opt'>{h.units.normalize():,}"  # noqa: E501
                        f"</td><td class=a>{usd(h.value, True)}</td><td class=a>{weight}%</td><td class=a>{chg_html}</td></tr>")
        groups.append(f"<tbody><tr class=ghead><th scope=rowgroup colspan=6>{E(cls)}</th></tr>{''.join(rows)}</tbody>")
    port = bt["portfolio"][-1] if bt["portfolio"] else None
    foot = (f"<tfoot><tr><th scope=row>Total</th><td class=opt></td><td class=opt></td><td class=a>{usd(total, True)}</td><td class=a>100%</td>"  # noqa: E501
            f"<td class=a>{'' if port is None else ('<span class=chg ' + ('up' if port > 0 else 'down') + '>' + ('+' if port > 0 else '') + str(port) + '%</span>')}</td></tr></tfoot>")  # noqa: E501
    table = (f"<table class='btable holdings'><thead><tr><th>Security</th><th class='a opt'>Price</th><th class='a opt'>Quantity</th>"  # noqa: E501
             f"<th class=a>Value</th><th class=a>Weight</th><th class=a>Past {E(period.upper() if period != 'ytd' else 'YTD')}</th>"  # noqa: E501
             f"</tr></thead>{''.join(groups)}{foot}</table>") if holdings else "<p class=muted>No holdings yet.</p>"
    return (head("Investments", "", "<a class='btn quiet' href=/finance/accounts>Accounts</a>"
                 "<a class='btn primary' href=#add>Add holding</a>")
            + perf + card("Holdings <span class=muted>by asset class</span>", table))


# ----------------------------------------------------------------------------- forecasting

EVENT_ICON = {"home": "home", "kid": "target", "income": "trend", "expense": "card", "windfall": "debt", "retire": "compass"}


def forecasting_section(proj: V.Projection, today: date, retire_age: int | None, age: int | None, csrf: str,
                        chat_url: str) -> str:
    hidden = f'<input type=hidden name=csrf value="{E(csrf)}">'
    vals = [float(v) for v in proj.values]
    ticks = _ticks(min(vals + [0.0]), max(vals) * 1.05 or 1.0)
    lo, hi = ticks[0], ticks[-1]
    w, h = 1000.0, 320.0
    n = len(proj.years)

    def x(i: float) -> float:
        return i / max(n - 1, 1) * w

    def y(v: float) -> float:
        return h - (v - lo) / ((hi - lo) or 1) * h

    line = "M" + " L".join(f"{x(i):.1f},{y(v):.1f}" for i, v in enumerate(vals))
    area = line + f" L{w:.0f},{h:.0f} L0,{h:.0f} Z"
    grid = "".join(f'<line x1=0 x2={w:.0f} y1="{y(t):.1f}" y2="{y(t):.1f}"/>' for t in ticks)
    yax = "".join(f'<li style="top:{(hi - t) / ((hi - lo) or 1) * 100:.2f}%">{_short(t)}</li>' for t in ticks)
    step = max(1, n // 7)
    xax = "".join(f'<li style="left:{i / max(n - 1, 1) * 100:.2f}%">{proj.years[i]}</li>' for i in range(0, n, step))
    marks = [(e.year, e.name, e.kind) for e in proj.events if proj.years[0] <= e.year <= proj.years[-1]]
    if proj.retire_year and proj.years[0] <= proj.retire_year <= proj.years[-1]:
        marks.append((proj.retire_year, "Retire", "retire"))
    pins = []
    for k, (yr, name, kind) in enumerate(sorted(marks)):
        i = proj.years.index(yr)
        top = y(vals[i]) / h * 100
        pins.append(f'<div class="pin {kind}" style="left:{i / max(n - 1, 1) * 100:.2f}%;--top:{top:.1f}%;'
                    f'--lift:{(k % 3) * 34}px"><span>{svg_icon(EVENT_ICON.get(kind, "target"), 14)}{E(name)}'
                    f" · {yr}</span></div>")
    peak_y, peak_v = proj.peak
    end_v = proj.values[-1]
    label = f"Projected net worth from {proj.years[0]} to {proj.years[-1]}, peaking at {usd(peak_v)} in {peak_y}"
    data = trace([str(yr) for yr in proj.years], [("Net worth", "proj", vals)])
    chart = (f'<figure class="mline future" role=img aria-label="{E(label)}" data-trace="{data}">'
             f'<div class=plot style="height:320px">'
             f'<ul class=yax aria-hidden=true>{yax}</ul><svg viewBox="0 0 {w:.0f} {h:.0f}" preserveAspectRatio=none '
             f'aria-hidden=true><g class=grid>{grid}</g><path class=area d="{area}"/><path class="ln proj" d="{line}" '
             f'vector-effect=non-scaling-stroke /></svg>{"".join(pins)}</div><ol class=xax aria-hidden=true>{xax}</ol></figure>')
    ret_txt = ""
    if proj.retire_year and age:
        i = proj.years.index(proj.retire_year) if proj.retire_year in proj.years else None
        if i is not None:
            ret_txt = f"<div><dd>{usd(proj.values[i])}</dd><dt>Net worth at retirement</dt></div>"
    tiles_html = ("<dl class=tiles>" + ret_txt
                  + (f"<div><dd>{retire_age}</dd><dt>Retirement age</dt></div>" if retire_age and age else "")
                  + (f"<div><dd>{usd(peak_v)}</dd><dt>Peak ({peak_y})</dt></div>" if peak_y != proj.years[-1] else "")
                  + f"<div><dd>{usd(end_v)}</dd><dt>In {proj.years[-1]}</dt></div></dl>")
    slider = ""
    if age:
        slider = (f"<form method=get action=/finance/forecast class=slider><label for=ra>Choose a retirement age "
                  f"<output>{retire_age}</output></label><input id=ra type=range name=ra min={max(age + 1, 40)} max=80 "
                  f"value={retire_age}><button class=quiet type=submit>Show</button></form>")
    else:
        slider = "<p class=muted>Add your age under Retirement below to place retirement on the chart.</p>"
    ev_rows = "".join(
        f"<li>{svg_icon(EVENT_ICON.get(e.kind, 'target'), 16)}<span class=nm><b>{E(e.name)}</b><small>{e.year}"
        + (f" · {usd(e.amount)} one-time" if e.amount else "")
        + (f" · {usd(e.monthly, sign=e.monthly < 0)}/month" if e.monthly else "")
        + f"</small></span><form method=post action=/finance/event-remove>{hidden}<input type=hidden name=i value={k}>"
        "<button class=quiet type=submit>Remove</button></form></li>" for k, e in enumerate(proj.events))
    kinds = "".join(f'<option value="{k}">{E(v[0])}</option>' for k, v in V.EVENT_KINDS.items())
    add = (f"<form method=post action=/finance/event-add class=eventform id=add-event>{hidden}"
           f"<label class=num>What <select name=kind>{kinds}</select></label>"
           f"<label class=num>Year <input type=number name=year min={today.year} max={today.year + 70} "
           f"value={today.year + 3} required></label>"
           "<label class=num>One-time amount <input type=text inputmode=decimal name=amount placeholder='60000'></label>"
           "<label class=num>Monthly change <input type=text inputmode=decimal name=monthly placeholder='1200'></label>"
           "<label class=num>Name (optional) <input type=text name=label maxlength=40></label>"
           "<button class=ok type=submit>Add event</button></form>"
           "<p class=muted>Home: down payment, then monthly cost. Kid: monthly cost for 18 years. Income change: "
           "monthly amount up (or down with a minus). Big expense and windfall: one-time.</p>")
    assumptions = (f"<p class=muted>Starts from today's net worth ({usd(proj.start_value)}), adds what you saved over "
                   f"the last 12 months ({usd(proj.yearly_saving, sign=True)} a year) until retirement, then takes out your "
                   f"yearly spending; grows {proj.rate * 100:.0f}% a year after inflation. A projection from your own "
                   "numbers, not advice.</p>")
    return (head("Forecasting", "See how your future plays out",
                 ask_icon(chat_url, "Walk me through my long-term forecast and which life event changes it most."))
            + card("Net worth over time", tiles_html + chart + assumptions)
            + "<div class=fcards>"
            + card("When can I retire?", slider)
            + card("Life events", (f"<ul class=tlist>{ev_rows}</ul>" if ev_rows else
                                   "<p class=muted>No events yet. Add buying a home, a kid, or a raise.</p>"))
            + "</div>" + card("Add a life event", add))
