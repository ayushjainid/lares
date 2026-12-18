"""Analyte catalog: canonical names, LOINC codes, units and biological variation.

CVI (within-subject biological variation, %) is from the Ricos/Westgard database as
summarised in the research notes; CVA (analytical variation, %) values are assumed
defaults. Replace a CVA with your lab's actual figure in health/analytes.toml when you
know it. Critical limits are commonly used laboratory "panic" thresholds; your own lab's
critical flags always take precedence.

None of this is medical advice: it decides what to *show you and your clinician*, never
what to do about it.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal


@dataclass(frozen=True)
class Analyte:
    key: str
    name: str
    unit: str  # canonical unit
    loinc: tuple[str, ...]
    aliases: tuple[str, ...]
    cvi: float | None = None  # within-subject biological variation, %
    cva: float = 3.0  # analytical variation, % (assumed default)
    # factor: value_in_other_unit * factor = value_in_canonical_unit
    conversions: dict[str, float] = field(default_factory=dict)
    critical_low: float | None = None
    critical_high: float | None = None


def _a(*args, **kw) -> Analyte:
    return Analyte(*args, **kw)


CATALOG: dict[str, Analyte] = {a.key: a for a in [
    _a("ldl", "LDL cholesterol", "mg/dL", ("13457-7", "18262-6", "2089-1"),
       ("ldl", "ldl-c", "ldl cholesterol", "ldl chol", "ldl chol calc", "ldl calculated", "ldl direct"),
       cvi=7.8, cva=3.0, conversions={"mmol/L": 38.67}),
    _a("hdl", "HDL cholesterol", "mg/dL", ("2085-9",), ("hdl", "hdl-c", "hdl cholesterol"),
       cvi=7.3, cva=3.0, conversions={"mmol/L": 38.67}),
    _a("total_cholesterol", "Total cholesterol", "mg/dL", ("2093-3",), ("cholesterol", "total cholesterol", "cholesterol, total"),
       cvi=5.95, cva=3.0, conversions={"mmol/L": 38.67}),
    _a("triglycerides", "Triglycerides", "mg/dL", ("2571-8",), ("triglycerides", "triglyceride", "tg"),
       cvi=19.9, cva=3.0, conversions={"mmol/L": 88.57}),
    _a("glucose", "Glucose", "mg/dL", ("2345-7", "1558-6", "2339-0"), ("glucose", "fasting glucose", "glucose, fasting"),
       cvi=5.6, cva=2.5, conversions={"mmol/L": 18.016}, critical_low=50, critical_high=400),
    _a("hba1c", "HbA1c", "%", ("4548-4", "17856-6"), ("hba1c", "hemoglobin a1c", "a1c", "glycated hemoglobin"),
       cvi=1.9, cva=2.0),  # mmol/mol handled by to_canonical()
    _a("tsh", "TSH", "mIU/L", ("3016-3", "11580-8"), ("tsh", "thyroid stimulating hormone", "thyrotropin"),
       cvi=19.3, cva=5.0, conversions={"uIU/mL": 1.0, "µIU/mL": 1.0, "mU/L": 1.0}),
    _a("free_t4", "Free T4", "ng/dL", ("3024-7",), ("free t4", "ft4", "t4, free", "thyroxine free"),
       cvi=5.7, cva=4.0, conversions={"pmol/L": 1 / 12.87}),
    _a("creatinine", "Creatinine", "mg/dL", ("2160-0", "38483-4"), ("creatinine", "creatinine, serum"),
       cvi=5.95, cva=3.0, conversions={"umol/L": 1 / 88.42, "µmol/L": 1 / 88.42}),
    _a("alt", "ALT", "U/L", ("1742-6", "1743-4"), ("alt", "alt (sgpt)", "sgpt", "alanine aminotransferase"),
       cvi=19.4, cva=5.0, conversions={"IU/L": 1.0}),
    _a("ast", "AST", "U/L", ("1920-8", "30239-8"), ("ast", "ast (sgot)", "sgot", "aspartate aminotransferase"),
       cvi=12.3, cva=5.0, conversions={"IU/L": 1.0}),
    _a("ferritin", "Ferritin", "ng/mL", ("2276-4",), ("ferritin",), cvi=14.2, cva=5.0, conversions={"ug/L": 1.0, "µg/L": 1.0}),
    _a("hemoglobin", "Hemoglobin", "g/dL", ("718-7",), ("hemoglobin", "hgb", "haemoglobin"),
       cvi=2.85, cva=1.5, conversions={"g/L": 0.1}, critical_low=7.0, critical_high=20.0),
    _a("platelets", "Platelets", "10^3/uL", ("777-3", "26515-7"), ("platelets", "platelet count", "plt"),
       cvi=9.1, cva=3.0, conversions={"10^9/L": 1.0, "K/uL": 1.0, "x10E3/uL": 1.0}, critical_low=20, critical_high=1000),
    _a("potassium", "Potassium", "mmol/L", ("2823-3", "6298-4"), ("potassium", "k"),
       cvi=4.6, cva=1.5, conversions={"mEq/L": 1.0}, critical_low=2.8, critical_high=6.2),
    _a("sodium", "Sodium", "mmol/L", ("2951-2", "2947-0"), ("sodium", "na"),
       cvi=0.6, cva=1.0, conversions={"mEq/L": 1.0}, critical_low=120, critical_high=160),
    _a("crp", "C-reactive protein", "mg/L", ("1988-5", "30522-7"), ("crp", "c-reactive protein", "hs-crp", "hscrp"),
       cvi=42.2, cva=5.0, conversions={"mg/dL": 10.0}),
    _a("psa", "PSA", "ng/mL", ("2857-1",), ("psa", "prostate specific antigen"), cvi=18.1, cva=5.0, conversions={"ug/L": 1.0}),
    _a("vitamin_d", "Vitamin D (25-OH)", "ng/mL", ("1989-3", "62292-8"),
       ("vitamin d", "25-oh vitamin d", "vitamin d, 25-hydroxy", "25-hydroxyvitamin d"),
       cvi=None, conversions={"nmol/L": 1 / 2.496}),
]}

_BY_LOINC = {code: a for a in CATALOG.values() for code in a.loinc}
_BY_ALIAS = {alias: a for a in CATALOG.values() for alias in (*a.aliases, a.key, a.name.lower())}


def normalise_unit(unit: str | None) -> str:
    u = (unit or "").strip().replace("mcg", "ug").replace("μ", "µ").replace("10*", "10^")
    return {"mg/dl": "mg/dL", "mmol/l": "mmol/L", "u/l": "U/L", "iu/l": "IU/L", "g/dl": "g/dL",
            "ng/ml": "ng/mL", "ng/dl": "ng/dL", "nmol/l": "nmol/L", "pmol/l": "pmol/L", "miu/l": "mIU/L",
            "uiu/ml": "uIU/mL", "µiu/ml": "µIU/mL", "mg/l": "mg/L", "meq/l": "mEq/L", "umol/l": "umol/L",
            "µmol/l": "µmol/L", "mmol/mol": "mmol/mol"}.get(u.lower(), u)


_NOISE_WORDS = {"calc", "calculated", "direct", "serum", "plasma", "blood", "level", "measured", "test"}


def find(loinc: str | None = None, name: str | None = None) -> Analyte | None:
    """Match by LOINC code, else by name: exact alias first, then with lab boilerplate removed."""
    if loinc and loinc in _BY_LOINC:
        return _BY_LOINC[loinc]
    if not name:
        return None
    key = " ".join(name.lower().replace("_", " ").split())
    if key in _BY_ALIAS:
        return _BY_ALIAS[key]
    import re

    stripped = re.sub(r"\([^)]*\)", " ", key).replace(",", " ")
    words = [w for w in stripped.split() if w not in _NOISE_WORDS]
    return _BY_ALIAS.get(" ".join(words))


class UnitError(ValueError):
    pass


def to_canonical(analyte: Analyte, value: Decimal, unit: str | None) -> Decimal:
    u = normalise_unit(unit)
    if u in ("", analyte.unit):
        return value
    if analyte.key == "hba1c" and u == "mmol/mol":
        return (value / Decimal("10.929") + Decimal("2.15")).quantize(Decimal("0.01"))
    if u in analyte.conversions:
        return (value * Decimal(str(analyte.conversions[u]))).quantize(Decimal("0.01"))
    raise UnitError(f"{analyte.name}: unknown unit {unit!r} (expected {analyte.unit} or {', '.join(analyte.conversions)})")


def rcv_percent(analyte: Analyte, z: float = 1.96) -> float | None:
    """Reference change value: the % change between two results that exceeds normal noise."""
    if analyte.cvi is None:
        return None
    return round(z * 2 ** 0.5 * (analyte.cva ** 2 + analyte.cvi ** 2) ** 0.5, 1)
