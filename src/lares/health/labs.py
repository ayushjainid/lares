"""Import lab results from a CSV you fill in, or from FHIR Observations (Apple Health Records).

Each result is mapped to a known analyte by LOINC code first, then by name, and its value
is converted to the analyte's canonical unit. Results that don't map are kept as-is
(analyte = null) so nothing is silently dropped. Text fields are cleaned of hidden
characters: lab documents are untrusted input like any other.
"""

from __future__ import annotations

import csv
import json
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path

from ..textsafe import clean_untrusted
from . import catalog as C
from .store import HealthStore, LabRow

CSV_COLUMNS = ("date", "test", "value", "unit", "ref_low", "ref_high", "flag", "lab", "fasting", "loinc")
CSV_TEMPLATE = ",".join(CSV_COLUMNS) + "\n"


class LabImportError(ValueError):
    pass


@dataclass
class ImportSummary:
    added: int = 0
    duplicates: int = 0
    unmapped: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def _dec(v) -> Decimal | None:
    if v in (None, ""):
        return None
    try:
        return Decimal(str(v).strip().lstrip("<>").replace(",", ""))
    except InvalidOperation:
        return None


def make_row(*, collected_on: date, test_name: str, value_raw: str, unit_raw: str | None, loinc: str | None,
             ref_low=None, ref_high=None, flag: str | None = None, lab: str | None = None,
             fasting: bool | None = None, source: str, source_ref: str | None = None) -> LabRow:
    test_name = clean_untrusted(test_name, 80)
    analyte = C.find(loinc, test_name)
    value = _dec(value_raw)
    if value is None:
        raise LabImportError(f"{test_name}: value {value_raw!r} is not a number")
    lo, hi = _dec(ref_low), _dec(ref_high)
    unit = C.normalise_unit(unit_raw)
    if analyte:
        value = C.to_canonical(analyte, value, unit_raw)
        lo = C.to_canonical(analyte, lo, unit_raw) if lo is not None else None
        hi = C.to_canonical(analyte, hi, unit_raw) if hi is not None else None
        unit = analyte.unit
    return LabRow(
        collected_on=collected_on.isoformat(), analyte=analyte.key if analyte else None, test_name=test_name,
        loinc=loinc or (analyte.loinc[0] if analyte else None), value=str(value), unit=unit,
        value_raw=str(value_raw).strip(), unit_raw=unit_raw, ref_low=str(lo) if lo is not None else None,
        ref_high=str(hi) if hi is not None else None, lab_flag=clean_untrusted(flag, 10) or None,
        lab_name=clean_untrusted(lab, 60) or None, fasting=fasting, source=source, source_ref=source_ref)


def _store(store: HealthStore, rows: list[LabRow], summary: ImportSummary) -> ImportSummary:
    for r in rows:
        if store.add_lab(r):
            summary.added += 1
        else:
            summary.duplicates += 1
        if r.analyte is None and r.test_name not in summary.unmapped:
            summary.unmapped.append(r.test_name)
    return summary


def import_csv(path: Path, store: HealthStore) -> ImportSummary:
    summary = ImportSummary()
    rows: list[LabRow] = []
    with open(path, newline="", encoding="utf-8-sig") as fh:
        reader = csv.DictReader(fh)
        missing = {"date", "test", "value", "unit"} - set(reader.fieldnames or ())
        if missing:
            raise LabImportError(f"CSV is missing columns: {', '.join(sorted(missing))}")
        for n, rec in enumerate(reader, start=2):
            try:
                fasting = {"yes": True, "y": True, "true": True, "no": False, "n": False, "false": False}.get(
                    (rec.get("fasting") or "").strip().lower())
                rows.append(make_row(
                    collected_on=date.fromisoformat(rec["date"].strip()), test_name=rec["test"],
                    value_raw=rec["value"], unit_raw=rec["unit"], loinc=(rec.get("loinc") or "").strip() or None,
                    ref_low=rec.get("ref_low"), ref_high=rec.get("ref_high"), flag=rec.get("flag"),
                    lab=rec.get("lab"), fasting=fasting, source="csv", source_ref=f"{path.name}:{n}"))
            except (ValueError, C.UnitError) as exc:
                summary.errors.append(f"line {n}: {exc}")
    return _store(store, rows, summary)


def import_fhir(path: Path, store: HealthStore) -> ImportSummary:
    """FHIR R4 Bundle (or a single Observation / list of them) of laboratory Observations."""
    summary = ImportSummary()
    raw = json.loads(path.read_text())
    resources = []
    if isinstance(raw, list):
        resources = raw
    elif raw.get("resourceType") == "Bundle":
        resources = [e.get("resource", {}) for e in raw.get("entry", [])]
    else:
        resources = [raw]
    rows = []
    for res in resources:
        if res.get("resourceType") != "Observation" or "valueQuantity" not in res:
            continue
        try:
            coding = res.get("code", {}).get("coding", [])
            loinc = next((c.get("code") for c in coding if "loinc" in (c.get("system") or "")), None)
            name = res.get("code", {}).get("text") or next((c.get("display") for c in coding if c.get("display")), "")
            vq = res["valueQuantity"]
            rr = (res.get("referenceRange") or [{}])[0]
            when = (res.get("effectiveDateTime") or res.get("issued") or "")[:10]
            interp = res.get("interpretation") or []
            flag = interp[0].get("coding", [{}])[0].get("code") if interp else None
            rows.append(make_row(
                collected_on=date.fromisoformat(when), test_name=name or loinc or "unknown", value_raw=str(vq["value"]),
                unit_raw=vq.get("unit") or vq.get("code"), loinc=loinc,
                ref_low=(rr.get("low") or {}).get("value"), ref_high=(rr.get("high") or {}).get("value"),
                flag=flag, lab=None, source="fhir", source_ref=res.get("id")))
        except (ValueError, KeyError, C.UnitError) as exc:
            summary.errors.append(f"observation {res.get('id')}: {exc}")
    return _store(store, rows, summary)
