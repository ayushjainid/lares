"""HTML for the Health tab: Checkups (yearly lab reports) and Medicines. Code computes; nothing is sent anywhere."""

from __future__ import annotations

import html
from datetime import date
from urllib.parse import quote

from ..config import Settings
from . import analysis as H
from . import care as CARE
from . import catalog as C
from .store import HealthStore

E = html.escape
TIER = {"critical": ("Contact your clinician or lab soon", "bad"), "out_of_range": ("Outside the lab's range", "bad"),
        "notable_change": ("Changed more than normal variation", "warn"), "drift": ("Steady drift", "warn")}
STATUS = {"overdue": ("Overdue", "bad"), "due_soon": ("Due soon", "warn"), "never_recorded": ("No date yet", "muted"),
          "booked": ("Booked", "in"), "ok": ("On track", "in")}


def _d(s: str | None) -> str:
    return date.fromisoformat(s[:10]).strftime("%-d %b %Y") if s else "–"


def _tests(store: HealthStore) -> list[dict]:
    seen: dict[str, dict] = {}
    for r in store.labs():
        key = r["analyte"] or r["test_name"]
        e = seen.setdefault(key, {"key": key, "name": C.CATALOG[key].name if key in C.CATALOG else r["test_name"],
                                  "rows": []})
        e["rows"].append(r)
    return sorted(seen.values(), key=lambda x: x["name"].lower())


def _range(r) -> str:
    lo, hi = r["ref_low"], r["ref_high"]
    if lo is not None and hi is not None:
        return f"{lo}–{hi}"
    if hi is not None:
        return f"≤ {hi}"
    if lo is not None:
        return f"≥ {lo}"
    return "–"


def _spark(values: list[float]) -> str:
    if len(values) < 2:
        return ""
    lo, hi = min(values), max(values)
    span = (hi - lo) or 1
    pts = " ".join(f"{i * 60 / (len(values) - 1):.1f},{18 - (v - lo) / span * 16:.1f}" for i, v in enumerate(values))
    return (f"<svg class=spark viewBox='0 0 60 20' width=60 height=20 aria-hidden=true>"
            f"<polyline points='{pts}' fill=none stroke=currentColor stroke-width=1.5 /></svg>")


def checkups(settings: Settings, csrf: str, today: date, test: str = "", msg: str = "") -> str:
    store = HealthStore(settings.health_db_path)
    tests = _tests(store)
    flash = f"<p class=flash role=status>{E(msg)}</p>" if msg else ""
    dates = sorted({r["collected_on"] for t in tests for r in t["rows"]})
    head = (f"<p class=lede>{len(dates)} report{'s' if len(dates) != 1 else ''} · {len(tests)} tests · latest "
            f"{_d(dates[-1])}</p>" if dates else
            "<p class=lede>Add your yearly checkup report and Lares reads the results into one place.</p>")

    flags = H.lab_flags(store)
    if flags:
        rows = "".join(
            f"<tr><th scope=row><a href='/health?test={quote(f.analyte)}#history'>{E(f.name)}</a></th>"
            f"<td class=a>{E(f.value)} {E(f.unit)}</td><td class=d>{_d(f.date)}</td>"
            f"<td class=why><span class='pill {TIER.get(f.tier, ('', 'muted'))[1]}'>{E(TIER.get(f.tier, (f.tier,))[0])}</span>"
            f"<br><span class=muted>{E(f.detail)}</span></td></tr>" for f in flags)
        flag_card = ("<section class='card panel'><h2>Worth discussing</h2><div class=tscroll><table class='htable flags'><thead><tr><th>Test</th>"  # noqa: E501
                     "<th class=a>Latest</th><th>Date</th><th>Why</th></tr></thead>"
                     f"<tbody>{rows}</tbody></table></div><p class=muted>{E(H.DISCLAIMER)} "
                     "<a href='/prep/visit'>Make a visit pack</a></p></section>")
    elif tests:
        flag_card = ("<section class='card panel'><h2>Worth discussing</h2><p>Nothing flagged: every latest result "
                     "is inside the lab's range and no change is beyond normal variation.</p></section>")
    else:
        flag_card = ""

    hist = ""
    if test:
        h = H.lab_history(store, test)
        if h["results"]:
            rws = "".join(
                f"<tr><td class=d>{_d(r['date'])}</td><td class=a>{E(str(r['value']))}</td>"
                f"<td class='muted rng'>{E(_range({'ref_low': r['ref_low'], 'ref_high': r['ref_high']}))}</td>"
                f"<td>{E(r['lab_flag'] or '')}</td><td class=muted>{E(r['lab'] or '')}</td></tr>"
                for r in reversed(h["results"]))
            rcv = (f" A change of more than {h['rcv_pct']:.0f}% is beyond normal day-to-day variation."
                   if h.get("rcv_pct") else "")
            hist = (f"<section class='card panel' id=history><h2>{E(h['name'])}</h2>"
                    f"<p class=muted>In {E(h['unit'] or 'the lab’s unit')}.{rcv}</p>"
                    "<div class=tscroll><table class=htable><thead><tr><th>Date</th><th class=a>Value</th><th>Lab range</th><th>Flag</th>"  # noqa: E501
                    f"<th>Lab</th></tr></thead><tbody>{rws}</tbody></table></div></section>")

    if tests:
        rows = []
        for t in tests:
            last = t["rows"][-1]
            vals = []
            for r in t["rows"]:
                try:
                    vals.append(float(r["value"]))
                except (TypeError, ValueError):
                    pass
            flag = f" <span class='pill bad'>{E(last['lab_flag'])}</span>" if last["lab_flag"] else ""
            rows.append(f"<tr><th scope=row><a href='/health?test={quote(t['key'])}#history'>{E(t['name'])}</a></th>"
                        f"<td class=a>{E(str(last['value']))} <span class=muted>{E(last['unit'] or '')}</span>{flag}</td>"
                        f"<td class='muted rng'>{E(_range(last))}</td><td class=d>{_d(last['collected_on'])}</td>"
                        f"<td class=sp>{_spark(vals)}</td></tr>")
        all_card = ("<section class='card panel'><h2>All results</h2><div class=tscroll><table class=htable><thead><tr><th>Test</th>"  # noqa: E501
                    "<th class=a>Latest</th><th>Lab range</th><th>Date</th><th><span class=sr>Trend</span></th></tr>"
                    f"</thead><tbody>{''.join(rows)}</tbody></table></div></section>")
    else:
        all_card = ""

    sched = CARE.schedule(settings.care_path, settings.health_db_path, today)
    visits = [i for i in sched["items"] if i["kind"] == "checkup"]
    if visits:
        lis = "".join(
            f"<li><span><b>{E(i['name'])}</b><br><span class=muted>last {_d(i['last'])} · next "
            f"{_d(i['booked_for'] or i['due'])}</span></span>"
            f"<span class='pill {STATUS[i['status']][1]}'>{STATUS[i['status']][0]}</span></li>" for i in visits)
        visit_card = (f"<section class='card panel'><h2>Checkups</h2><ul class='plain hlist'>{lis}</ul>"
                      f"<p class=muted>{E(sched['note'])}</p></section>")
    else:
        visit_card = ("<section class='card panel'><h2>Checkups</h2><p class=muted>List your checkups in care.toml "
                      "(name, last date, every how many months) and Lares shows when each is due.</p></section>")

    upload = ("<section class='card panel'><h2>Add a report</h2><p class=muted>A lab report PDF, a lab CSV or a FHIR "
              "JSON export. It's read on this Mac by code and your local model; nothing leaves.</p>"
              "<form method=post action='/health/report' enctype='multipart/form-data' class=hupload>"
              f"<input type=hidden name=csrf value='{csrf}'>"
              "<input type=file name=file accept='.pdf,.csv,.json,application/pdf,text/csv,application/json' required>"
              "<label>Collection date, if the report doesn't show one <input type=date name=date></label>"
              "<button type=submit>Read report</button></form></section>")

    return ("<main class='prose wide health'><h1>Checkups</h1>" + head + flash
            + "<div class=cols><div class=main>" + flag_card + hist + all_card
            + "</div><div class=side>" + visit_card + upload + "</div></div></main>")


def _expected(e: dict) -> str:
    """The class's expectation, with a catalog key such as 'vitamin_d' shown by its name."""
    text = e.get("expected", "")
    for key, a in C.CATALOG.items():
        text = text.replace(f"in {key} ", f"in {a.name} ")
    return text


def medicines(settings: Settings, today: date) -> str:
    store = HealthStore(settings.health_db_path)
    try:
        meds = H.load_medications(settings.medications_path)
        problem = ""
    except H.MedConfigError as exc:
        meds, problem = [], str(exc)
    eff = {m["medication"]: m for m in H.medication_efficacy(store, meds, today)}
    sched = CARE.schedule(settings.care_path, settings.health_db_path, today)
    refills = {i["name"].lower(): i for i in sched["items"] if i["kind"] == "refill"}
    label = {"responding_as_expected": ("Responding as expected", "in"), "no_clear_change": ("No clear change yet", "warn"),
             "changed": ("Changed beyond noise", "in"), "in_target_range": ("In target range", "in"),
             "out_of_target_range": ("Outside target range", "warn"), "recheck_due": ("Recheck due", "warn"),
             "waiting": ("Too early to tell", "muted"), "superseded": ("Earlier dose", "muted"),
             "no_baseline": ("No result before the start", "muted"), "no_mapping": ("No test linked", "muted"),
             "no_reference_range": ("No range to compare", "muted")}
    cards = []
    for m in meds:
        e = eff.get(m.name, {})
        current = m.doses[-1]
        state = f"stopped {_d(m.stopped.isoformat())}" if m.stopped else f"{E(current[1])} since {_d(current[0].isoformat())}"
        periods = []
        for p in e.get("periods", []):
            lbl, cls = label.get(p.get("status", ""), (p.get("status", "").replace("_", " "), "muted"))
            detail = E(p.get("detail") or "")
            when = p.get("valid_recheck_from")
            wait = (f"<br><span class=muted>A fair recheck is from {_d(when)}.</span>"
                    if p.get("status") == "recheck_due" and when else "")
            periods.append(f"<li><span><b>{E(p.get('dose', ''))}</b> <span class=muted>· {E(p.get('change', ''))} "
                           f"{_d(p.get('date'))}</span><br>{detail}{wait}</span>"
                           f"<span class='pill {cls}'>{E(lbl)}</span></li>")
        r = refills.get(m.name.lower())
        refill = (f"<p>Next refill {_d(r['due'])} <span class='pill {STATUS[r['status']][1]}'>"
                  f"{STATUS[r['status']][0]}</span></p>" if r and r.get("due") else "")
        cards.append(f"<section class='card panel med'><h2>{E(m.name)}</h2><p class=muted>{state} · checked by "
                     f"{E(e.get('target_test') or 'no test')}</p>{refill}"
                     f"<p class=muted>What to look for: {E(_expected(e))}</p>"
                     f"<ul class='plain hlist'>{''.join(periods)}</ul></section>")
    if problem:
        body = f"<p class=flash>medications.toml has a problem: {E(problem)}</p>"
    elif not cards:
        body = ("<section class='card panel'><p>No medicines listed. Add each one to medications.toml with its "
                "start date and dose; Lares then checks your lab results before and after each change.</p></section>")
    else:
        body = "<div class=medgrid>" + "".join(cards) + "</div>"
    return ("<main class='prose wide health'><h1>Medicines</h1><p class=lede>Each medicine, its dose history, and "
            "whether the lab test it targets moved as expected.</p>" + body
            + f"<p class=muted>{E(H.DISCLAIMER)} Doses and changes are your clinician's call.</p></main>")
