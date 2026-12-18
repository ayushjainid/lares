import anyio
from mcp.client.client import Client

from lares.mcp_finance import build_finance_server
from lares.mcp_splitwise import build_splitwise_server

from .conftest import TODAY


def call(server, name, args=None):
    async def go():
        async with Client(server) as c:
            return await c.call_tool(name, args or {})
    return anyio.run(go)


def tools(server):
    async def go():
        async with Client(server) as c:
            return (await c.list_tools()).tools
    return anyio.run(go)


def test_finance_tools_are_all_read_only(settings):
    server = build_finance_server(settings, today=lambda: TODAY)
    ts = tools(server)
    assert {t.name for t in ts} == {"get_monthly_summary", "get_spending_by_category", "get_budget_status",
                                    "get_goal_progress", "get_net_worth", "find_transactions", "get_anomalies", "list_subscriptions",
                                    "get_debts", "get_card_rewards", "explain_net_worth_change"}
    assert all(t.annotations.read_only_hint for t in ts)


def test_explain_net_worth_change_tool_adds_up(settings):
    from decimal import Decimal

    server = build_finance_server(settings, today=lambda: TODAY)
    res = call(server, "explain_net_worth_change", {"start": "2026-11-14"})
    assert not res.is_error
    data = res.structured_content
    assert sum((Decimal(v) for v in data["parts"].values()), Decimal(0)) == Decimal(data["change"])
    assert call(server, "explain_net_worth_change", {"start": "not-a-date"}).is_error


def test_finance_tool_call_returns_structured_numbers(settings):
    server = build_finance_server(settings, today=lambda: TODAY)
    res = call(server, "get_budget_status", {"month": "2026-12"})
    assert not res.is_error
    assert res.structured_content["days_in_month"] == 31
    bad = call(server, "get_budget_status", {"month": "December"})
    assert bad.is_error


def test_splitwise_server_has_no_approve_or_send_tool(broker):
    names = {t.name for t in tools(build_splitwise_server(broker))}
    assert names == {"list_split_friends", "propose_split", "list_split_proposals", "get_split_balances"}
    assert not any("approve" in n or "send" in n for n in names)


def test_propose_via_mcp_sends_nothing(broker, ledger, fake_sw):
    dinner = next(t for t in ledger.transactions if t.payee == "BLUE HERON BISTRO" and t.date.isoformat() == "2026-12-11")
    res = call(build_splitwise_server(broker), "propose_split", {"transaction_id": dinner.id, "friend": "Alex T."})
    assert not res.is_error
    assert res.structured_content["sent"] is False and res.structured_content["friend_owes"] == "64.30"
    assert fake_sw.posted() == []
