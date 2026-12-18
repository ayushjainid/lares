"""Lab flags and medication-efficacy checks. Deterministic; every number shows its working.

Flag tiers (most serious first):
  critical        beyond a critical limit, or the lab marked it critical: contact your clinician/lab
  out_of_range    outside the lab's own reference range (lab flag shown as given)
  notable_change  in range, but the change from your previous result exceeds the RCV
  drift           3+ results moving the same way whose total change exceeds the RCV
Medication efficacy compares a baseline before a start/dose change with the first result
after the guideline's earliest valid recheck, and never attributes earlier changes.

Output is information to discuss with a clinician, never advice to start, stop or
change a medicine.
"""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

from ..textsafe import clean_untrusted
from . import catalog as C
from .store import HealthStore

CRITICAL_LAB_FLAGS = {"HH", "LL", "AA", "CRIT", "CRITICAL", "C", "PANIC"}
ABNORMAL_LAB_FLAGS = {"H", "L", "A", "HIGH", "LOW", "ABNORMAL", "ABN"}
FASTING_SENSITIVE = {"triglycerides", "glucose", "ldl"}
DISCLAIMER = ("Information to discuss with your clinician, not medical advice. "
              "Never start, stop or change a medicine based on this.")


def theil_sen_per_year(points: list[tuple[date, float]]) -> float | None:
    slopes = []
    for i in range(len(points)):
        for j in range(i + 1, len(points)):
            dt = (points[j][0] - points[i][0]).days
            if dt:
                slopes.append((points[j][1] - points[i][1]) / dt * 365.25)
    if not slopes:
        return None
    slopes.sort()
    m = len(slopes) // 2
    return slopes[m] if len(slopes) % 2 else (slopes[m - 1] + slopes[m]) / 2


def pct_change(old: Decimal, new: Decimal) -> float | None:
    return None if old == 0 else round(float((new - old) / old * 100), 1)


# ---------------------------------------------------------------- lab flags

@dataclass
class LabFlag:
    analyte: str
    name: str
    tier: str
    date: str
    value: str
    unit: str
    detail: str
    lab_flag: str | None = None
    notes: list[str] = field(default_factory=list)


TIER_ORDER = {"critical": 0, "out_of_range": 1, "notable_change": 2, "drift": 3}


def lab_flags(store: HealthStore) -> list[LabFlag]:
    flags: list[LabFlag] = []
    rows = store.labs()
    by_key: dict[str, list] = {}
    for r in rows:
        by_key.setdefault(r["analyte"] or f"unmapped:{r['test_name']}", []).append(r)

    for key, series in by_key.items():
        last = series[-1]
        a = C.CATALOG.get(last["analyte"]) if last["analyte"] else None
        name = a.name if a else clean_untrusted(last["test_name"], 60)
        v = Decimal(last["value"])
        lab_flag = (last["lab_flag"] or "").upper() or None
        notes = []
        if a and a.key in FASTING_SENSITIVE and last["fasting"] == 0:
            notes.append("non-fasting sample: can raise this value")
        base = dict(analyte=a.key if a else key, name=name, date=last["collected_on"], value=last["value"],
                    unit=last["unit"], lab_flag=lab_flag, notes=notes)

        crit = (lab_flag in CRITICAL_LAB_FLAGS) or (a is not None and (
            (a.critical_low is not None and v < Decimal(str(a.critical_low))) or
            (a.critical_high is not None and v > Decimal(str(a.critical_high)))))
        lo = Decimal(last["ref_low"]) if last["ref_low"] else None
        hi = Decimal(last["ref_high"]) if last["ref_high"] else None
        if crit:
            flags.append(LabFlag(tier="critical", detail="Critical-range result: contact your clinician or the lab.",
                                 **base))
            continue
        if (lo is not None and v < lo) or (hi is not None and v > hi) or lab_flag in ABNORMAL_LAB_FLAGS:
            rng = f"{lo}–{hi}" if lo is not None and hi is not None else f"≤ {hi}" if hi is not None else f"≥ {lo}"
            side = "below" if lo is not None and v < lo else "above" if hi is not None and v > hi else "flagged"
            flags.append(LabFlag(tier="out_of_range", detail=f"{side} the lab's range {rng} {last['unit']}", **base))
            continue
        if a is None or a.cvi is None or len(series) < 2:
            continue
        rcv = C.rcv_percent(a)
        prev = series[-2]
        change = pct_change(Decimal(prev["value"]), v)
        if change is not None and abs(change) > rcv:
            flags.append(LabFlag(tier="notable_change",
                                 detail=f"{change:+.1f}% since {prev['collected_on']} ({prev['value']} → {last['value']}); "
                                        f"changes beyond ±{rcv}% are unlikely to be noise", **base))
            continue
        recent = series[-4:] if len(series) >= 4 else series
        if len(recent) >= 3:
            vals = [Decimal(r["value"]) for r in recent]
            diffs = [b - a_ for a_, b in zip(vals, vals[1:], strict=False)]
            monotonic = all(d > 0 for d in diffs) or all(d < 0 for d in diffs)
            total = pct_change(vals[0], vals[-1])
            if monotonic and total is not None and abs(total) > rcv:
                slope = theil_sen_per_year([(date.fromisoformat(r["collected_on"]), float(r["value"])) for r in recent])
                flags.append(LabFlag(tier="drift",
                                     detail=f"{len(recent)} results in a row moving the same way, {total:+.1f}% overall "
                                            f"({recent[0]['collected_on']} → {last['collected_on']}), about "
                                            f"{slope:+.2f} {last['unit']} per year; a pattern to discuss", **base))
    return sorted(flags, key=lambda f: (TIER_ORDER[f.tier], f.name))


def lab_history(store: HealthStore, analyte: str) -> dict:
    a = C.CATALOG.get(analyte)
    rows = store.labs(analyte) if a else [r for r in store.labs() if r["test_name"].lower() == analyte.lower()]
    return {
        "analyte": analyte,
        "name": a.name if a else analyte,
        "unit": a.unit if a else (rows[-1]["unit"] if rows else None),
        "rcv_pct": C.rcv_percent(a) if a else None,
        "results": [{"date": r["collected_on"], "value": r["value"], "ref_low": r["ref_low"], "ref_high": r["ref_high"],
                     "lab_flag": r["lab_flag"], "fasting": None if r["fasting"] is None else bool(r["fasting"]),
                     "lab": r["lab_name"]} for r in rows],
    }


# ---------------------------------------------------------------- medications

@dataclass(frozen=True)
class MedClass:
    target: str
    min_weeks: int
    max_weeks: int
    rule: str  # "pct_drop" | "in_range" | "change"
    expected: str


MED_CLASSES = {
    "statin": MedClass("ldl", 4, 12, "pct_drop",
                       "LDL down ≥30% (moderate intensity) or ≥50% (high intensity); "
                       "lipid panel 4–12 weeks after a start or dose change"),
    "levothyroxine": MedClass("tsh", 6, 8, "in_range",
                              "TSH back in the target range; recheck about 6–8 weeks after a dose change"),
    "glucose_lowering": MedClass("hba1c", 12, 16, "change",
                                 "HbA1c lower, towards your goal; recheck about every 3 months after a change"),
}
STATIN_TARGET_DROP = {"moderate": 30, "high": 50}


@dataclass
class Medication:
    name: str
    med_class: str
    doses: list[tuple[date, str]]
    intensity: str | None = None
    target: str | None = None
    recheck_weeks: int | None = None
    goal_value: Decimal | None = None
    stopped: date | None = None


class MedConfigError(ValueError):
    pass


def load_medications(path: Path) -> list[Medication]:
    if not path.exists():
        return []
    with open(path, "rb") as fh:
        raw = tomllib.load(fh)
    meds = []
    for m in raw.get("medication", []):
        cls = m.get("class", "other")
        if cls not in (*MED_CLASSES, "other"):
            raise MedConfigError(f"{m.get('name')}: class must be one of {', '.join(MED_CLASSES)} or other")
        if cls == "other" and not (m.get("target") and m.get("recheck_weeks")):
            raise MedConfigError(f"{m.get('name')}: class 'other' needs target and recheck_weeks")
        doses = sorted((d["date"], str(d.get("dose", ""))) for d in m.get("doses", []))
        if not doses:
            raise MedConfigError(f"{m.get('name')}: needs at least one entry in doses")
        meds.append(Medication(
            name=str(m["name"]), med_class=cls, doses=doses, intensity=m.get("intensity"), target=m.get("target"),
            recheck_weeks=m.get("recheck_weeks"),
            goal_value=Decimal(str(m["goal_value"])) if "goal_value" in m else None, stopped=m.get("stopped")))
    return meds


def medication_efficacy(store: HealthStore, meds: list[Medication], today: date) -> list[dict]:
    out = []
    for med in meds:
        cls = MED_CLASSES.get(med.med_class)
        target = med.target or (cls.target if cls else None)
        a = C.CATALOG.get(target)
        min_w = med.recheck_weeks or (cls.min_weeks if cls else 6)
        max_w = cls.max_weeks if cls else min_w + 6
        series = [(date.fromisoformat(r["collected_on"]), r) for r in store.labs(target)] if a else []
        periods = []
        for i, (start, dose) in enumerate(med.doses):
            end = med.doses[i + 1][0] if i + 1 < len(med.doses) else med.stopped
            periods.append(_assess_period(med, cls, a, series, start, end, dose, min_w, max_w, today,
                                          change="start" if i == 0 else "dose change"))
        out.append({"medication": med.name, "class": med.med_class, "target_test": a.name if a else target,
                    "expected": cls.expected if cls else f"a change in {target} after {min_w} weeks",
                    "periods": periods, "note": DISCLAIMER})
    return out


def _assess_period(med, cls, a, series, start: date, end: date | None, dose: str, min_w: int, max_w: int,
                   today: date, change: str) -> dict:
    earliest = start + timedelta(weeks=min_w)
    latest = start + timedelta(weeks=max_w)
    before = [(d, r) for d, r in series if start - timedelta(days=365) <= d <= start]
    after = [(d, r) for d, r in series if d >= earliest and (end is None or d < end)]
    too_early = [(d, r) for d, r in series if start < d < earliest and (end is None or d < end)]
    res: dict = {"change": change, "date": start.isoformat(), "dose": dose,
                 "valid_recheck_from": earliest.isoformat(), "recheck_window_ends": latest.isoformat()}
    if too_early:
        res["ignored_too_early"] = [f"{d.isoformat()} ({(d - start).days} days after; steady state needs "
                                    f"{min_w} weeks)" for d, _ in too_early]
    if not after:
        if end is not None and end <= earliest:
            res["status"] = "superseded"
            res["detail"] = "the dose changed again before a valid recheck was possible"
        elif today >= earliest:
            res["status"] = "recheck_due"
            res["detail"] = f"no {a.name if a else 'target'} result since {earliest.isoformat()}; a recheck is due"
        else:
            res["status"] = "waiting"
            res["detail"] = f"too early to judge; the first valid recheck is from {earliest.isoformat()}"
        return res
    post_d, post = after[0]
    res["after"] = {"date": post_d.isoformat(), "value": post["value"], "days_after": (post_d - start).days}
    if a is None:
        res["status"] = "no_mapping"
        return res

    if cls and cls.rule == "in_range":
        lo = Decimal(post["ref_low"]) if post["ref_low"] else None
        hi = Decimal(post["ref_high"]) if post["ref_high"] else None
        v = Decimal(post["value"])
        if lo is None and hi is None:
            res["status"] = "no_reference_range"
        else:
            inside = (lo is None or v >= lo) and (hi is None or v <= hi)
            res["status"] = "in_target_range" if inside else "out_of_target_range"
            res["detail"] = f"{v} {a.unit} vs range {lo}–{hi}"
        if before:
            res["baseline"] = {"date": before[-1][0].isoformat(), "value": before[-1][1]["value"]}
        return res

    if not before:
        res["status"] = "no_baseline"
        res["detail"] = f"no {a.name} result in the year before {start.isoformat()}, so a change can't be measured"
        return res
    base_d, base = before[-1]
    change_pct = pct_change(Decimal(base["value"]), Decimal(post["value"]))
    rcv = C.rcv_percent(a)
    res["baseline"] = {"date": base_d.isoformat(), "value": base["value"]}
    res["change_pct"] = change_pct
    res["rcv_pct"] = rcv
    res["beyond_noise"] = None if rcv is None or change_pct is None else abs(change_pct) > rcv
    if cls and cls.rule == "pct_drop":
        need = STATIN_TARGET_DROP.get(med.intensity or "moderate", 30)
        res["expected_drop_pct"] = need
        drop = -change_pct if change_pct is not None else 0
        res["status"] = "responding_as_expected" if drop >= need else (
            "smaller_response_than_expected" if res["beyond_noise"] and drop > 0 else "no_clear_change")
    else:
        res["status"] = "changed" if res["beyond_noise"] else "no_clear_change"
        if med.goal_value is not None:
            res["goal_value"] = str(med.goal_value)
            res["at_goal"] = Decimal(post["value"]) <= med.goal_value
    res["detail"] = (f"{base['value']} → {post['value']} {a.unit} ({change_pct:+.1f}%), "
                     f"noise threshold ±{rcv}%") if change_pct is not None else ""
    return res
