"""HTML for the weekly check-in form (served by the approvals page; no JavaScript)."""

from __future__ import annotations

import html

from . import wellbeing as B


def _radios(name: str, labels, checked: int | None = None) -> str:
    return "".join(
        f'<label class=opt><input type=radio name={name} value={i} required{" checked" if checked == i else ""}> '
        f"{html.escape(lbl)}</label>" for i, lbl in enumerate(labels))


def render_form(csrf: str, week: str) -> str:
    parts = [f"<h1>Weekly check-in</h1><p class=muted>Week of {html.escape(week)} · about 90 seconds. "
             "Answers stay on your Mac; the assistant only sees the scores.</p>",
             '<form method=post action="/checkin">', f'<input type=hidden name=csrf value="{csrf}">',
             "<h2>In the past week…</h2>"]
    for key, q in B.CBI_ITEMS:
        parts.append(f"<fieldset class=card><legend>{html.escape(q)}</legend>{_radios(key, B.FREQ)}</fieldset>")
    parts.append("<h2>Dating</h2><p class=muted>Skip this section if you're not dating right now.</p>")
    for key, q, _ in B.DATING_ITEMS:
        opts = "".join(f'<label class=opt><input type=radio name={key} value={i}> {html.escape(lbl)}</label>'
                       for i, lbl in enumerate(B.FREQ))
        parts.append(f"<fieldset class=card><legend>{html.escape(q)}</legend>{opts}</fieldset>")
    for key, label in B.COUNT_FIELDS:
        parts.append(f'<label class=num>{html.escape(label)} <input type=number name={key} min=0 max=1440></label>')
    parts.append('<label class=num>How did dates leave you, on average? (-2 drained … +2 energised) '
                 '<input type=number name=energy_after min=-2 max=2 step=0.5></label>')
    parts.append("<h2>Over the last 2 weeks, how often have you been bothered by…</h2>")
    for key, q in B.PHQ_ITEMS:
        parts.append(f"<fieldset class=card><legend>{html.escape(q)}</legend>{_radios(key, B.PHQ_SCALE)}</fieldset>")
    parts.append('<label class=num>Best moment (optional) <input type=text name=best maxlength=200></label>'
                 '<label class=num>Hardest moment (optional) <input type=text name=worst maxlength=200></label>'
                 '<p><button class=ok type=submit>Save check-in</button></p></form>')
    parts.append(f"<p class=muted>{html.escape(B.SAFETY)}</p>")
    return "".join(parts)


def parse_form(form) -> dict:
    out = {}
    for key in [k for k, _ in B.CBI_ITEMS] + [k for k, *_ in B.DATING_ITEMS] + [k for k, _ in B.PHQ_ITEMS] + \
            [k for k, _ in B.COUNT_FIELDS] + ["energy_after", "best", "worst"]:
        v = form.get(key)
        if v not in (None, ""):
            out[key] = str(v)[:200]
    return out


def render_result(scores: dict, assessment: dict) -> str:
    rows = [("Burnout (CBI personal, 0-100)", scores.get("cbi")), ("Dating strain (0-100)", scores.get("dating")),
            ("PHQ-2 (0-6)", scores.get("phq2")), ("GAD-2 (0-6)", scores.get("gad2"))]
    table = "".join(f"<li>{html.escape(k)}: <b>{'-' if v is None else html.escape(str(v))}</b></li>" for k, v in rows)
    drivers = "".join(f"<li>{html.escape(d)}</li>" for d in assessment.get("drivers", []))
    note = assessment.get("safety_note")
    return (f"<h1>Saved</h1><div class=card><div class=amt>Status: {html.escape(assessment['status'])}</div>"
            f"<ul>{table}</ul>{'<p>What stood out:</p><ul>' + drivers + '</ul>' if drivers else ''}</div>"
            + (f"<div class=flash>{html.escape(note)}</div>" if note else "")
            + '<p><a href="/">Back to approvals</a></p>')
