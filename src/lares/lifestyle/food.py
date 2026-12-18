"""Food preferences in use: trip snacks, a weekly meal list and a dish checker, all computed by code.

Reads `[food]` from notes/preferences.toml (diet, allergies, dislikes, loves). Optional extra recipes
live in notes/recipes.toml:

    [[recipe]]
    name = "Dal tadka"
    cuisine = "Indian"
    diet = ["vegetarian", "vegan", "gluten_free"]
    ingredients = ["red lentils", "onion", "tomato", "garlic", "cumin", "rice"]
    allergens = []
    minutes = 35

Allergy matching is by keyword, so it can miss hidden ingredients: answers say "check with the
restaurant or the label", never "safe". This describes your own stated preferences; it isn't
dietary or medical advice.
"""

from __future__ import annotations

import math
import re
import tomllib
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

from ..textsafe import clean_untrusted

# Allergen -> words that suggest it in a dish or ingredient name.
ALLERGEN_WORDS: dict[str, tuple[str, ...]] = {
    "peanuts": ("peanut", "groundnut", "satay", "goober"),
    "tree_nuts": ("almond", "cashew", "walnut", "pecan", "pistachio", "hazelnut", "macadamia", "praline", "marzipan"),
    "dairy": ("milk", "cheese", "butter", "cream", "yogurt", "yoghurt", "ghee", "paneer", "whey", "custard"),
    "egg": ("egg", "mayonnaise", "mayo", "aioli", "meringue"),
    "gluten": ("wheat", "barley", "rye", "bread", "pasta", "noodle", "seitan", "flour", "couscous", "pita", "tortilla",
               "bulgur", "soy sauce"),
    "soy": ("soy", "tofu", "tempeh", "edamame", "miso"),
    "sesame": ("sesame", "tahini", "halva"),
    "fish": ("fish", "salmon", "tuna", "cod", "anchovy", "sardine", "fish sauce"),
    "shellfish": ("shrimp", "prawn", "crab", "lobster", "scallop", "mussel", "oyster", "clam"),
}
# How people write allergies in preferences -> allergen key.
ALLERGY_ALIASES = {"peanut": "peanuts", "peanuts": "peanuts", "nuts": "tree_nuts", "tree nuts": "tree_nuts",
                   "tree_nuts": "tree_nuts", "milk": "dairy", "dairy": "dairy", "lactose": "dairy", "egg": "egg",
                   "eggs": "egg", "gluten": "gluten", "wheat": "gluten", "soy": "soy", "soya": "soy",
                   "sesame": "sesame", "fish": "fish", "shellfish": "shellfish", "seafood": "shellfish"}
MEAT_WORDS = ("chicken", "beef", "pork", "lamb", "bacon", "ham", "turkey", "duck", "sausage", "chorizo", "prosciutto")
DIET_ALIASES = {"vegetarian": "vegetarian", "vegetariandiet": "vegetarian", "vegan": "vegan", "vegandiet": "vegan",
                "gluten_free": "gluten_free", "glutenfree": "gluten_free", "glutenfreediet": "gluten_free",
                "dairy_free": "dairy_free", "dairyfree": "dairy_free", "lactosefreediet": "dairy_free"}


@dataclass(frozen=True)
class Recipe:
    name: str
    cuisine: str
    diet: tuple[str, ...]
    ingredients: tuple[str, ...]
    allergens: tuple[str, ...] = ()
    minutes: int = 30


@dataclass(frozen=True)
class Snack:
    name: str
    diet: tuple[str, ...]
    allergens: tuple[str, ...] = ()


V, VG, GF, DF = "vegetarian", "vegan", "gluten_free", "dairy_free"
RECIPES: tuple[Recipe, ...] = (
    Recipe("Green curry with tofu and vegetables", "Thai", (V, VG, GF, DF),
           ("tofu", "coconut milk", "green curry paste", "eggplant", "green beans", "jasmine rice"), ("soy",), 35),
    Recipe("Pad see ew with tofu", "Thai", (V, DF), ("rice noodles", "tofu", "broccoli", "soy sauce", "egg"),
           ("soy", "egg", "gluten"), 25),
    Recipe("Massaman curry with potatoes", "Thai", (V, VG, GF, DF),
           ("potatoes", "coconut milk", "massaman paste", "onion", "peanuts", "jasmine rice"), ("peanuts",), 45),
    Recipe("Misir wot with injera", "Ethiopian", (V, VG, DF), ("red lentils", "berbere", "onion", "garlic", "injera"),
           ("gluten",), 50),
    Recipe("Gomen and shiro", "Ethiopian", (V, VG, GF, DF), ("collard greens", "chickpea flour", "berbere", "onion",
                                                              "teff"), (), 40),
    Recipe("Chana masala with rice", "Indian", (V, VG, GF, DF), ("chickpeas", "tomato", "onion", "garam masala",
                                                                  "basmati rice"), (), 35),
    Recipe("Palak paneer with rice", "Indian", (V, GF), ("spinach", "paneer", "cream", "garlic", "basmati rice"),
           ("dairy",), 35),
    Recipe("Black bean tacos", "Mexican", (V, VG, DF), ("black beans", "corn tortillas", "avocado", "salsa", "lime"),
           (), 20),
    Recipe("Vegetable fajitas", "Mexican", (V, VG, DF), ("peppers", "onion", "flour tortillas", "guacamole"),
           ("gluten",), 25),
    Recipe("Mushroom risotto", "Italian", (V, GF), ("arborio rice", "mushrooms", "parmesan", "butter", "stock"),
           ("dairy",), 40),
    Recipe("Pasta with tomato and basil", "Italian", (V, VG, DF), ("spaghetti", "tomatoes", "garlic", "basil",
                                                                    "olive oil"), ("gluten",), 20),
    Recipe("Minestrone", "Italian", (V, VG, DF), ("cannellini beans", "carrots", "celery", "tomatoes", "small pasta"),
           ("gluten",), 40),
    Recipe("Falafel bowls with tahini", "Middle Eastern", (V, VG, DF), ("falafel", "tahini", "cucumber", "tomato",
                                                                         "quinoa"), ("sesame",), 30),
    Recipe("Shakshuka", "Middle Eastern", (V, GF, DF), ("eggs", "tomatoes", "peppers", "cumin", "bread on the side"),
           ("egg",), 25),
    Recipe("Mujadara", "Middle Eastern", (V, VG, GF, DF), ("brown lentils", "rice", "onions", "cumin", "yogurt on the side"),
           (), 45),
    Recipe("Vegetable fried rice", "Chinese", (V, DF), ("rice", "egg", "peas", "carrots", "soy sauce", "spring onion"),
           ("egg", "soy", "gluten"), 20),
    Recipe("Mapo tofu", "Chinese", (V, VG, DF), ("tofu", "doubanjiang", "sichuan pepper", "garlic", "rice"),
           ("soy",), 25),
    Recipe("Teriyaki salmon with rice", "Japanese", (GF, DF), ("salmon", "tamari", "mirin", "rice", "broccoli"),
           ("fish", "soy"), 25),
    Recipe("Lemon herb chicken with potatoes", "Mediterranean", (GF, DF), ("chicken thighs", "potatoes", "lemon",
                                                                              "garlic", "oregano"), (), 50),
    Recipe("Greek salad with chickpeas", "Mediterranean", (V, GF), ("chickpeas", "cucumber", "tomato", "feta",
                                                                     "olives"), ("dairy",), 15),
    Recipe("Sweet potato and black bean chili", "American", (V, VG, GF, DF),
           ("sweet potatoes", "black beans", "tomatoes", "onion", "chili powder"), (), 45),
    Recipe("Veggie burgers with salad", "American", (V,), ("veggie patties", "burger buns", "lettuce", "tomato"),
           ("gluten", "soy"), 20),
)
SNACKS: tuple[Snack, ...] = (
    Snack("Roasted chickpeas", (V, VG, GF, DF)),
    Snack("Trail mix (peanuts, raisins)", (V, VG, GF, DF), ("peanuts",)),
    Snack("Almonds", (V, VG, GF, DF), ("tree_nuts",)),
    Snack("Dried mango", (V, VG, GF, DF)),
    Snack("Apples or bananas (first day)", (V, VG, GF, DF)),
    Snack("Rice crackers", (V, VG, GF, DF)),
    Snack("Oat bars", (V, VG, DF), ("gluten",)),
    Snack("Hard cheese and crackers", (V,), ("dairy", "gluten")),
    Snack("Dark chocolate", (V, VG, GF, DF)),
    Snack("Pumpkin seeds", (V, VG, GF, DF)),
    Snack("Peanut butter pretzels", (V, VG, DF), ("peanuts", "gluten")),
    Snack("Seaweed snacks", (V, VG, GF, DF), ("sesame",)),
    Snack("Beef jerky", (GF, DF), ("soy",)),
    Snack("Instant oatmeal cups", (V, VG, DF), ("gluten",)),
)


@dataclass
class FoodPrefs:
    diet: set[str] = field(default_factory=set)
    allergies: set[str] = field(default_factory=set)  # allergen keys
    unknown_allergies: list[str] = field(default_factory=list)  # written allergies we can't map to keywords
    dislikes: list[str] = field(default_factory=list)
    loves: list[str] = field(default_factory=list)


def food_prefs(prefs: dict) -> FoodPrefs:
    f = prefs.get("food", {}) if isinstance(prefs, dict) else {}
    out = FoodPrefs()
    for d in f.get("diet", []) or []:
        key = re.sub(r"[^a-z_]", "", str(d).lower())
        if key in DIET_ALIASES:
            out.diet.add(DIET_ALIASES[key])
    for a in f.get("allergies", []) or []:
        key = str(a).strip().lower()
        if key in ALLERGY_ALIASES:
            out.allergies.add(ALLERGY_ALIASES[key])
        elif key:
            out.unknown_allergies.append(key[:40])
    out.dislikes = [str(x).strip().lower()[:40] for x in f.get("dislikes", []) or [] if str(x).strip()]
    out.loves = [str(x).strip()[:40] for x in f.get("loves", []) or [] if str(x).strip()]
    return out


def _diet_ok(tags: tuple[str, ...], fp: FoodPrefs) -> bool:
    for d in fp.diet:
        if d == "vegetarian" and not ({"vegetarian", "vegan"} & set(tags)):
            return False
        if d != "vegetarian" and d not in tags:
            return False
    return True


def _mentions(text: str, word: str) -> bool:
    return re.search(rf"\b{re.escape(word)}", text.lower()) is not None


def recipe_ok(r: Recipe, fp: FoodPrefs) -> tuple[bool, str]:
    if not _diet_ok(r.diet, fp):
        return False, "diet"
    if set(r.allergens) & fp.allergies:
        return False, "allergy"
    text = " ".join((r.name, *r.ingredients))
    for a in fp.allergies:  # belt and braces: the words, not just the tags
        if any(_mentions(text, w) for w in ALLERGEN_WORDS.get(a, ())):
            return False, "allergy"
    if fp.unknown_allergies and any(_mentions(text, w) for w in fp.unknown_allergies):
        return False, "allergy"
    if any(_mentions(text, d.rstrip("s")) for d in fp.dislikes):
        return False, "dislike"
    return True, ""


def load_recipes(path: Path | None) -> list[Recipe]:
    out = list(RECIPES)
    if path is None or not path.exists():
        return out
    with open(path, "rb") as fh:
        data = tomllib.load(fh)
    for r in data.get("recipe", [])[:200]:
        try:
            out.append(Recipe(clean_untrusted(str(r["name"]), 80), clean_untrusted(str(r.get("cuisine", "Home")), 30),
                              tuple(str(d) for d in r.get("diet", [])),
                              tuple(clean_untrusted(str(i), 40) for i in r.get("ingredients", [])[:30]),
                              tuple(str(a) for a in r.get("allergens", [])), int(r.get("minutes", 30))))
        except (KeyError, TypeError, ValueError):
            continue
    return out


def plan_meals(prefs: dict, start: date, days: int = 7, recipes: list[Recipe] | None = None,
               cuisine: str | None = None) -> dict:
    """One dinner a day that fits your diet, allergies and dislikes; loved cuisines first; no repeats."""
    days = max(1, min(int(days), 14))
    fp = food_prefs(prefs)
    pool = [r for r in (recipes or list(RECIPES)) if recipe_ok(r, fp)[0]]
    if cuisine:
        want = cuisine.strip().lower()
        pool = [r for r in pool if r.cuisine.lower() == want] or pool
    loved = {x.lower() for x in fp.loves}
    pool.sort(key=lambda r: (r.cuisine.lower() not in loved, r.minutes, r.name))
    # alternate cuisines so a week isn't five Thai curries in a row
    by_cuisine: dict[str, list[Recipe]] = {}
    for r in pool:
        by_cuisine.setdefault(r.cuisine, []).append(r)
    order: list[Recipe] = []
    while any(by_cuisine.values()) and len(order) < days:
        for c in list(by_cuisine):
            if by_cuisine[c]:
                order.append(by_cuisine[c].pop(0))
    meals = [{"date": (start + timedelta(days=i)).isoformat(), "dinner": r.name, "cuisine": r.cuisine,
              "minutes": r.minutes} for i, r in enumerate(order[:days])]
    shopping: dict[str, int] = {}
    for r in order[:days]:
        for ing in r.ingredients:
            shopping[ing] = shopping.get(ing, 0) + 1
    return {"meals": meals, "shopping_list": [f"{k} (×{v})" if v > 1 else k for k, v in sorted(shopping.items())],
            "fits": {"diet": sorted(fp.diet), "allergies": sorted(fp.allergies), "dislikes": fp.dislikes},
            "short": len(meals) < days,
            "note": "Picked by code from your preferences. Allergy matching is by keyword: check labels."}


def trip_snacks(prefs: dict, days: int, level: str = "normal") -> list[str]:
    """A few travel snacks that fit your diet and allergies; fewer for lean packing."""
    fp = food_prefs(prefs)
    ok = []
    for s in SNACKS:
        if not _diet_ok(s.diet, fp) or set(s.allergens) & fp.allergies:
            continue
        if any(_mentions(s.name, d.rstrip("s")) for d in fp.dislikes):
            continue
        if any(_mentions(s.name, w) for a in fp.allergies for w in ALLERGEN_WORDS.get(a, ())):
            continue
        ok.append(s.name)
    loved = [x.lower() for x in fp.loves]
    ok.sort(key=lambda n: not any(lv in n.lower() for lv in loved))  # loved ones first
    n = {"normal": 4, "lean": 3, "ultralight": 2}.get(level, 3)
    return ok[:min(n, max(2, math.ceil(days / 2) + 1))]


def check_food(prefs: dict, items: list[str]) -> dict:
    """Flag dishes or ingredients that may clash with your allergies, diet or dislikes."""
    fp = food_prefs(prefs)
    out = []
    for raw in items[:30]:
        text = clean_untrusted(str(raw), 160)
        if not text:
            continue
        flags = []
        for a in sorted(fp.allergies):
            hit = [w for w in ALLERGEN_WORDS.get(a, ()) if _mentions(text, w)]
            if hit:
                flags.append({"kind": "allergy", "what": a, "because": hit[0]})
        for a in fp.unknown_allergies:
            if _mentions(text, a.rstrip("s")):
                flags.append({"kind": "allergy", "what": a, "because": a})
        if fp.diet & {"vegetarian", "vegan"}:
            hit = [w for w in (*MEAT_WORDS, *ALLERGEN_WORDS["fish"], *ALLERGEN_WORDS["shellfish"]) if _mentions(text, w)]
            if hit:
                flags.append({"kind": "diet", "what": "meat or fish", "because": hit[0]})
        if "vegan" in fp.diet:
            hit = [w for w in (*ALLERGEN_WORDS["dairy"], *ALLERGEN_WORDS["egg"], "honey") if _mentions(text, w)]
            if hit:
                flags.append({"kind": "diet", "what": "animal product", "because": hit[0]})
        for d in fp.dislikes:
            if _mentions(text, d.rstrip("s")):
                flags.append({"kind": "dislike", "what": d, "because": d})
        out.append({"item": text, "flags": flags, "looks_ok": not flags})
    return {"items": out, "note": "Keyword check only: ingredients can be hidden. For allergies, always ask the "
                                  "restaurant or read the label."}
