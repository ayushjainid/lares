"""Wardrobe catalog, personal preferences and a deterministic packing planner.

"Make it lean" or "carry-on only" change parameters (level, bag), never free-form model
edits, so every list is reproducible and its reasoning is shown line by line.
"""

from __future__ import annotations

import math
import tomllib
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from .weather import Forecast

CATEGORIES = ("top", "bottom", "dress", "mid", "outer", "shoes", "underwear", "socks", "sleep", "swim", "active",
              "accessory")
NEUTRALS = {"black", "white", "grey", "gray", "navy", "beige", "denim", "cream", "charcoal", "olive", "brown", "tan"}
LEVELS = ("normal", "lean", "ultralight")
BAGS = ("checked", "carry_on", "personal_item")
ACTIVITIES = ("business", "formal_dinner", "beach", "hike", "gym", "city")
BAG_LIMIT_KG = {"checked": 23.0, "carry_on": 7.0, "personal_item": 4.0}


@dataclass(frozen=True)
class Item:
    id: str
    name: str
    category: str
    warmth: int = 2  # 1 very light .. 5 very warm
    formality: int = 2  # 1 athletic .. 5 formal
    colors: tuple[str, ...] = ()
    waterproof: bool = False
    packable: bool = True
    weight_g: int = 300
    tags: tuple[str, ...] = ()


def load_items(path: Path) -> list[Item]:
    if not path.exists():
        return []
    with open(path, "rb") as fh:
        raw = tomllib.load(fh)
    items = []
    for i, it in enumerate(raw.get("item", []), 1):
        cat = it.get("category")
        if cat not in CATEGORIES:
            raise ValueError(f"item {it.get('name')!r}: category must be one of {', '.join(CATEGORIES)}")
        items.append(Item(id=str(it.get("id", f"i{i:03d}")), name=str(it["name"]), category=cat,
                          warmth=int(it.get("warmth", 2)), formality=int(it.get("formality", 2)),
                          colors=tuple(c.lower() for c in it.get("colors", ())), waterproof=bool(it.get("waterproof", False)),
                          packable=bool(it.get("packable", True)), weight_g=int(it.get("weight_g", 300)),
                          tags=tuple(it.get("tags", ()))))
    return items


def load_preferences(path: Path) -> dict:
    if not path.exists():
        return {}
    with open(path, "rb") as fh:
        return tomllib.load(fh)


# ------------------------------------------------------------------ planner

COUNTABLE = {"underwear", "socks"}  # you own several of each; the catalog lists types, not pieces


@dataclass
class Line:
    category: str
    count: int
    why: str
    items: list[Item] = field(default_factory=list)
    note: str = ""


def _score(item: Item, chosen_colors: set[str], bag: str) -> float:
    neutral = any(c in NEUTRALS for c in item.colors)
    pairs = 2 if neutral else sum(1 for c in item.colors if c in chosen_colors)
    bulky = 0 if item.packable or bag == "checked" else 2
    return pairs * 2 + len(item.tags) * 0.5 - bulky - item.weight_g / 1000


def target_warmth(fc: Forecast) -> int:
    mean = sum((d.t_max + d.t_min) / 2 for d in fc.days) / len(fc.days)
    return 1 if mean >= 24 else 2 if mean >= 14 else 3 if mean >= 6 else 4


def plan(items: list[Item], prefs: dict, fc: Forecast, start: date, end: date, activities: list[str],
         level: str = "normal", bag: str | None = None) -> dict:
    if level not in LEVELS:
        raise ValueError(f"level must be one of {', '.join(LEVELS)}")
    pack_prefs = prefs.get("packing", {})
    bag = bag or pack_prefs.get("default_bag", "carry_on")
    if bag not in BAGS:
        raise ValueError(f"bag must be one of {', '.join(BAGS)}")
    bad = [a for a in activities if a not in ACTIVITIES]
    if bad:
        raise ValueError(f"unknown activities {bad}; use {', '.join(ACTIVITIES)}")

    n = (end - start).days + 1
    laundry = bool(pack_prefs.get("laundry_ok", True)) and n > 4
    interval = {"normal": 6, "lean": 4, "ultralight": 3}[level]
    base = min(n, interval + 1) if laundry else n
    wet = fc.wet_days >= 2
    tw = target_warmth(fc)
    lines: list[Line] = []
    colors: set[str] = set()
    used: set[str] = set()
    by_cat = {c: [i for i in items if i.category == c] for c in CATEGORIES}

    def fits_climate(it: Item) -> bool:
        if it.category == "bottom" and it.warmth <= 1 and fc.t_max < 24:
            return False  # shorts
        if it.category == "top" and it.warmth >= 4 and tw <= 2:
            return False
        return True

    def add(cat: str, count: int, why: str, pool: list[Item] | None = None, prefer_warmth: bool = False):
        if count <= 0:
            return
        pool = [i for i in (by_cat[cat] if pool is None else pool) if i.id not in used and fits_climate(i)]
        ranked = sorted(pool, key=lambda it: ((abs(it.warmth - tw) if prefer_warmth else 0),
                                              -_score(it, colors, bag)))
        if cat in COUNTABLE:
            chosen, note = ranked[:2], "" if ranked else "add one to your wardrobe file"
        else:
            chosen = ranked[:count]
            short = count - len(chosen)
            note = ("nothing suitable in your wardrobe" if not chosen
                    else f"only {len(chosen)} suitable: plan to rewear" if short > 0 else "")
        for it in chosen:
            colors.update(it.colors)
            used.add(it.id)
        lines.append(Line(cat, count, why, chosen, note))

    # quantities
    under = base + (0 if level == "ultralight" else 1)
    tops = {"normal": base, "lean": math.ceil(base * 0.7), "ultralight": math.ceil(base * 0.5)}[level]
    bottoms = max(1, math.ceil(base / (2 if level == "normal" else 3)))
    if n <= 3:  # 3-2-1 capsule for short trips
        tops, bottoms = min(tops, 3), min(bottoms, 2)
    elif level != "normal":  # 5-4-3-2-1 as an upper bound
        tops, bottoms = min(tops, 5), min(bottoms, 4)
    shoes = {"normal": 3, "lean": 2, "ultralight": 1}[level]
    laundry_note = f", laundry every {interval} days" if laundry else ""

    work_days = math.ceil(n * 5 / 7) if "business" in activities else 0
    smart_tops = min(tops, math.ceil(work_days / 2)) if work_days else 0
    smart_pool = sorted([i for i in by_cat["top"] if i.formality >= 3], key=lambda i: -i.formality)
    add("top", smart_tops, f"{work_days} likely work day(s); a smart top every other day",
        [i for i in smart_pool if i.formality >= 4] or smart_pool)
    if smart_tops and len(lines[-1].items) < smart_tops:  # top up with smart-casual
        extra = [i for i in smart_pool if i.id not in used][:smart_tops - len(lines[-1].items)]
        lines[-1].items += extra
        used.update(i.id for i in extra)
        lines[-1].note = "" if len(lines[-1].items) >= smart_tops else lines[-1].note
    add("top", tops - smart_tops, f"{n} day(s){laundry_note}; {level} packing", prefer_warmth=True)
    smart_bottoms = 1 if work_days else 0
    add("bottom", smart_bottoms, "for work days", [i for i in by_cat["bottom"] if i.formality >= 4])
    add("bottom", bottoms - smart_bottoms, "mix and match with the tops", prefer_warmth=True)
    add("underwear", under, f"{base} day(s) between washes" + ("" if level == "ultralight" else " + 1 spare"))
    add("socks", under, "one pair per day between washes")
    add("sleep", 1, "sleepwear")
    if fc.t_min < 15:
        add("mid", 1, f"lows of {fc.t_min:.0f}°C", prefer_warmth=True)
    if fc.t_min < 10 or wet:
        reason = ", ".join(x for x in (f"lows of {fc.t_min:.0f}°C" if fc.t_min < 10 else "",
                                       f"{fc.wet_days} wet day(s)" if wet else "") if x)
        pool = [i for i in by_cat["outer"] if i.waterproof] if wet else []
        if fc.t_min < 3:
            pool = sorted(by_cat["outer"], key=lambda i: -i.warmth)
        add("outer", 1, reason, pool or None, prefer_warmth=True)
    if "beach" in activities or fc.t_max >= 27:
        add("swim", 1, "beach" if "beach" in activities else f"highs of {fc.t_max:.0f}°C")
    if {"gym", "hike"} & set(activities):
        add("active", 2 if level == "normal" else 1, "workouts/hikes")
    if "formal_dinner" in activities:
        pool = sorted([i for i in items if i.formality >= 5 and i.category in ("dress", "top", "outer")],
                      key=lambda i: (i.category == "outer", i.weight_g))
        add(pool[0].category if pool else "dress", 1, "formal dinner", pool)

    # shoes: one per need, then the most versatile; sandals only for beach or heat
    need = [t for t, a in (("hike", "hike"), ("formal", "business"), ("formal", "formal_dinner"), ("sandals", "beach"))
            if a in activities]
    pool = [s for s in by_cat["shoes"] if "sandals" not in s.tags or "beach" in activities or fc.t_max >= 26]
    chosen: list[Item] = []
    for tag in dict.fromkeys(need):
        hit = [s for s in pool if tag in s.tags and s not in chosen]
        if hit:
            chosen.append(hit[0])
    rest = sorted((s for s in pool if s not in chosen), key=lambda s: (abs(s.formality - 3), -_score(s, colors, "checked")))
    chosen = (chosen + rest)[:max(shoes, len(chosen))]
    lines.append(Line("shoes", len(chosen) or 1, f"at most {shoes} for {level} packing; wear the bulkiest", chosen,
                      "" if chosen else "nothing suitable in your wardrobe"))

    wear = max((it for ln in lines for it in ln.items if it.category in ("shoes", "outer")),
               key=lambda it: it.weight_g, default=None)
    packed_g = 0
    for ln in lines:
        if ln.category in COUNTABLE and ln.items:
            packed_g += ln.count * sum(i.weight_g for i in ln.items) / len(ln.items)
        else:
            packed_g += sum(i.weight_g for i in ln.items if i is not wear)
    limit = BAG_LIMIT_KG[bag]
    return {
        "trip": {"days": n, "start": start.isoformat(), "end": end.isoformat(), "level": level, "bag": bag,
                 "activities": activities, "laundry": laundry},
        "weather": {"place": f"{fc.place.name}, {fc.place.country}", "source": fc.source,
                    "low_c": round(fc.t_min, 1), "high_c": round(fc.t_max, 1), "wet_days": fc.wet_days,
                    "note": "same dates last year, as typical weather" if fc.source == "last_year" else "forecast"},
        "lines": [{"category": ln.category, "count": ln.count, "why": ln.why,
                   "items": [it.name for it in ln.items], "note": ln.note} for ln in lines],
        "wear_on_travel_day": wear.name if wear else None,
        "always_pack": list(pack_prefs.get("always_pack", [])),
        "snacks": _snacks(prefs, n, level),
        "estimated_packed_kg": round(packed_g / 1000, 1),
        "bag_limit_kg": limit,
        "over_limit": packed_g / 1000 > limit,
        "attribution": "Weather data by Open-Meteo.com",
    }


def _snacks(prefs: dict, days: int, level: str) -> list[str]:
    from .food import trip_snacks

    return trip_snacks(prefs, days, level)


def render_markdown(p: dict) -> str:
    t, w = p["trip"], p["weather"]
    out = [f"# Packing: {w['place']}, {t['start']} to {t['end']} ({t['days']} days, {t['level']}, {t['bag'].replace('_', ' ')})",
           f"Weather ({w['note']}): {w['low_c']}–{w['high_c']}°C, {w['wet_days']} wet day(s).", ""]
    for ln in p["lines"]:
        names = " / ".join(ln["items"]) or "?"
        note = f" ({ln['note']})" if ln["note"] else ""
        out.append(f"- [ ] {ln['count']} × {ln['category']}: {names}{note}. _{ln['why']}_")
    for a in p["always_pack"]:
        out.append(f"- [ ] {a}")
    if p.get("snacks"):
        out.append(f"- [ ] Snacks for the journey (fit your diet and allergies): {', '.join(p['snacks'])}")
    if p["wear_on_travel_day"]:
        out.append(f"\nWear on the travel day: {p['wear_on_travel_day']}.")
    out.append(f"Estimated packed weight {p['estimated_packed_kg']} kg (limit about {p['bag_limit_kg']} kg)"
               + (" **over the limit: try level=lean**" if p["over_limit"] else "") + ".")
    out.append(f"\n{p['attribution']}")
    return "\n".join(out) + "\n"
