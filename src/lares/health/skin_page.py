"""HTML for Skin & hair (served by the approvals app; no script needed)."""

from __future__ import annotations

import html
from datetime import date, timedelta
from urllib.parse import quote

from . import skincare as S

E = html.escape
SHORT = {"skin_overall": "Skin overall", "clear": "Clear", "hydrated": "Hydrated", "calm": "Calm",
         "hair_overall": "Hair overall", "scalp": "Scalp", "shedding": "Low shedding"}


def _slot_label(area: str, slot: str) -> str:
    return {(a, s): lbl for a, s, lbl in S.SLOTS}[(area, slot)]


def routine_card(store: S.SkinStore, csrf: str) -> str:
    steps = store.steps()
    groups = []
    for area, slot, label in S.SLOTS:
        rows = [s for s in steps if s.area == area and s.slot == slot]
        if not rows:
            continue
        items = "".join(
            f"<li><span><b>{E(s.product)}</b>{' <span class=muted>· ' + E(s.note) + '</span>' if s.note else ''}"
            f"</span><form method=post action='/health/skin'><input type=hidden name=csrf value='{csrf}'>"
            f"<input type=hidden name=do value=remove><input type=hidden name=id value='{E(s.id)}'>"
            f"<button class=link type=submit aria-label='Remove {E(s.product)}'>Remove</button></form></li>"
            for s in rows)
        groups.append(f"<h3>{E(label)}</h3><ol class=steps>{items}</ol>")
    body = "".join(groups) or ("<p class=muted>No routine yet. Add each step in the order you do it, "
                               "for example cleanser, serum, moisturiser, sunscreen.</p>")
    opts = "".join(f"<option value='{a}:{s}'>{E(lbl)}</option>" for a, s, lbl in S.SLOTS)
    add = (f"<form method=post action='/health/skin' class=addstep><input type=hidden name=csrf value='{csrf}'>"
           "<input type=hidden name=do value=add>"
           f"<label>When <select name=slot>{opts}</select></label>"
           "<label>Step or product <input type=text name=product maxlength=80 required placeholder='Gentle cleanser'></label>"
           "<label>Note (optional) <input type=text name=note maxlength=160 placeholder='2 pumps, damp skin'></label>"
           "<button type=submit>Add step</button></form>")
    return f"<section class='card panel routine'><h2>Your routine</h2>{body}{add}</section>"


def _radios(key: str, checked: int | None) -> str:
    return "".join(
        f"<label class=opt><input type=radio name={key} value={i}{' checked' if checked == i else ''}> {i}</label>"
        for i in range(1, 6))


def checkin_card(store: S.SkinStore, csrf: str, today: date, vault_ready: bool) -> str:
    week = S.week_of(today)
    have = store.checkin(week) or {"ratings": {}, "days_followed": None, "note": None}
    taken = {p["angle"] for p in store.photo_list() if p["week"] == week.isoformat()}
    parts = [f"<section class='card panel skincheck'><h2>This week's check-in</h2>"
             f"<p class=muted>Week of {week.strftime('%-d %b')}. 1 is poor, 5 is great. Skip anything that "
             f"doesn't apply. {'Saved; you can update it until Sunday.' if store.checkin(week) else ''}</p>",
             "<form method=post action='/health/skin' enctype='multipart/form-data'>"
             f"<input type=hidden name=csrf value='{csrf}'><input type=hidden name=do value=checkin>"]
    for area, title in (("skin", "Skin"), ("hair", "Hair")):
        parts.append(f"<h3>{title}</h3>")
        for key, label, a in S.RATINGS:
            if a == area:
                parts.append(f"<fieldset class=rate><legend>{E(label)}</legend>"
                             f"{_radios(key, have['ratings'].get(key))}</fieldset>")
    df = have["days_followed"]
    parts.append("<label class=num>Days you kept your routine this week "
                 f"<input type=number name=days min=0 max=7 value='{'' if df is None else df}'></label>")
    parts.append("<label class=num>Notes (optional) <textarea name=note maxlength=600 rows=2 "
                 f"placeholder='New moisturiser from Tuesday; slept badly'>{E(have['note'] or '')}</textarea></label>")
    if vault_ready:
        pics = "".join(
            f"<label class=pic>{E(lbl)}{' <span class=muted>(taken; a new one replaces it)</span>' if a in taken else ''}"
            f"<input type=file name='photo_{a}' accept='image/jpeg,image/png,image/webp,image/heic' capture=user>"
            "</label>" for a, lbl in S.ANGLES)
        parts.append("<h3>Photos (optional)</h3><p class=muted>Same light and distance each week makes the "
                     "comparison fair. Photos are encrypted on this Mac. Only your local model reads them; "
                     "nothing about them goes online.</p>"
                     f"<div class=pics>{pics}</div>")
    else:
        parts.append("<p class=muted>Photos need your document vault key, which encrypts them. Run "
                     "<code>uv run lares docs init-key</code> once, then reload.</p>")
    parts.append("<p><button class=ok type=submit>Save check-in</button></p></form></section>")
    return "".join(parts)


def trends_card(store: S.SkinStore, today: date) -> str:
    rows = store.checkins()
    if not rows:
        return ("<section class='card panel'><h2>How it's going</h2><p class=muted>Your first check-in starts the "
                "trend. After a few weeks this compares the last 4 weeks with the 4 before.</p></section>")
    t = S.trends(rows, today)
    lines = []
    for r in t:
        arrow = {"better": "↑ better", "worse": "↓ worse", "steady": "→ steady"}.get(r["direction"] or "", "")
        cls = {"better": "in", "worse": "bad"}.get(r["direction"] or "", "muted")
        prior = f"{r['prior_avg']}" if r["prior_avg"] is not None else "–"
        lines.append(f"<tr><th scope=row title='{E(r['label'])}'>"
                     f"{E(SHORT.get(r['key'], r['label']))}</th><td class=a>{r['recent_avg']}</td>"
                     f"<td class='a muted'>{prior}</td><td class='{cls}'>{arrow}</td></tr>")
    adh = S.adherence(rows, today)
    kept = (f"<p>Routine kept about <b>{adh['avg_days']}</b> of 7 days a week (last {adh['weeks']} check-ins).</p>"
            if adh else "")
    st = S.streak(rows, today)
    return ("<section class='card panel'><h2>How it's going</h2>"
            f"<p class=muted>{st} week{'s' if st != 1 else ''} in a row. Averages out of 5.</p>{kept}"
            "<table class=trend><thead><tr><th>Rating</th><th class=a>Last 4 wk</th><th class=a>4 before</th><th></th>"
            f"</tr></thead><tbody>{''.join(lines)}</tbody></table>"
            "<p class=muted>An arrow needs 2+ check-ins in both windows and a change of half a point.</p></section>")


def reading(note: dict | None, angle: str) -> str:
    """The local vision model's checked levels for one photo, as small lines under it."""
    if not note:
        return ""
    o = note["observations"]
    parts = [f"{E(lbl)}: {S.LEVELS[o[k]]}" for k, lbl in S.fields_for(angle)]
    qual = str(o.get("photo_quality", "good")).replace("_", " ")
    q = "" if qual == "good" else f"<br><span class=muted>Photo: {E(qual)}</span>"
    n = f"<br><span class=muted>{E(o['note'])}</span>" if o.get("note") else ""
    return f"<span class=reading>{'<br>'.join(parts)}{q}{n}</span>"


def photos_card(store: S.SkinStore, csrf: str, today: date, model: str) -> str:
    photos = store.photo_list()
    if not photos:
        return ""
    if not model:
        return ("<section class='card panel'><h2>What the photos show</h2><p class=muted>A local vision model can "
                "read your photos on this Mac and track redness, spots, dryness, shine and, for hair, scalp and "
                "flakes. Download one (<code>ollama pull qwen2.5vl:7b</code>) and set <code>skin_vision_model</code> "
                "under <code>[health]</code> in config.toml.</p></section>")
    notes = store.notes()
    unread = sum(1 for p in photos if p["id"] not in notes)
    changes = S.photo_changes(store, today)
    angles = dict(S.ANGLES)
    if changes:
        rows = "".join(
            f"<tr><th scope=row>{E(angles[c['angle']].replace('Face, ', '').capitalize())}: {E(c['label'].lower())}</th>"
            f"<td class=a>{S.LEVELS[c['then']]}</td><td class=a>{S.LEVELS[c['now']]}</td>"
            f"<td class='{ {'less': 'in', 'more': 'bad'}.get(c['change'], 'muted') }'>"
            f"{ {'less': '↓ less', 'more': '↑ more', 'steady': '→ same'}[c['change']] }</td></tr>" for c in changes)
        body = ("<table class=trend><thead><tr><th>Seen in photos</th><th class=a>4 wk ago</th><th class=a>Latest</th>"
                f"<th></th></tr></thead><tbody>{rows}</tbody></table>"
                "<p class=muted>Compares the latest clear photo from each angle with one about 4 weeks earlier. "
                "Light and distance change what a photo shows, so treat one step as noise.</p>")
    elif notes:
        body = "<p class=muted>Read so far, shown under each photo. A change needs clear photos about 4 weeks apart.</p>"
    else:
        body = "<p class=muted>Not read yet.</p>"
    button = (f"<form method=post action='/health/skin'><input type=hidden name=csrf value='{csrf}'>"
              "<input type=hidden name=do value=read><button type=submit class=link>"
              f"{'Read ' + str(unread) + ' new photo' + ('s' if unread != 1 else '') if unread else 'Read all again'}"
              "</button></form>")
    return (f"<section class='card panel'><h2>What the photos show</h2><p class=muted>Read on this Mac by "
            f"<code>{E(model)}</code>. It describes what's visible; it doesn't diagnose.</p>{body}{button}</section>")


def compare_card(store: S.SkinStore, today: date, angle: str, back: int) -> str:
    photos = store.photo_list()
    if not photos:
        return ""
    angle = angle if angle in S.ANGLE_KEYS else "front"
    mine = [p for p in photos if p["angle"] == angle]
    tabs = "".join(f"<a href='/health/skin?angle={a}&amp;back={back}#compare'"
                   f"{' aria-current=page' if a == angle else ''}>{E(lbl)}</a>" for a, lbl in S.ANGLES)
    backs = "".join(f"<a href='/health/skin?angle={angle}&amp;back={w}#compare'"
                    f"{' aria-current=page' if w == back else ''}>{w} weeks</a>" for w in (4, 8, 12))
    if not mine:
        body = "<p class=muted>No photos from this angle yet.</p>"
    else:
        latest = mine[-1]
        target = (date.fromisoformat(latest["week"]) - timedelta(weeks=back)).isoformat()
        earlier = [p for p in mine if p["week"] <= target]
        then = earlier[-1] if earlier else (mine[0] if mine[0]["id"] != latest["id"] else None)

        notes = store.notes()

        def fig(p, cap):
            wk = date.fromisoformat(p["week"]).strftime("%-d %b %Y")
            return (f"<figure><img src='/health/skin/photo/{quote(p['id'])}' alt='{E(cap)}, week of {wk}' "
                    f"loading=lazy><figcaption>{E(cap)} · week of {wk}{reading(notes.get(p['id']), p['angle'])}"
                    "</figcaption></figure>")
        body = f"<div class=compare>{fig(then, 'Then') if then else ''}{fig(latest, 'Latest')}</div>"
        if not then:
            body += "<p class=muted>One photo so far; next week's gives you something to compare.</p>"
    return (f"<section class='card panel' id=compare><h2>Compare</h2><nav class=seg aria-label=Angle>{tabs}</nav>"
            f"<nav class=seg aria-label='How far back'>{backs}</nav>{body}</section>")


def history_card(store: S.SkinStore) -> str:
    rows = store.checkins()[-12:][::-1]
    if not rows:
        return ""
    pics = {}
    for p in store.photo_list():
        pics[p["week"]] = pics.get(p["week"], 0) + 1
    items = []
    for r in rows:
        wk = date.fromisoformat(r["week"]).strftime("%-d %b")
        rs = " · ".join(f"{E(SHORT[k])} {v}" for k, v in r["ratings"].items() if k in SHORT)
        extra = []
        if r["days_followed"] is not None:
            extra.append(f"routine {r['days_followed']}/7")
        if pics.get(r["week"]):
            extra.append(f"{pics[r['week']]} photo{'s' if pics[r['week']] != 1 else ''}")
        note = f"<br><span class=muted>{E(r['note'])}</span>" if r["note"] else ""
        items.append(f"<li><b>{wk}</b> <span class=muted>{' · '.join(extra)}</span><br>{rs}{note}</li>")
    return f"<section class='card panel'><h2>Past check-ins</h2><ul class=plain>{''.join(items)}</ul></section>"


def render(store: S.SkinStore, csrf: str, today: date, vault_ready: bool, angle: str = "front", back: int = 4,
           msg: str = "", vision_model: str = "") -> str:
    flash = f"<p class=flash role=status>{E(msg)}</p>" if msg else ""
    return ("<main class='prose wide skin'><h1>Skin &amp; hair</h1>"
            f"<p class=lede>Your routine, a weekly check-in, and how it's changing.</p>{flash}"
            "<div class=cols><div class=main>"
            f"{checkin_card(store, csrf, today, vault_ready)}{compare_card(store, today, angle, back)}"
            f"{history_card(store)}</div><div class=side>{trends_card(store, today)}"
            f"{photos_card(store, csrf, today, vision_model)}{routine_card(store, csrf)}"
            f"<section class='card panel'><h2>Good to know</h2><p class=muted>{E(S.DISCLAIMER)}</p></section>"
            "</div></div></main>")
