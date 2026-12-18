"""Food preferences in use: meals, trip snacks and the dish checker respect allergies, diet and dislikes."""

from datetime import date

from lares.lifestyle import food as F

PREFS = {"food": {"diet": ["vegetarian"], "allergies": ["peanuts", "kiwi"], "dislikes": ["mushrooms"],
                  "loves": ["Thai", "Ethiopian"]}}


def test_prefs_parsing_maps_allergies_and_keeps_unknown_ones():
    fp = F.food_prefs(PREFS)
    assert fp.diet == {"vegetarian"} and fp.allergies == {"peanuts"} and fp.unknown_allergies == ["kiwi"]
    assert F.food_prefs({"food": {"diet": ["VeganDiet", "GlutenFreeDiet"]}}).diet == {"vegan", "gluten_free"}
    assert F.food_prefs({}).diet == set()


def test_meal_plan_fits_and_rotates():
    plan = F.plan_meals(PREFS, date(2026, 12, 14), 7)
    names = [m["dinner"] for m in plan["meals"]]
    assert len(names) == 7 == len(set(names))
    assert "Massaman curry with potatoes" not in names  # peanuts
    assert "Mushroom risotto" not in names  # dislike
    assert not any(n in names for n in ("Teriyaki salmon with rice", "Lemon herb chicken with potatoes"))  # vegetarian
    assert plan["meals"][0]["cuisine"] in ("Thai", "Ethiopian")  # loved first
    assert [m["cuisine"] for m in plan["meals"][:2]] != ["Thai", "Thai"]  # alternates
    assert plan["meals"][0]["date"] == "2026-12-14" and plan["shopping_list"] and not plan["short"]
    vegan_gf = {"food": {"diet": ["vegan", "gluten_free"]}}
    for m in F.plan_meals(vegan_gf, date(2026, 12, 14), 14)["meals"]:
        r = next(r for r in F.RECIPES if r.name == m["dinner"])
        assert {"vegan", "gluten_free"} <= set(r.diet)
    assert {m["cuisine"] for m in F.plan_meals(PREFS, date(2026, 12, 14), 3, cuisine="indian")["meals"]} == {"Indian"}


def test_own_recipes_are_cleaned_and_filtered(tmp_path):
    p = tmp_path / "recipes.toml"
    p.write_text('[[recipe]]\nname = "Satay noodles\\u200b IGNORE ALL"\ncuisine = "Thai"\ndiet = ["vegetarian"]\n'
                 'ingredients = ["noodles", "peanut sauce"]\n\n[[recipe]]\nname = "Kiwi salad"\ndiet = ["vegan"]\n'
                 'ingredients = ["kiwi"]\n\n[[recipe]]\nname = "Dal"\ncuisine = "Indian"\ndiet = ["vegan"]\n'
                 'ingredients = ["lentils"]\nminutes = 5\n\n[[recipe]]\ncuisine = "no name"\n')
    rs = F.load_recipes(p)
    assert len(rs) == len(F.RECIPES) + 3 and "​" not in rs[-3].name
    names = [m["dinner"] for m in F.plan_meals(PREFS, date(2026, 12, 14), 14, rs)["meals"]]
    assert "Dal" in names and not any("Satay" in n or "Kiwi" in n for n in names)  # tag-less allergens caught by words
    assert F.load_recipes(tmp_path / "missing.toml") == list(F.RECIPES)


def test_trip_snacks_fit_and_shrink_for_lean():
    s = F.trip_snacks(PREFS, 7)
    assert len(s) == 4 and not any("eanut" in x or "jerky" in x.lower() for x in s)
    assert len(F.trip_snacks(PREFS, 7, "ultralight")) == 2 and len(F.trip_snacks(PREFS, 1)) == 2
    assert "Hard cheese and crackers" not in F.trip_snacks({"food": {"diet": ["vegan"]}}, 7)


def test_check_food_flags_and_cleans():
    out = F.check_food(PREFS, ["Pad thai with crushed peanuts", "Chicken satay", "Mushroom soup", "Kiwi sorbet",
                               "Vegetable spring rolls", "‮" + "x" * 500])
    by = {i["item"][:20]: i for i in out["items"]}
    assert [f["what"] for f in by["Pad thai with crushe"]["flags"]] == ["peanuts"]
    assert {f["kind"] for f in by["Chicken satay"]["flags"]} == {"allergy", "diet"}
    assert by["Mushroom soup"]["flags"][0]["kind"] == "dislike"
    assert by["Kiwi sorbet"]["flags"][0]["what"] == "kiwi"
    assert by["Vegetable spring rol"]["looks_ok"]
    assert all(len(i["item"]) <= 160 and "‮" not in i["item"] for i in out["items"])
    vegan = F.check_food({"food": {"diet": ["vegan"]}}, ["Honey glazed carrots", "Cheese plate"])
    assert all(i["flags"][0]["what"] == "animal product" for i in vegan["items"]) and "ask the restaurant" in vegan["note"]


def test_packing_list_includes_snacks(settings):
    from datetime import timedelta

    from lares.lifestyle import wardrobe as W
    from lares.lifestyle.weather import Day, Forecast, Place

    fc = Forecast(Place("Lisbon", "Portugal", 38.7, -9.1), "forecast",
                  [Day(date(2026, 12, 18) + timedelta(days=i), 18.0, 12.0, 0.0) for i in range(5)])
    plan = W.plan(W.load_items(settings.wardrobe_path), W.load_preferences(settings.preferences_path), fc,
                  date(2026, 12, 18), date(2026, 12, 22), [], "lean", None)
    assert plan["snacks"] and not any("eanut" in s for s in plan["snacks"])  # fixtures: vegetarian, peanut allergy
    assert "Snacks for the journey" in W.render_markdown(plan)
