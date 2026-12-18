"""Setup suggestions from what Lares already has, so you confirm instead of typing.

Sources, all read on this Mac by code (no model):
- receipts, appointments and pharmacy emails already synced -> checkups and refills for care.toml;
- a contacts export (.vcf) dropped in relationships/inbox/ -> people and birthdays for people.toml;
- memories you approved -> food likes, dislikes, allergies and diet for preferences.toml.

Nothing is written until you accept a suggestion; dismissed ones don't come back. Accepting adds
plain TOML to your file and re-reads it, changing nothing if the result wouldn't load.
"""

from __future__ import annotations

import hashlib
import json
import re
import tomllib
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

from .config import Settings
from .textsafe import clean_untrusted

STATE = "suggestions.json"
CHECKUPS = {  # words in an appointment email -> (checkup name, every_months)
    "dental": ("Dental cleaning", 6), "dentist": ("Dental cleaning", 6), "hygien": ("Dental cleaning", 6),
    "eye exam": ("Eye exam", 12), "optometr": ("Eye exam", 12), "ophthalm": ("Eye exam", 12),
    "physical": ("Annual physical", 12), "annual exam": ("Annual physical", 12),
    "dermatolog": ("Skin check", 12),
}
REFILL = re.compile(r"(prescription|refill|rx)\b.*\b(ready|due|reminder|pick ?up)", re.I | re.S)
REFILL_NAME = re.compile(r"(?:for|refill(?: of)?)\s+([A-Z][a-z]{3,20})(?:\s+\d+\s?mg)?", re.S)
FOOD = [
    ("allergies", re.compile(r"allergic to ([a-z][a-z \-]{2,30}?)(?:[.,;]|$| and )", re.I)),
    ("dislikes", re.compile(r"(?:don'?t|do not) (?:like|eat) ([a-z][a-z \-]{2,30}?)(?:[.,;]|$| and )", re.I)),
    ("dislikes", re.compile(r"\b(?:hate|dislike) ([a-z][a-z \-]{2,30}?)(?:[.,;]|$| and )", re.I)),
    ("loves", re.compile(r"\b(?:love|favou?rite (?:food|cuisine) is) ([A-Za-z][a-z \-]{2,30}?)(?: (?:food|cuisine))?"
                         r"(?:[.,;!]|$| and )", re.I)),
]
DIETS = {"vegetarian": "vegetarian", "vegan": "vegan", "pescatarian": "pescatarian", "gluten-free": "gluten-free",
         "halal": "halal", "kosher": "kosher"}
NOT_FOOD = {"it", "that", "this", "them", "people", "work", "running", "mornings", "meetings", "waiting"}


@dataclass(frozen=True)
class Suggestion:
    id: str
    kind: str  # checkup | refill | person | food
    title: str
    detail: str
    values: dict


def _sid(kind: str, values: dict) -> str:
    return kind + "_" + hashlib.sha256(json.dumps([kind, values], sort_keys=True).encode()).hexdigest()[:10]


def _state(settings: Settings) -> dict:
    p = settings.data_dir / STATE
    try:
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    except ValueError:
        return {}


def dismiss(settings: Settings, sid: str) -> None:
    st = _state(settings)
    st["dismissed"] = sorted(set(st.get("dismissed", [])) | {sid})[-2000:]
    p = settings.data_dir / STATE
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, indent=1), encoding="utf-8")
    tmp.replace(p)


def _toml(path: Path) -> dict:
    try:
        return tomllib.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    except (tomllib.TOMLDecodeError, OSError):
        return {}


def from_mail(mails, care: dict) -> list[Suggestion]:
    have = {c.get("name", "").lower() for c in care.get("checkup", [])} | \
           {r.get("name", "").lower() for r in care.get("refill", [])}
    out: dict[str, Suggestion] = {}
    for m in mails:
        text = f"{m.subject}\n{m.body[:2000]}"
        low = text.lower()
        if m.kind == "appointment":
            for word, (name, months) in CHECKUPS.items():
                if word in low and name.lower() not in have:
                    v = {"name": name, "every_months": months, "match": [word]}
                    out[name] = Suggestion(_sid("checkup", v), "checkup", name,
                                           f"From an appointment email ({m.sent[:10]}); repeat every {months} months",
                                           v)
        if REFILL.search(text):
            nm = REFILL_NAME.search(text)
            name = nm.group(1) if nm else ""
            if name and name.lower() not in have and name.lower() not in ("your", "prescription", "pickup"):
                v = {"name": name, "every_days": 30}
                out[name] = Suggestion(_sid("refill", v), "refill", f"Refill: {name}",
                                       f"From a pharmacy email ({m.sent[:10]}); every 30 days until you change it", v)
    return list(out.values())


def parse_vcards(text: str) -> list[tuple[str, str]]:
    """(first name, MM-DD birthday) for each card that has a birthday."""
    out = []
    for card in re.split(r"(?im)^BEGIN:VCARD", text):
        fn = re.search(r"(?im)^FN[^:]*:(.+)$", card)
        bd = re.search(r"(?im)^BDAY[^:]*:(?:--)?(\d{4})?-?(\d{2})-?(\d{2})", card)
        if not fn or not bd:
            continue
        first = re.sub(r"[^A-Za-z' -]", "", clean_untrusted(fn.group(1), 60)).split()
        if first and 1 <= int(bd.group(2)) <= 12 and 1 <= int(bd.group(3)) <= 31:
            out.append((first[0][:30], f"{bd.group(2)}-{bd.group(3)}"))
    return out


def from_contacts(folder: Path, people: dict) -> list[Suggestion]:
    have = {str(p.get("alias", "")).lower() for p in people.get("person", [])}
    out = []
    for f in sorted(folder.glob("*.vcf"))[:5] if folder.is_dir() else []:
        try:
            cards = parse_vcards(f.read_text(encoding="utf-8", errors="replace")[:2_000_000])
        except OSError:
            continue
        for first, bday in cards[:500]:
            if first.lower() in have:
                continue
            have.add(first.lower())
            v = {"alias": first, "birthday": bday, "relation": "friend", "cadence_days": 30}
            out.append(Suggestion(_sid("person", v), "person", first, f"Birthday {bday}, from your contacts export", v))
    return out


def from_memories(memories, prefs: dict) -> list[Suggestion]:
    food = prefs.get("food", {})
    out: dict[tuple[str, str], Suggestion] = {}
    for m in memories:
        if getattr(m, "local_only", False):
            continue  # journal-derived memories stay out of files other tools read
        text = clean_untrusted(m.text, 400)
        for key, pat in FOOD:
            for hit in pat.findall(text):
                item = hit.strip().lower()
                if not item or item in NOT_FOOD or item in [str(x).lower() for x in food.get(key, [])]:
                    continue
                v = {"key": key, "item": item}
                out[(key, item)] = Suggestion(_sid("food", v), "food", f"{key.capitalize()}: {item}",
                                              "From a memory you approved", v)
        for word, diet in DIETS.items():
            if re.search(rf"\b(i am|i'm|im)\s+(a\s+)?{word}\b", text, re.I) and diet not in food.get("diet", []):
                v = {"key": "diet", "item": diet}
                out[("diet", diet)] = Suggestion(_sid("food", v), "food", f"Diet: {diet}", "From a memory you approved", v)
    return list(out.values())


def contacts_dir(settings: Settings) -> Path:
    return settings.data_dir / "relationships" / "inbox"


def people_path(settings: Settings) -> Path:
    return settings.people_path


def collect(settings: Settings, today: date) -> list[Suggestion]:
    out: list[Suggestion] = []
    if settings.email.enabled:
        try:
            from .mail.store import MailStore

            store = MailStore(settings.data_dir)
            since = (today - timedelta(days=120)).isoformat()
            mails = store.recent(since, "appointment", 200) + store.search("prescription", 50) + store.search("refill", 50)
            out += from_mail(mails, _toml(settings.care_path))
        except Exception:  # noqa: BLE001, S110 - suggestions are optional; a mail problem shows on status
            pass
    out += from_contacts(contacts_dir(settings), _toml(people_path(settings)))
    from .memory import all_memories

    out += from_memories(all_memories(settings), _toml(settings.preferences_path))
    dismissed = set(_state(settings).get("dismissed", []))
    seen, uniq = set(), []
    for s in out:
        if s.id not in dismissed and s.id not in seen:
            seen.add(s.id)
            uniq.append(s)
    return uniq


def _q(v: str) -> str:
    return '"' + str(v).replace("\\", "\\\\").replace('"', '\\"') + '"'


def _append_checked(path: Path, block: str) -> None:
    old = path.read_text(encoding="utf-8") if path.exists() else ""
    new = old.rstrip("\n") + ("\n\n" if old.strip() else "") + block.strip("\n") + "\n"
    tomllib.loads(new)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(new, encoding="utf-8")


def _set_food(path: Path, key: str, item: str) -> None:
    old = path.read_text(encoding="utf-8") if path.exists() else ""
    data = tomllib.loads(old) if old else {}
    items = [str(x) for x in data.get("food", {}).get(key, [])]
    if item in items:
        return
    line = f"{key} = [" + ", ".join(_q(x) for x in [*items, item]) + "]"
    if "food" not in data:
        new = old.rstrip("\n") + f"\n\n[food]\n{line}\n"
    else:
        lines = old.split("\n")
        start = next(i for i, ln in enumerate(lines) if re.match(r"^\s*\[food\]\s*(#.*)?$", ln))
        end = next((i for i in range(start + 1, len(lines)) if re.match(r"^\s*\[", lines[i])), len(lines))
        idx = next((i for i in range(start + 1, end) if re.match(rf"^\s*{key}\s*=", lines[i])), None)
        if idx is not None and "]" not in lines[idx]:
            raise ValueError(f"preferences.toml: {key} spans several lines; add it by hand")
        if idx is None:
            lines.insert(start + 1, line)
        else:
            comment = re.search(r"\]\s*(#.*)$", lines[idx])
            lines[idx] = line + ("  " + comment.group(1) if comment else "")
        new = "\n".join(lines)
    if tomllib.loads(new).get("food", {}).get(key) != [*items, item]:
        raise ValueError("couldn't update preferences.toml safely")
    path.write_text(new if new.endswith("\n") else new + "\n", encoding="utf-8")


def accept(settings: Settings, sid: str, today: date) -> str:
    s = next((x for x in collect(settings, today) if x.id == sid), None)
    if s is None:
        raise ValueError("that suggestion is gone; reload the page")
    v = s.values
    if s.kind == "checkup":
        _append_checked(settings.care_path, "[[checkup]]\n" f"name = {_q(v['name'])}\nevery_months = {v['every_months']}\n"
                        "match = [" + ", ".join(_q(w) for w in v["match"]) + "]")
    elif s.kind == "refill":
        _append_checked(settings.care_path, f"[[refill]]\nname = {_q(v['name'])}\nevery_days = {v['every_days']}")
    elif s.kind == "person":
        _append_checked(people_path(settings), f"[[person]]\nalias = {_q(v['alias'])}\nrelation = {_q(v['relation'])}\n"
                        f"cadence_days = {v['cadence_days']}\nbirthday = {_q(v['birthday'])}")
    elif s.kind == "food":
        _set_food(settings.preferences_path, v["key"], v["item"])
    dismiss(settings, sid)  # done: don't offer it again
    return s.title
