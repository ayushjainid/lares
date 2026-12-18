"""What Lares knows about you, in one place, each line with where it came from.

Preferences, people, routines (worked out from your logs), goals and memories. You can remove any
preference item, weekly goal or memory here; the rest link to the file or page they live in. This is what
the local model is given about you, so editing it here changes how personal its answers are.
"""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

from . import goals as G
from .config import Settings
from .textsafe import clean_untrusted


@dataclass
class Line:
    text: str
    source: str
    remove: str = ""  # "pref:<section>:<key>:<item>" | "goal:<id>" | "memory:<id>"
    local_only: bool = False


@dataclass
class Group:
    title: str
    lines: list[Line] = field(default_factory=list)
    empty: str = ""


def _toml(path: Path) -> dict:
    try:
        return tomllib.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    except (tomllib.TOMLDecodeError, OSError):
        return {}


def preferences(settings: Settings) -> Group:
    g = Group("Preferences", empty="None yet. Food likes and allergies are suggested on Setup from what you tell Ask.")
    src = settings.preferences_path.name
    for section, values in _toml(settings.preferences_path).items():
        if not isinstance(values, dict):
            continue
        for key, v in values.items():
            label = f"{section} · {key.replace('_', ' ')}"
            if isinstance(v, list):
                for item in v[:30]:
                    g.lines.append(Line(f"{label}: {clean_untrusted(str(item), 60)}", src,
                                        f"pref:{section}:{key}:{item}"))
            elif isinstance(v, (str, int, float, bool)):
                g.lines.append(Line(f"{label}: {clean_untrusted(str(v), 60)}", src))
    return g


def people(settings: Settings) -> Group:
    g = Group("People", empty="No one yet. Add people in relationships/people.toml or from a contacts export on Setup.")
    for p in _toml(settings.people_path).get("person", [])[:60]:
        bits = [str(p.get("relation", ""))]
        if p.get("birthday"):
            bits.append(f"birthday {p['birthday']}")
        if p.get("cadence_days"):
            bits.append(f"in touch every {p['cadence_days']} days")
        g.lines.append(Line(f"{clean_untrusted(str(p.get('alias', '?')), 30)}: " + ", ".join(b for b in bits if b),
                            "people.toml"))
    return g


def routines(settings: Settings, today: date) -> Group:
    g = Group("Routines (worked out from your logs)", empty="Not enough logs yet.")
    start = today - timedelta(weeks=8)
    if settings.health_db_path.exists():
        from .health.store import HealthStore

        ws = HealthStore(settings.health_db_path).workouts(start.isoformat())
        if ws:
            days: dict[int, int] = {}
            for w in ws:
                d = date.fromisoformat(w["start_time"][:10]).weekday()
                days[d] = days.get(d, 0) + 1
            usual = [("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")[d] for d, n in sorted(days.items())
                     if n >= 3]
            g.lines.append(Line(f"About {len(ws) / 8:.1f} workouts a week" + (f", usually on {', '.join(usual)}"
                                                                              if usual else ""), "workouts, last 8 weeks"))
    if settings.lifestyle_db_path.exists():
        from .lifestyle.store import LifestyleStore

        rows = LifestyleStore(settings.lifestyle_db_path).practice("guitar", start.isoformat())
        if rows:
            g.lines.append(Line(f"About {sum(r['minutes'] for r in rows) / 8:.0f} min of guitar a week",
                                "practice log, last 8 weeks"))
    if settings.journal_dir.exists():
        from .lifestyle.journal import entries

        n = len(entries(settings.journal_dir, start))
        if n:
            g.lines.append(Line(f"About {n / 8:.1f} journal entries a week", "journal (counts only)"))
    return g


def goal_group(settings: Settings, today: date) -> Group:
    g = Group("Goals", empty="No goals yet. Set up to three in the Sunday review.")
    for x in G.week(settings, G.active(settings, today)):
        g.lines.append(Line(("✓ " if x["done"] else "") + x["text"], "this week's goals", f"goal:{x['id']}"))
    for path, label in ((settings.fitness_goals_path, "fitness goals"), (settings.hobby_goals_path, "hobby goals")):
        data = _toml(path)
        for key, items in data.items():
            if isinstance(items, list):
                for it in items[:10]:
                    if isinstance(it, dict):
                        name = (it.get("name") or it.get("exercise") or str(it.get("kind", key))).replace("_", " ")
                        target = (f"{it['target_kg']} kg" if it.get("target_kg") else
                                  str(it.get("target") or it.get("weekly_minutes") or ""))
                        by = f" by {it['deadline']}" if it.get("deadline") else ""
                        g.lines.append(Line(f"{clean_untrusted(str(name), 50).capitalize()}"
                                            + (f": {target}" if target else "") + by, label))
            elif isinstance(items, dict):
                for k, v in list(items.items())[:10]:
                    g.lines.append(Line(f"{key} {k.replace('_', ' ')}: {clean_untrusted(str(v), 40)}", label))
    return g


def memories(settings: Settings) -> Group:
    from .memory import all_memories

    g = Group("Memories", empty="No memories yet. Ask learns them from chats after you approve each one.")
    for m in sorted(all_memories(settings), key=lambda m: m.created, reverse=True)[:200]:
        src = "from your journal (local models only)" if m.local_only else f"saved {m.created[:10]}"
        g.lines.append(Line(clean_untrusted(m.text, 200), src, f"memory:{m.id}", m.local_only))
    return g


def everything(settings: Settings, today: date) -> list[Group]:
    out = []
    for fn in (lambda: preferences(settings), lambda: people(settings), lambda: routines(settings, today),
               lambda: goal_group(settings, today), lambda: memories(settings)):
        try:
            out.append(fn())
        except Exception as exc:  # noqa: BLE001 - one broken file shows as a note, not a broken page
            out.append(Group("?", empty=f"couldn't read this part ({type(exc).__name__})"))
    return out


def _remove_pref(path: Path, section: str, key: str, item: str) -> bool:
    text = path.read_text(encoding="utf-8")
    data = tomllib.loads(text)
    items = data.get(section, {}).get(key)
    if not isinstance(items, list) or item not in [str(x) for x in items]:
        return False
    keep = [x for x in items if str(x) != item]
    lines = text.split("\n")
    start = next(i for i, ln in enumerate(lines) if re.match(rf"^\s*\[{re.escape(section)}\]\s*(#.*)?$", ln))
    end = next((i for i in range(start + 1, len(lines)) if re.match(r"^\s*\[", lines[i])), len(lines))
    idx = next((i for i in range(start + 1, end) if re.match(rf"^\s*{re.escape(key)}\s*=", lines[i])), None)
    if idx is None or "]" not in lines[idx]:
        raise ValueError(f"{key} spans several lines; edit {path.name} by hand")
    import json

    lines[idx] = f"{key} = [" + ", ".join(json.dumps(x) for x in keep) + "]"
    new = "\n".join(lines)
    if tomllib.loads(new).get(section, {}).get(key) != keep:
        raise ValueError("couldn't update the file safely")
    path.write_text(new, encoding="utf-8")
    return True


def remove(settings: Settings, what: str, today: date) -> bool:
    kind, _, rest = what.partition(":")
    if kind == "goal":
        return G.remove(settings, today, rest[:16])
    if kind == "memory":
        from .memory import forget, memory_dir

        if forget(settings, rest[:40]):
            return True
        if not re.fullmatch(r"[0-9]{8}-[0-9a-f]{6}", rest):
            return False
        root = memory_dir(settings)
        for p in root.rglob(f"{rest}.md"):
            dest = root / ".forgotten"
            dest.mkdir(exist_ok=True, mode=0o700)
            p.rename(dest / p.name)
            return True
        return False
    if kind == "pref":
        section, key, item = (rest.split(":", 2) + ["", ""])[:3]
        if not re.fullmatch(r"[a-z_]{1,30}", section) or not re.fullmatch(r"[a-z_]{1,30}", key):
            return False
        return _remove_pref(settings.preferences_path, section, key, item)
    return False
