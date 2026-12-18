"""One inbox on Today for everything that waits on a tap from the owner.

Collected by code from the queues Lares already keeps: files a background job couldn't finish,
merchants without a category, suggestions
(checkups, refills, birthdays, food), clothes proposed from photos and notes captured to sort. Each card
does one thing with one tap; nothing here sends anything off the Mac. Splits that wait for the owner's
code stay in "Needs you", because they need the code.
"""

from __future__ import annotations

import html
from dataclasses import dataclass, field
from datetime import date

from .config import Settings

E = html.escape
BACK = "/"  # forms posted from here come back to Today
SHOWN = 6


@dataclass
class Waiting:
    kind: str  # job | category | suggestion | clothes | notes
    area: str
    title: str
    detail: str = ""
    form: dict = field(default_factory=dict)  # hidden fields for the one-tap form
    action: str = ""  # form target
    choices: list[str] = field(default_factory=list)  # category options (first = best guess)
    link: str = ""


def _categories(settings: Settings, ledger) -> list[Waiting]:
    from .finance import batch
    out = []
    for g in batch.pending_groups(ledger, settings.finance_dir):
        opts = [o for o in ([g.current] if g.current else []) + list(g.options) if o]
        opts = list(dict.fromkeys(opts))[:6]
        if not opts:
            continue
        many = f"{g.count} purchases" if g.count != 1 else "1 purchase"
        out.append(Waiting("category", "Finance", f"Which category is {g.label}?",
                           f"{many}, ${g.total:,.2f}" + (" · best guess first" if g.current else ""),
                           {"start": "0", "n": "1", "cur_0": "", "ids_0": ",".join(g.ids[:200]), "p_0": g.label},
                           "/finance/review", opts))
        if len(out) >= 4:
            break
    return out


def _suggestions(settings: Settings, today: date) -> list[Waiting]:
    from .suggest import collect

    return [Waiting("suggestion", {"checkup": "Health", "refill": "Health", "person": "People",
                                   "food": "Journal"}.get(s.kind, "Inbox"), s.title, s.detail,
                    {"id": s.id}, "/setup/suggest") for s in collect(settings, today)[:4]]


def _clothes(settings: Settings) -> list[Waiting]:
    from .lifestyle.wardrobe_photos import proposed_path

    path = proposed_path(settings.wardrobe_path)
    try:
        n = path.read_text(encoding="utf-8").count("[[item]]") if path.exists() else 0
    except OSError:
        n = 0
    if not n:
        return []
    return [Waiting("clothes", "Travel", f"Add {n} item{'s' if n != 1 else ''} from your clothes photos",
                    "read on this Mac by your vision model", {}, "/setup/clothes", link="/setup")]


def _notes(settings: Settings, today: date) -> list[Waiting]:
    from .today import inbox

    return [Waiting("notes", "Inbox", i.title, "sort them from the command line or in Journal", link="/journal")
            for i in inbox(settings, today)]


def _jobs(settings: Settings) -> list[Waiting]:
    from . import joblog as J

    out = []
    for it in J.open_items(settings)[:4]:
        tries = f"tried {it.attempts} time{'s' if it.attempts != 1 else ''}"
        state = "stopped retrying" if it.parked else "will retry on the next run"
        out.append(Waiting("job", "Inbox", f"{J.LABELS.get(it.job, 'File')} didn't finish: {it.key}",
                           f"{it.reason} · {tries}, {state}", {"id": it.id}, "/jobs"))
    return out


def collect(settings: Settings, today: date, ledger=None) -> list[Waiting]:
    out: list[Waiting] = []
    for fn in (lambda: _jobs(settings), lambda: _categories(settings, ledger) if ledger is not None else [],
               lambda: _suggestions(settings, today), lambda: _clothes(settings), lambda: _notes(settings, today)):
        try:
            out += fn()
        except Exception:  # noqa: BLE001, S112 - one broken queue shouldn't hide the others
            continue
    return out


def _hidden(fields: dict, csrf: str) -> str:
    return (f"<input type=hidden name=csrf value='{E(csrf)}'><input type=hidden name=back value='{BACK}'>"
            + "".join(f"<input type=hidden name='{E(k)}' value='{E(str(v))}'>" for k, v in fields.items()))


def _card(w: Waiting, csrf: str, pretty) -> str:
    from . import ui

    head = (f"<div class=wtxt>{ui.mark(w.area, 9)}<p><strong>{E(w.title)}</strong>"
            + (f" <span class=muted>· {E(w.detail)}</span>" if w.detail else "") + "</p></div>")
    if w.kind == "category":
        opts = "".join(f"<option value='{E(o)}'>{E(pretty(o))}</option>" for o in w.choices)
        act = (f"<form method=post action='{w.action}' class=wact>{_hidden(w.form, csrf)}"
               f"<label class=sr for='c_{E(w.form['p_0'][:20])}'>Category</label>"
               f"<select name=cat_0 id='c_{E(w.form['p_0'][:20])}'>{opts}</select>"
               "<button class='btn primary sm'>Save</button></form>")
    elif w.kind == "suggestion":
        act = (f"<form method=post action='{w.action}' class=wact>{_hidden(w.form, csrf)}"
               "<button class='btn primary sm' name=do value=accept>Add</button>"
               "<button class='btn sm' name=do value=dismiss>Not now</button></form>")
    elif w.kind == "job":
        act = (f"<form method=post action='{w.action}' class=wact>{_hidden(w.form, csrf)}"
               "<button class='btn primary sm' name=do value=retry>Retry</button>"
               "<button class='btn sm' name=do value=dismiss>Dismiss</button></form>")
    elif w.kind == "clothes":
        act = (f"<form method=post action='{w.action}' class=wact>{_hidden(w.form, csrf)}"
               f"<button class='btn primary sm'>Add all</button><a class='btn sm' href='{w.link}'>Look first</a></form>")
    else:
        act = f"<div class=wact><a class='btn sm' href='{E(w.link)}'>Open</a></div>"
    return f"<li class=wcard>{head}{act}</li>"


def section(items: list[Waiting], csrf: str) -> str:
    if not items:
        return ""
    from .finance_page import pretty

    shown, more = items[:SHOWN], items[SHOWN:]
    body = "".join(_card(w, csrf, pretty) for w in shown)
    extra = (f"<details class=more><summary>{len(more)} more waiting</summary><ul class=wlist>"
             + "".join(_card(w, csrf, pretty) for w in more) + "</ul></details>") if more else ""
    return ("<section class=sec id=inbox><div class=sec-head><h2>Inbox</h2>"
            f"<span>{len(items)} to confirm</span></div><ul class=wlist>{body}</ul>{extra}</section>")


def back_to(form, default: str) -> str:
    """Where a one-tap form returns: Today when it came from there, else the page's own default."""
    return BACK if str(form.get("back", "")) == BACK else default
