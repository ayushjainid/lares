"""Pages for setup without typing: the Setup checklist, Money set-up suggestions and batch review."""

from __future__ import annotations

from html import escape as E

from . import money_page as MP
from .finance.batch import Group
from .finance.setup import Suggestion as FinSuggestion
from .onboard import UPLOAD_KINDS, Step
from .suggest import Suggestion


def _pretty(account: str) -> str:
    return account.split(":", 1)[1].replace(":", " · ") if ":" in account else account


def _usd(x) -> str:
    return f"${x:,.2f}"


def checklist_page(steps: list[Step], csrf: str, last: dict, suggestions: list[Suggestion], proposed_clothes: int,
                   findings, msg: str = "") -> str:
    done = sum(s.done for s in steps if not s.optional)
    need = sum(1 for s in steps if not s.optional)
    rows = []
    for s in steps:
        mark = "<span class='chk on' aria-label=Done>✓</span>" if s.done else "<span class=chk aria-label='To do'></span>"
        act = ""
        if not s.done and s.action:
            act = f'<a class=btn href="{E(s.action)}">Open</a>'
        elif not s.done and s.command:
            act = f"<code class=cmd>{E(s.command)}</code>"
        opt = " <span class=muted>optional</span>" if s.optional else ""
        rows.append(f"<li class='step{' done' if s.done else ''}'>{mark}<div class=grow><b>{E(s.title)}</b>{opt}"
                    f"<p class=meta>{E(s.detail)}</p></div>{act}</li>")
    parts = ["<main class='prose setup'><h1>Setup</h1>",
             f"<p class=lede>{done} of {need} essentials done. Drop files below and Lares files them on this Mac; "
             "you only confirm what it isn't sure of.</p>"]
    if msg:
        parts.append(f"<div class=flash role=status>{E(msg)}</div>")
    problems = [f for f in findings if f.level in ("warn", "alert")]
    if problems:
        items = "".join(f"<li><b>{E(f.name)}</b> {E(f.detail)}" + (f" <code class=cmd>{E(f.fix)}</code>" if f.fix else "")
                        + "</li>" for f in problems)
        parts.append("<section class='card warn'><div class=grow><h3>Needs a fix</h3>"
                     f"<ul class=plain>{items}</ul></div></section>")
    parts.append(f"<section class=card><div class=grow><h3>Checklist</h3><ol class=steps>{''.join(rows)}</ol></div></section>")
    opts = "".join(f"<option value={k}>{label}</option>" for k, label in (
        ("statement", "Bank or card statement (CSV, PDF)"), ("document", "Document (PDF, photo, scan)"),
        ("clothes", "Photos of clothes"), ("contacts", "Contacts export (.vcf)")))
    accept = ",".join(sorted({s for _, sfx, _ in UPLOAD_KINDS.values() for s in sfx}))
    parts.append(
        "<section class=card id=add><div class=grow><h3>Add files</h3>"
        "<p class=muted>Read on this Mac by code and your local model, never sent anywhere. Statements go into the "
        "ledger, documents into the encrypted vault, clothes photos become wardrobe items you confirm.</p>"
        "<form method=post action=/setup/upload enctype=multipart/form-data class=upload>"
        f"<input type=hidden name=csrf value='{E(csrf)}'>"
        f"<label>What is it <select name=kind>{opts}</select></label>"
        f"<label>Files <input type=file name=file multiple accept='{accept}'></label>"
        "<button type=submit class=primary>Add and file</button></form></div></section>")
    if last:
        lines = []
        for r in last.get("statements", []):
            lines.append(f"<li>{E(r['file'])}: " + (E(r["error"]) if r["error"] else
                         f"{r['new']} new into {E(_pretty(r['account']))}, {r['guessed']} categorized, "
                         f"{r['review']} to review" + (f", {r['dropped']} unverifiable rows dropped" if r["dropped"] else ""))
                         + "</li>")
        for r in last.get("documents", []):
            lines.append(f"<li>{E(r['file'])}: " + (E(r["error"]) if r["error"] else f"filed as {E(r['kind'].replace('_', ' '))}"
                         + (f", expires {E(r['expires_on'])}" if r["expires_on"] else "")
                         + (f", {r['lab_rows']} lab values" if r["lab_rows"] else "")) + "</li>")
        lines += [f"<li>{E(x)}</li>" for x in last.get("clothes", [])]
        if last.get("guessed") or last.get("flagged"):
            lines.append(f"<li>Categories: {last.get('guessed', 0)} booked, {last.get('flagged', 0)} to review</li>")
        if lines:
            when = E(str(last.get("at", ""))[:16].replace("T", " "))
            parts.append(f"<section class=card><div class=grow><h3>Last run</h3><p class=muted>{when}</p>"
                         f"<ul class=plain>{''.join(lines)}</ul></div></section>")
    if proposed_clothes:
        parts.append("<section class=card><div class=grow><h3>Clothes from photos</h3>"
                     f"<p class=muted>{proposed_clothes} item(s) described by your local vision model.</p></div>"
                     "<form method=post action=/setup/clothes>"
                     f"<input type=hidden name=csrf value='{E(csrf)}'>"
                     "<button type=submit>Add to wardrobe</button></form></section>")
    if suggestions:
        items = []
        for s in suggestions[:40]:
            items.append(
                f"<li><div class=grow><b>{E(s.title)}</b><p class=meta>{E(s.detail)}</p></div>"
                f"<form method=post action=/setup/suggest><input type=hidden name=csrf value='{E(csrf)}'>"
                f"<input type=hidden name=id value='{E(s.id)}'>"
                "<button name=do value=accept>Add</button> <button name=do value=dismiss class=quiet>Not now</button>"
                "</form></li>")
        parts.append("<section class=card id=suggest><div class=grow><h3>Suggestions</h3>"
                     "<p class=muted>From your emails, contacts export and approved memories. Nothing is saved until "
                     f"you add it.</p><ul class=sugg>{''.join(items)}</ul></div></section>")
    parts.append("</main>")
    return "".join(parts)


def finance_setup_page(sugg: list[FinSuggestion], csrf: str, review: int, msg: str = "") -> str:
    parts = [MP.sidebar("/finance/setup", review),
             MP.head("Set up", "Suggested from your transactions")]
    if msg:
        parts.append(f"<div class=flash role=status>{E(msg)}</div>")
    if not sugg:
        parts.append(MP.card("All set", "<p class=muted>No suggestions right now. New ones appear after imports.</p>"))
        return "".join(parts)
    rows = []
    for s in sugg:
        editable = s.kind in ("budget", "debt")
        val = s.values.get("amount") or s.values.get("payment") or ""
        field = (f"<input type=text class=num name='amt_{E(s.id)}' value='{E(val)}' inputmode=decimal "
                 f"aria-label='Amount for {E(s.title)}'>"
                 if editable else "")
        label = {"budget": "Monthly budget", "card": "Card", "debt": "Payment"}[s.kind]
        rows.append(f"<tr><td><input type=checkbox name=id value='{E(s.id)}' checked aria-label='Use {E(s.title)}'></td>"
                    f"<th scope=row>{E(s.title)}<small class=muted> {E(s.detail)}</small></th>"
                    f"<td>{label}</td><td class=a>{field}</td></tr>")
    parts.append(MP.card("Suggestions", "<form method=post action=/finance/setup>"
                         f"<input type=hidden name=csrf value='{E(csrf)}'>"
                         "<table class=btable><thead><tr><th></th><th>What</th><th>Kind</th><th class=a>Amount</th></tr></thead>"
                         f"<tbody>{''.join(rows)}</tbody></table>"
                         "<p><button type=submit class=primary>Use ticked</button></p></form>",
                         sub="Untick any you don't want; edit amounts first"))
    return "".join(parts)


def _group_row(g: Group, i: int, categories: list[str], kind: str) -> str:
    current = g.current or (g.options[0] if g.options else "")
    opts = [f"<option value=''{' selected' if not current else ''}>Choose…</option>"]
    for c in categories:
        if c.startswith("Income:") != g.incoming:
            continue
        opts.append(f"<option value='{E(c)}'{' selected' if c == current else ''}>{E(_pretty(c))}</option>")
    tag = " <span class=pill>guess</span>" if g.guessed and kind == "pending" else ""
    ids = E(",".join(g.ids[:200]))
    return (f"<tr><th scope=row>{E(g.label)}{tag}<small class=muted> {g.count} × · {_usd(g.total)}</small></th>"
            f"<td><input type=hidden name='ids_{i}' value='{ids}'><input type=hidden name='p_{i}' value='{E(g.label)}'>"
            f"<input type=hidden name='cur_{i}' value='{E(g.current if kind == 'guessed' else '')}'>"
            f"<select name='cat_{i}' aria-label='Category for {E(g.label)}'>{''.join(opts)}</select></td></tr>")


def review_page(pending: list[Group], guessed: list[Group], categories: list[str], csrf: str, review: int,
                msg: str = "") -> str:
    parts = [MP.sidebar("/finance/review", review),
             MP.head("Review", "One row per merchant; your choice is remembered for future imports")]
    if msg:
        parts.append(f"<div class=flash role=status>{E(msg)}</div>")
    if not pending and not guessed:
        parts.append(MP.card("Nothing to review", "<p class=muted>Every transaction has a category.</p>"))
        return "".join(parts)
    n = 0

    def form(groups: list[Group], kind: str, button: str) -> str:
        nonlocal n
        rows = []
        for g in groups[:150]:
            rows.append(_group_row(g, n, categories, kind))
            n += 1
        return ("<form method=post action=/finance/review>"
                f"<input type=hidden name=csrf value='{E(csrf)}'><input type=hidden name=n value={n}>"
                f"<table class='btable review'><tbody>{''.join(rows)}</tbody></table>"
                f"<p><button type=submit class=primary>{button}</button></p></form>")
    if pending:
        parts.append(MP.card("Waiting for a category", form(pending, "pending", "Save all"),
                             sub=f"{sum(g.count for g in pending)} transactions from {len(pending)} merchants"))
    if guessed:
        start = n
        body = form(guessed, "guessed", "Save changes")
        body = body.replace("<input type=hidden name=n value=", f"<input type=hidden name=start value={start}>"
                            "<input type=hidden name=n value=", 1)
        parts.append(MP.card("Categorized by your local model", body, sub="Last 45 days; change any that are wrong"))
    return "".join(parts)
