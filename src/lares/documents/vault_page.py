"""The Vault page: drop documents in, see them by person and folder, and what expires when.

Everything here is computed by code from the vault's metadata. Files stay encrypted; getting one back
is a release you approve with your one-time code, as before.
"""

from __future__ import annotations

from datetime import date
from html import escape as E
from urllib.parse import quote

from .. import ui
from .vault import ASK_STAGES, FOLDERS, KIND_LABELS, ME, RELATIONS, T2_KINDS, T3_KINDS, Document, Vault, folder_for


def _d(iso: str | None) -> str:
    return date.fromisoformat(iso).strftime("%-d %b %Y") if iso else ""


def _left(days: int) -> str:
    if days < 0:
        return f"expired {-days} day{'s' if days != -1 else ''} ago"
    if days < 60:
        return f"in {days} day{'s' if days != 1 else ''}"
    months = round(days / 30.4)
    return f"in about {months} months" if months < 12 else "in about a year"


def _hidden(csrf: str, **kv: str) -> str:
    return f"<input type=hidden name=csrf value='{csrf}'>" + "".join(
        f"<input type=hidden name='{k}' value='{E(str(v))}'>" for k, v in kv.items())


def drop_card(vault: Vault, csrf: str, who: str) -> str:
    opts = "<option value=''>Work it out from the document</option>" + "".join(
        f"<option value='{E(p.id)}'{' selected' if p.id == who else ''}>{E(vault.person_name(p.id))}</option>"
        for p in vault.people())
    return ("<section class='card panel drop'><h2>Add documents</h2>"
            "<p class=muted>Drop in passports, IDs, insurance cards, academic transcripts and certificates, tax "
            "forms, statements, leases, anything. Each one is read on this Mac, sorted into a folder, given to "
            "the right person and encrypted. Up to 20 files at a time; PDF or photos.</p>"
            "<form method=post action='/vault/upload' enctype=multipart/form-data class=dropform>"
            f"<input type=hidden name=csrf value='{csrf}'>"
            "<label class=dropzone>"
            f"{ui.icon('doc', 22)}<span>Choose files</span>"
            "<input type=file name=file multiple accept='application/pdf,image/*'></label>"
            f"<label>Whose are they? <select name=who>{opts}</select></label>"
            "<button class=ok type=submit>Add to vault</button></form></section>")


def reminders_card(vault: Vault, csrf: str, today: date) -> str:
    rows = vault.reminders(today)
    if not rows:
        upcoming = [d for d in vault.list() if d.expires_on]
        nxt = min(upcoming, key=lambda d: d.expires_on) if upcoming else None
        tail = (f" Next: {E(nxt.title)} ({E(vault.person_name(nxt.person))}) on {_d(nxt.expires_on)}." if nxt else "")
        return ("<section class='card panel' id=expiring><h2>Expiring</h2><p class=muted>Nothing to renew yet. "
                "You'll be reminded a year, 9 months and 6 months before anything expires, and from 3 months "
                f"it stays on Today.{tail}</p></section>")
    items = []
    for r in rows:
        d: Document = r["doc"]
        cls = "bad" if r["days_left"] <= 30 else "warn" if r["days_left"] <= 180 else "in"
        seen = ""
        if r["dismissable"]:
            seen = (f"<form method=post action='/vault' class=inline>{_hidden(csrf, do='seen', id=d.id, stage=r['stage'])}"
                    "<button type=submit class=link>Got it</button></form>")
        when = f"expired {_d(d.expires_on)}" if r["days_left"] < 0 else \
            f"expires {_d(d.expires_on)}, {_left(r['days_left'])}"
        pill = "Expired" if r["days_left"] < 0 else f"{E(r['stage_label'])} out"
        items.append(f"<li><b>{E(d.title)}</b><br><span class=muted>{E(vault.person_name(d.person))} · {when}</span>"
                     f"<div class=end><span class='pill {'bad' if r['days_left'] < 0 else cls}'>{pill}</span>{seen}</div>"
                     "</li>")
    return ("<section class='card panel' id=expiring><h2>Expiring</h2>"
            "<p class=muted>Reminders come a year, 9 months and 6 months before; mark each one seen. From 3 months "
            f"they stay on Today until renewed.</p><ul class='plain vlist stacked'>{''.join(items)}</ul></section>")


def people_card(vault: Vault, csrf: str) -> str:
    rows = []
    counts: dict[str, int] = {}
    for d in vault.list():
        counts[d.person] = counts.get(d.person, 0) + 1
    for p in vault.people():
        n = counts.get(p.id, 0)
        if p.id == ME:
            label = f"You{' · ' + E(p.name) if p.name else ''}"
        else:
            label = f"{E(p.name)} <span class=muted>· {E(p.relation)}</span>"
        rm = ""
        if p.id != ME and not n:
            rm = (f"<form method=post action='/vault' class=inline>{_hidden(csrf, do='person_remove', id=p.id)}"
                  "<button type=submit class=link>Remove</button></form>")
        rows.append(f"<li><div><a href='/vault?who={quote(p.id)}'>{label}</a></div>"
                    f"<div class=end><span class=muted>{n} doc{'s' if n != 1 else ''}</span>{rm}</div></li>")
    me = next(p for p in vault.people() if p.id == ME)
    rel = "".join(f"<option value='{r}'>{r.capitalize()}</option>" for r in RELATIONS if r != "me")
    return ("<section class='card panel family'><h2>Family</h2>"
            "<p class=muted>Each person gets their own folders. Names printed in a document decide whose it is, "
            f"so add names as they appear on passports and certificates.</p><ul class='plain vlist'>{''.join(rows)}</ul>"
            "<details><summary>Add a family member</summary>"
            f"<form method=post action='/vault' class=stack>{_hidden(csrf, do='person_add')}"
            "<label>Full name <input type=text name=name maxlength=60 required placeholder='Name as on their passport'>"
            "</label>"
            f"<label>Relation <select name=relation>{rel}</select></label>"
            "<label>Other spellings (optional) <input type=text name=aliases maxlength=180 "
            "placeholder='Comma-separated, e.g. a maiden name'></label>"
            "<button type=submit class=ok>Add</button></form></details>"
            "<details><summary>Your name on documents</summary>"
            f"<form method=post action='/vault' class=stack>{_hidden(csrf, do='me')}"
            f"<label>Full name <input type=text name=name maxlength=60 value='{E(me.name)}'></label>"
            f"<label>Other spellings <input type=text name=aliases maxlength=180 value='{E(', '.join(me.aliases))}'>"
            "</label><button type=submit class=ok>Save</button></form></details></section>")


def _doc_row(vault: Vault, d: Document, csrf: str, today: date) -> str:
    exp = ""
    if d.expires_on:
        left = (date.fromisoformat(d.expires_on) - today).days
        cls = "bad" if left <= 30 else "warn" if left <= 180 else "muted"
        exp = f"<span class='pill {cls}'>{'Expired' if left < 0 else 'Expires'} {_d(d.expires_on)}</span>"
    check = "<span class='pill warn'>Check</span>" if d.filed_via.endswith("/default") or d.filed_via.startswith(
        "default/") else ""
    kinds = T3_KINDS if d.tier == "T3" else T2_KINDS
    kopts = "".join(f"<option value='{k}'{' selected' if k == d.kind else ''}>{E(KIND_LABELS[k])}</option>"
                    for k in kinds)
    popts = "".join(f"<option value='{E(p.id)}'{' selected' if p.id == d.person else ''}>"
                    f"{E(vault.person_name(p.id))}</option>" for p in vault.people())
    hint = f" · ends {E(d.number_hint[-3:])}" if d.number_hint else ""
    return (f"<li class=doc><div class=dmain><b>{E(d.title)}</b> {check}<br><span class=muted>"
            f"{E(KIND_LABELS.get(d.kind, d.kind))} · {E(vault.person_name(d.person))}{hint} · added "
            f"{_d(d.added_at[:10])}</span></div><div class=end>{exp}</div>"
            "<details class=edit><summary>Edit</summary>"
            f"<form method=post action='/vault' class=stack>{_hidden(csrf, do='refile', id=d.id)}"
            f"<label>Title <input type=text name=title maxlength=120 value='{E(d.title)}'></label>"
            f"<label>Whose <select name=person>{popts}</select></label>"
            f"<label>Kind (sets the folder) <select name=kind>{kopts}</select></label>"
            f"<label>Expires <input type=date name=expires value='{E(d.expires_on or '')}'></label>"
            "<button type=submit class=ok>Save</button></form>"
            f"<form method=post action='/vault' class=inline>{_hidden(csrf, do='copy', id=d.id)}"
            "<button type=submit class=link>Get a copy (approve with your code)</button></form></details></li>")


def folders_card(vault: Vault, csrf: str, today: date, who: str, folder: str) -> str:
    docs = vault.list(person=who or None)
    tabs = "<a href='/vault#folders'" + (" aria-current=page" if not who else "") + ">Everyone</a>" + "".join(
        f"<a href='/vault?who={quote(p.id)}#folders'{' aria-current=page' if p.id == who else ''}>"
        f"{E(vault.person_name(p.id))}</a>" for p in vault.people())
    by: dict[str, list[Document]] = {}
    for d in docs:
        by.setdefault(folder_for(d.kind), []).append(d)
    q = f"who={quote(who)}&amp;" if who else ""
    tiles = "".join(
        f"<a class='ftile{' on' if f == folder else ''}' href='/vault?{q}folder={f}#folders'>"
        f"<b>{E(lbl)}</b><span class=muted>{len(by.get(f, []))}</span></a>"
        for f, lbl, _ in FOLDERS if by.get(f) or f == folder)
    if not docs:
        body = ("<p class=muted>Nothing here yet. Add documents above; they're sorted into Identity, Health, "
                "Insurance, Money and tax, Education, Work, Home and vehicle, Legal, Travel and more.</p>")
    else:
        shown = by.get(folder, []) if folder else sorted(docs, key=lambda d: d.added_at, reverse=True)[:12]
        head = (dict((f, lbl) for f, lbl, _ in FOLDERS).get(folder, "") if folder else "Recently added")
        rows = "".join(_doc_row(vault, d, csrf, today) for d in shown) or "<li class=muted>Empty.</li>"
        body = (f"<div class=ftiles>{tiles}</div><h3>{E(head)}</h3><ul class='plain vlist docs'>{rows}</ul>")
    return (f"<section class='card panel' id=folders><h2>Folders</h2><nav class=seg aria-label=Person>{tabs}</nav>"
            f"{body}</section>")


def render(vault: Vault, csrf: str, today: date, who: str = "", folder: str = "", msg: str = "",
           last_run: list[dict] | None = None) -> str:
    who = who if who in vault.person_ids() else ""
    folder = folder if folder in {f for f, _, _ in FOLDERS} else ""
    docs = vault.list()
    flash = f"<p class=flash role=status>{E(msg)}</p>" if msg else ""
    filed = ""
    if last_run:
        lines = []
        for r in last_run[:10]:
            if r.get("error"):
                lines.append(f"<li><b>{E(r['file'])}</b> <span class='pill bad'>Not filed</span><br>"
                             f"<span class=muted>{E(r['error'])}</span></li>")
            else:
                who_s = E(vault.person_name(r.get("person") or ME))
                guess = " <span class='pill warn'>Check whose</span>" if r.get("person_via") == "default" else ""
                exp = f" · expires {_d(r['expires_on'])}" if r.get("expires_on") else ""
                lines.append(f"<li><b>{E(r.get('title') or r['file'])}</b>{guess}<br><span class=muted>"
                             f"{E(r.get('folder') or '')} · {who_s}{exp}</span></li>")
        filed = f"<section class='card panel filed'><h2>Just filed</h2><ul class='plain vlist'>{''.join(lines)}</ul></section>"
    people_n = len(vault.people())
    lede = (f"{len(docs)} document{'s' if len(docs) != 1 else ''} for {people_n} "
            f"{'people' if people_n != 1 else 'person'}. Encrypted on this Mac; nothing here goes online.")
    return ("<main class='prose wide vault'><h1>Vault</h1>"
            f"<p class=lede>{lede}</p>{flash}<div class=cols><div class=main>{drop_card(vault, csrf, who)}{filed}"
            f"{folders_card(vault, csrf, today, who, folder)}</div><div class=side>"
            f"{reminders_card(vault, csrf, today)}{people_card(vault, csrf)}</div></div></main>")


__all__ = ["ASK_STAGES", "render"]
