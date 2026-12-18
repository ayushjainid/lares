"""Pages for linked people, merchants and trips (see entities.py)."""

from __future__ import annotations

import html

from .entities import Entity

E = html.escape
AREA = {"person": "People", "merchant": "Money", "trip": "Travel"}
KIND = {"person": "Person", "merchant": "Merchant", "trip": "Trip"}


def _csrf(csrf: str) -> str:
    return f"<input type=hidden name=csrf value='{E(csrf)}'>"


def index(people: list, merchants: list, trips: list) -> str:
    from . import ui

    def block(title: str, area: str, rows: list, empty: str) -> str:
        items = "".join(f"<li><a href='{E(h)}'>{E(n)}</a>" + (f" <span class=muted>· ${v:,.0f} this year</span>"
                                                              if rest else "") + "</li>"
                        for n, h, *rest in rows for v in (rest[0] if rest else 0,))
        return (f"<section class='card panel'><h2>{ui.mark(area, 10)} {E(title)}</h2>"
                + (f"<ul class='plain linklist'>{items}</ul>" if items else f"<p class=muted>{E(empty)}</p>")
                + "</section>")

    return ("<main class='wide linked'><h1>Linked</h1><p class=muted>The same person, merchant or trip across "
            "Money, Calendar, Splits, Email, Documents and Journal, matched by code. Each link says how it was "
            "matched.</p><div class=lgrid>"
            + block("People", "People", people, "Add people in relationships/people.toml to see them here.")
            + block("Merchants", "Money", merchants, "No spending in the last year yet.")
            + block("Trips", "Travel", trips, "Trips appear once a packing list has been prepared.")
            + "</div></main>")


def entity_page(e: Entity, csrf: str, chat_url: str = "", msg: str = "") -> str:
    from . import ui

    facts = "".join(f"<li>{E(f)}</li>" for f in e.facts)
    rows = "".join(
        f"<li><span class=lsrc>{E(lk.source)}</span><span class=ltxt>"
        + (f"<a href='{E(lk.href)}'>{E(lk.text)}</a>" if lk.href else E(lk.text))
        + "</span>" + (f"<span class='muted lwhen'>{E(lk.when)}</span>" if lk.when else "")
        + (f"<span class='small muted lrule'>{E(lk.rule)}</span>" if lk.rule else "") + "</li>"
        for lk in e.links)
    related = "".join(f"<li><a href='{E(h)}'>{E(t)}</a></li>" for t, h in e.related)
    maybe = ""
    if e.kind == "merchant" and e.maybe:
        forms = "".join(
            f"<li><strong>{E(m.title())}</strong><form method=post action=/linked/merge class=inline>{_csrf(csrf)}"
            f"<input type=hidden name=other value='{E(m)}'><input type=hidden name=into value='{E(e.key)}'>"
            "<button class='btn sm primary'>Same merchant</button></form>"
            f"<form method=post action=/linked/not-same class=inline>{_csrf(csrf)}<input type=hidden name=a "
            f"value='{E(m)}'><input type=hidden name=b value='{E(e.key)}'><button class='btn sm'>Different</button>"
            "</form></li>" for m in e.maybe)
        maybe = (f"<section class='card panel'><h2>Maybe the same merchant</h2><p class=muted>Names that start "
                 f"the same way. Nothing is merged until you say so.</p><ul class='plain maybe'>{forms}</ul></section>")
    undo = ""
    inc = next((f for f in e.facts if f.startswith("Includes ")), "")
    if e.kind == "merchant" and inc:
        names = [n.strip().upper() for n in inc[len("Includes "):].split(",")]
        undo = "".join(f"<form method=post action=/linked/unmerge class=inline>{_csrf(csrf)}<input type=hidden "
                       f"name=other value='{E(n)}'><input type=hidden name=back value='{E(e.href)}'>"
                       f"<button class='btn sm quiet'>Split {E(n.title())} back out</button></form>" for n in names)
        undo = f"<p class=undo>{undo}</p>"
    ask = ui.spark(chat_url, f"Tell me about {e.name} across my Lares data: " + "; ".join(e.facts), e.name)
    flash = f"<p class=flash>{E(msg)}</p>" if msg else ""
    return (f"<main class='wide linked'>{flash}<p class=crumbs><a href=/linked>Linked</a> · {E(KIND[e.kind])}</p>"
            f"<h1>{ui.mark(AREA[e.kind], 14)} {E(e.name)} {ask}</h1>"
            f"<div class=lgrid2><div><section class='card panel'><ul class='plain lfacts'>{facts}</ul>{undo}</section>"
            f"<section class='card panel'><h2>Across your life</h2>"
            + (f"<ul class='plain llinks'>{rows}</ul>" if rows else "<p class=muted>Nothing else links here yet.</p>")
            + f"</section>{maybe}</div><aside><section class='card panel'><h2>Related</h2>"
            + (f"<ul class='plain linklist'>{related}</ul>" if related else "<p class=muted>Nothing related yet.</p>")
            + "</section></aside></div></main>")
