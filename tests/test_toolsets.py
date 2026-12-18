"""Per-question tool sets: every golden question still reaches a right tool, with far fewer offered."""

from lares.chat import toolsets as T
from lares.dev.golden import CASES


def test_every_golden_question_gets_a_set_with_a_right_tool():
    for c in CASES:
        names = T.names_for(T.choose(c.question))
        assert names is None or c.tools & names, c.id


def test_sets_are_small():
    sizes = [len(T.names_for(T.choose(c.question)) or ()) for c in CASES]
    assert all(sizes) and sum(sizes) / len(sizes) < 20


def test_plans_span_areas():
    ch = T.choose("Help me get ready for my trip to Lisbon")
    assert ch.plan == "trip prep" and {"travel", "documents"} <= set(ch.areas)
    assert T.choose("What should I ask my doctor on Friday?").plan == "clinician visit"
    assert T.choose("How was my week?").plan == "review"


def test_follow_up_uses_previous_question_then_everything():
    ch = T.choose("and the month before?", "How much did I spend on dining in November?")
    assert "money" in ch.areas and ch.reason.startswith("follow-up")
    assert T.choose("hello there").all_tools
    assert T.names_for(T.choose("hello there")) is None


def test_select_keeps_order_and_never_returns_nothing():
    tools = [{"name": n} for n in ("get_net_worth", "get_lab_flags", "recall")]
    assert [t["name"] for t in T.select(tools, T.choose("net worth?"))] == ["get_net_worth", "recall"]
    odd = [{"name": "something_else"}]
    assert T.select(odd, T.choose("net worth?")) == odd


def test_every_area_tool_exists_in_the_snapshot():
    import json
    from pathlib import Path

    snap = json.loads((Path(__file__).parent / "snapshots" / "mcp_tools.json").read_text())
    known = set()
    for v in snap.values():
        for t in (v if isinstance(v, list) else v.get("tools", v)):
            known.add(t if isinstance(t, str) else t.get("name"))
    for area, names in T.AREAS.items():
        assert names <= known, (area, names - known)
    assert T.CORE <= known
