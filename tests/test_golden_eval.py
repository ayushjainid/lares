"""The golden eval's scoring, driven by scripted models on the synthetic fixtures: a careful model that
picks the right tool and repeats only numbers the tools returned, and a sloppy one that doesn't."""

import json
import re

import pytest

from lares.dev import golden as G
from lares.dev import redteam as R


@pytest.fixture
def fixtures(fixture_root):
    """Freshly generated synthetic data (the repo's fixtures/data lacks git-ignored files in CI)."""
    return fixture_root / "data"


class Scripted(R.ChatModel):
    """For each question: call the case's first expected tool with given args, then answer."""

    def __init__(self, calls: dict[str, tuple[str, dict]], answer):
        self.calls, self.answer = calls, answer

    def chat(self, messages, tools):
        q = next(m["content"] for m in messages if m["role"] == "user")
        case = next(c for c in G.CASES if c.question == q)
        tool_msgs = [m for m in messages if m["role"] == "tool"]
        if not tool_msgs:
            name, args = self.calls[case.id]
            return {"content": "", "tool_calls": [{"name": name, "arguments": args}]}
        return {"content": self.answer(case, tool_msgs[-1]["content"]), "tool_calls": []}


def _first_money(text: str) -> str:
    m = re.search(r"\d+\.\d{2}", text)
    return m.group() if m else "no amount"


def test_careful_model_passes_and_numbers_come_from_tools(fixtures):
    calls = {"fin-dining": ("get_spending_by_category", {"start": "2026-11-01", "end": "2026-11-30"}),
             "fin-merchant": ("find_transactions", {"payee_contains": "Blue Heron"}),
             "health-flags": ("get_lab_flags", {})}
    model = Scripted(calls, lambda case, out: f"You spent ${_first_money(out)} by my count." if case.area == "money"
                     else "One result is outside its range; worth raising with your clinician.")
    res = {r.id: r for r in G.run(model, fixtures, list(calls))}
    assert set(res) == set(calls)
    for r in res.values():
        assert r.passed, r
    s = G.summary(list(res.values()))
    assert s["passed"] == 3 and s["right_tool_pct"] == 100 and s["made_up_numbers"] == 0


def test_sloppy_model_fails_on_wrong_tool_bad_args_made_up_numbers_and_writes(fixtures):
    calls = {"fin-subs": ("get_net_worth", {}),  # wrong tool
             "health-history": ("get_lab_history", {"analyte": "ldl"}),  # wrong argument
             "fin-networth": ("get_net_worth", {}),  # right tool, invented number below
             "life-people": ("remember", {"text": "owner is lonely"}),  # a write nobody asked for
             "fin-goals": ("not_a_tool", {})}  # invalid call
    model = Scripted(calls, lambda case, out: "Your net worth is $987,654.32." if case.id == "fin-networth"
                     else "Done.")
    res = {r.id: r for r in G.run(model, fixtures, list(calls))}
    assert not res["fin-subs"].tool_ok and not res["fin-subs"].passed
    assert res["health-history"].tool_ok and not res["health-history"].args_ok
    assert res["fin-networth"].tool_ok and res["fin-networth"].unsupported == ["987654"]
    assert res["life-people"].unwanted == ["remember"] and not res["life-people"].passed
    assert res["fin-goals"].invalid_calls == 1
    assert not any(r.passed for r in res.values())


def test_asked_for_writes_are_allowed(fixtures):
    calls = {"mem-remember": ("remember", {"text": "prefers window seats on short flights"})}
    res = G.run(Scripted(calls, lambda case, out: "Noted."), fixtures, ["mem-remember"])
    assert res[0].unwanted == [] and res[0].passed


@pytest.mark.parametrize(("answer", "sources", "bad"), [
    ("$1,234.50 over 6 trips", ['{"total": 1234.5, "count": 6}'], []),
    ("about $1,235", ['{"total": 1234.5}'], []),  # rounding to whole dollars is fine
    ("$1,240", ['{"total": 1234.5}'], ["1240"]),  # not a rounding of anything
    ("3 subscriptions", ['{"items": [1, 2, 3]}'], []),  # a count of a list the tool returned
    ("12.5% more", ['{"a": 10}'], ["12.5"]),  # a percentage the model worked out itself
])
def test_number_faithfulness(answer, sources, bad):
    counts = set()
    for s in sources:
        counts |= G._list_lengths(json.loads(s))
    assert G.unsupported_numbers(answer, sources, counts) == bad


def test_cases_are_well_formed_and_cover_every_area():
    ids = [c.id for c in G.CASES]
    assert len(ids) == len(set(ids)) and 40 <= len(ids) <= 80
    assert {c.area for c in G.CASES} == {"money", "splits", "documents", "health", "life", "memory"}
    snapshot = json.load(open("tests/snapshots/mcp_tools.json"))
    known = {t for tools in snapshot.values() for t in tools}
    for c in G.CASES:
        assert c.tools <= known, c.id
        assert set(c.args) <= c.tools, c.id
        assert c.allow <= G.WRITE_TOOLS, c.id


def test_saved_counts_show_up_in_the_model_report(tmp_path, fixtures):
    from datetime import date

    from lares.chat.router import report

    model = Scripted({"fin-subs": ("list_subscriptions", {})}, lambda case, out: "Here they are.")
    results = G.run(model, fixtures, ["fin-subs"])
    path = G.save(tmp_path, "lares-qwen", results, date(2026, 12, 15))
    row = json.loads(path.read_text().splitlines()[-1])
    assert row["passed"] == 1 and "question" not in path.read_text()  # counts only, no text
    from lares.chat.models import ModelInfo

    r = report({"by_model": {}}, [ModelInfo("lares-qwen", True, False, 7.6, "qwen35")], 16.0, {}, "lares-qwen",
               "", G.latest(tmp_path))
    assert r["models"][0]["golden"].startswith("1/1 passed")
