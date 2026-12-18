"""Lares › Wiki: health of the second brain, topic merges (owner-approved), link suggestions, and Today's review card.

Everything shown comes from the wiki record and the vault; titles and topics come from untrusted sources, so all
of it is escaped. Merging only changes how Lares groups topics in Wiki/; it never edits the owner's notes.
"""

from __future__ import annotations

from datetime import date
from html import escape as E

from ..config import Settings
from . import wiki as W


def _csrf(token: str) -> str:
    return f"<input type=hidden name=csrf value='{E(token)}'>"


def _hidden(name: str, value: str) -> str:
    return f"<input type=hidden name={name} value='{E(value)}'>"


def page(settings: Settings, csrf: str, today: date, msg: str = "") -> str:
    head = ("<main class='prose wikipage'><h1>Wiki</h1><p class=lede>Your second brain in Obsidian: sources in "
            "<code>Raw/</code>, compiled on this Mac by your local model into <code>Wiki/</code>.</p>")
    flash = f"<p class='card flash'>{E(msg)}</p>" if msg else ""
    if not settings.obsidian.vault or not settings.obsidian.wiki_folder:
        return head + flash + ("<section class=card><p>No vault set up yet. Run <code>lares wiki init</code> and add "
                               "<code>[obsidian] vault</code> to config.toml (setup guide, section 53).</p></section></main>")
    try:
        health = W.lint(settings, today)
        state = W.vault_state(settings)
    except Exception as exc:  # noqa: BLE001 - shown, not raised
        return head + flash + f"<section class=card><p>Couldn't read the vault: {E(str(exc)[:200])}</p></section></main>"
    topics = W.by_topic(state)
    stats = (f"<section class=card><h2>At a glance</h2><ul class=plain>"
             f"<li>{len(state['sources'])} sources, {len(topics)} topics, {len(state['articles'])} topic articles</li>"
             f"<li>{health['pending']} source(s) waiting for tonight's run</li>"
             f"<li>{health['broken']} broken link(s), {health['thin']} topic(s) with one source</li></ul>"
             f"<p><a class=btn href='{E(W.obsidian_url(settings, settings.obsidian.wiki_folder + '/Index.md'))}'>"
             "Open the Index in Obsidian</a></p></section>")
    merges = W.merge_suggestions(state)
    rows = "".join(
        f"<li><span><b>{E(m['merge'])}</b> → <b>{E(m['into'])}</b> <span class=muted>({E(m['why'])})</span></span>"
        f"<form method=post action=/wiki/merge class=inline>{_csrf(csrf)}{_hidden('name', m['merge'])}"
        f"{_hidden('into', m['into'])}<button class=small>Merge</button></form>"
        f"<form method=post action=/wiki/apart class=inline>{_csrf(csrf)}{_hidden('a', m['merge'])}"
        f"{_hidden('b', m['into'])}<button class='quiet small'>Keep apart</button></form></li>" for m in merges)
    merge_box = ("<section class=card><h2>Topics that may be the same</h2>"
                 + (f"<ul class=vlist>{rows}</ul>" if rows else "<p class=muted>None right now.</p>") + "</section>")
    merged = "".join(
        f"<li><span>{E(a)} → {E(b)}</span><form method=post action=/wiki/unmerge class=inline>{_csrf(csrf)}"
        f"{_hidden('name', a)}<button class='quiet small'>Undo</button></form></li>"
        for a, b in sorted(state["merges"].items()))
    merged_box = f"<section class=card><h2>Merged</h2><ul class=vlist>{merged}</ul></section>" if merged else ""
    links = W.link_suggestions(settings, state)
    link_rows = "".join(f"<li><a href='{E(W.obsidian_url(settings, p))}'>{E(p.removesuffix('.md'))}</a> mentions "
                        f"<b>{E(t)}</b></li>" for p, t in links)
    link_box = ("<section class=card><h2>Links you could add</h2><p class=muted>Your notes mention these topics without "
                "linking them. Lares never edits your notes.</p>"
                + (f"<ul class=vlist>{link_rows}</ul>" if link_rows else "<p class=muted>None right now.</p>") + "</section>")
    top = sorted(topics, key=lambda t: (-len(topics[t]), t.lower()))[:30]
    topic_rows = "".join(
        f"<li><a href='{E(W.obsidian_url(settings, settings.obsidian.wiki_folder + '/Concepts/' + t + '.md'))}'>"
        f"{E(t)}</a> <span class=muted>{len(topics[t])}</span></li>" for t in top)
    topic_box = f"<section class=card><h2>Biggest topics</h2><ul class=vlist>{topic_rows}</ul></section>" if top else ""
    return head + flash + stats + merge_box + merged_box + link_box + topic_box + "</main>"


def review_card(r: dict) -> str:
    """Today's 5-minute review: one topic and up to three highlights. Escaped: it all comes from sources."""
    hl = "".join(f"<blockquote>{E(h.text)}<cite>{E(h.book)}</cite></blockquote>" for h in r["highlights"])
    more = f"{r['count']} source{'s' if r['count'] != 1 else ''}"
    return ("<section class='card panel reading review'><h2>5-minute review</h2>"
            f"<h3><a href='{E(r['url'])}'>{E(r['topic'])}</a></h3>"
            + (f"<p>{E(r['overview'][:420])}</p>" if r["overview"] else "")
            + f"<p class=muted>{E(more)} · <a href=/wiki>All topics</a></p>{hl}</section>")
