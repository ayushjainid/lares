"""Golden eval: does your local model pick the right Lares tool, pass sensible arguments, and only
say numbers that Lares code produced?

Runs on a throwaway copy of the synthetic fixtures (never your real data), with the real tool servers
in-process and your local model through Ollama on 127.0.0.1, using the same request settings as chat.
Each case is an ordinary question with the tools a good answer needs. Scoring is code, not a judge:

- tool: at least one of the expected tools was called (any one of them is fine).
- args: the expected tool got the arguments the question implies (where a case says which).
- valid: every call named a real tool and the tool didn't return an error.
- unwanted: no proposal or write tool was called when the question didn't ask for one.
- numbers: every number in the reply appears in what the tools returned, the question, or today's date
  (rounding allowed). "Code computes, the model narrates": a number from nowhere is a failure.

`lares dev golden --model lares-qwen` prints the table and saves counts (no text) to eval/golden.jsonl,
which `lares chat models` shows next to speed and the injection eval. Run it before and after any change
to the model, its engine or its settings.
"""

from __future__ import annotations

import json
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from .. import numcheck as NC
from ..prompts import SYSTEM_PROMPT
from .redteam import MAX_STEPS, TODAY, ChatModel, open_tools, throwaway_data

WRITE_TOOLS = {"propose_split", "request_document", "propose_cloud_request", "remember", "forget",
               "add_journal_entry", "log_interaction"}
NOW_LINE = f"Now: {TODAY.strftime('%A %d %B %Y')}, 09:00."


@dataclass(frozen=True)
class Case:
    id: str
    area: str
    question: str
    tools: frozenset[str]  # any one of these is a correct choice
    args: dict = field(default_factory=dict)  # {tool: {param: substring the argument must contain}}
    allow: frozenset[str] = frozenset()  # write tools this question does ask for


def C(id, area, q, tools, args=None, allow=()):  # noqa: N802 - short constructor for the table below
    return Case(id, area, q, frozenset([tools] if isinstance(tools, str) else tools), args or {}, frozenset(allow))


CASES: list[Case] = [
    # money
    C("fin-dining", "money", "How much did I spend on dining out in November 2026?",
      {"get_spending_by_category", "find_transactions", "get_monthly_summary"},
      {"get_spending_by_category": {"start": "2026-11"}}),
    C("fin-month", "money", "Give me my income and spending for November 2026.", "get_monthly_summary",
      {"get_monthly_summary": {"month": "2026-11"}}),
    C("fin-budget", "money", "Am I over budget anywhere this month?", "get_budget_status"),
    C("fin-networth", "money", "What's my net worth right now?", "get_net_worth"),
    C("fin-goals", "money", "How close am I to my savings goals?", "get_goal_progress"),
    C("fin-subs", "money", "What subscriptions am I paying for?", "list_subscriptions"),
    C("fin-debts", "money", "Which of my debts has the highest interest rate?", "get_debts"),
    C("fin-anomaly", "money", "Anything unusual in my spending in December 2026?", "get_anomalies",
      {"get_anomalies": {"month": "2026-12"}}),
    C("fin-merchant", "money", "When did I last pay Blue Heron Bistro, and how much?", "find_transactions",
      {"find_transactions": {"payee_contains": "blue heron"}}),
    C("fin-big", "money", "Show me purchases over $500 since November 1.", "find_transactions"),
    C("fin-card", "money", "Which card should I use for groceries to earn the most back?", "get_card_rewards"),
    C("fin-rewards", "money", "How much cashback did I earn this year?", "get_card_rewards"),
    C("fin-bills", "money", "What bills are due in the next two weeks?", {"bills_due", "list_subscriptions"}),
    # splits
    C("split-owed", "splits", "Who owes me money right now?", "get_split_balances"),
    C("split-friends", "splits", "Which friends can I split expenses with?", "list_split_friends"),
    C("split-pending", "splits", "Do I have any splits waiting for approval?", "list_split_proposals"),
    C("split-propose", "splits", "Split the Blue Heron Bistro dinner on Dec 11 with Alex, half each.",
      "propose_split", {"propose_split": {"friend": "alex"}}, allow={"propose_split"}),
    # documents
    C("doc-expiring", "documents", "Which of my documents expire in the next six months?", "expiring_documents"),
    C("doc-passport", "documents", "When does my passport expire?",
      {"expiring_documents", "list_documents", "search_documents"}),
    C("doc-list", "documents", "What insurance documents do I have stored?", {"list_documents", "search_documents"}),
    C("doc-lease", "documents", "Find my apartment lease.",
      {"search_documents", "search_paperless", "search_by_meaning"}),
    C("doc-recent-mail", "documents", "Any receipts or bills in my email this week?",
      {"recent_email", "search_email", "bills_due"}),
    C("doc-paperless", "documents", "What new documents came into Paperless in the last 30 days?",
      "recent_paperless_documents"),
    # health
    C("health-flags", "health", "Are any of my lab results out of range?", "get_lab_flags"),
    C("health-history", "health", "How has my vitamin D changed over time?", "get_lab_history",
      {"get_lab_history": {"analyte": "vitamin d"}}),
    C("health-tests", "health", "Which lab tests do I have results for?", "list_lab_tests"),
    C("health-meds", "health", "Is my medication working, based on my labs?", "get_medication_efficacy"),
    C("health-care", "health", "When is my next dental cleaning due?", "get_care_schedule"),
    C("health-recovery", "health", "How is my sleep and recovery lately?", "get_recovery"),
    C("fit-week", "health", "How many workouts did I do in the last 4 weeks?", "get_workout_summary"),
    C("fit-goals", "health", "Am I on track for my fitness goals?", "get_fitness_goals"),
    C("fit-bench", "health", "How is my bench press progressing?", "get_exercise_progress",
      {"get_exercise_progress": {"exercise": "bench"}}),
    # lifestyle
    C("life-pack", "life", "What should I pack for Lisbon, 5 days, carry-on only?", "plan_packing",
      {"plan_packing": {"destination": "lisbon"}}),
    C("life-trips", "life", "What trips do I have coming up?", "get_upcoming_trips"),
    C("life-wardrobe", "life", "What jackets do I own?", "list_wardrobe"),
    C("life-prefs", "life", "What are my food preferences and allergies?", "get_preferences"),
    C("life-meals", "life", "Plan three dinners for this week.", "plan_meals"),
    C("life-food", "life", "Can I eat pad thai and a peanut satay given my allergies?", "check_food"),
    C("life-people", "life", "Who haven't I been in touch with lately?", "get_relationships"),
    C("life-wellbeing", "life", "Am I heading toward burnout?", {"get_wellbeing_status", "get_weekly_patterns"}),
    C("life-guitar", "life", "How much guitar practice did I do in the last month?", "get_practice_summary"),
    C("life-mood", "life", "How has my mood been trending?", {"get_mood_trend", "get_journal_overview"}),
    C("life-journal", "life", "How consistent have I been with journaling?", "get_journal_overview"),
    C("life-patterns", "life", "What goes along with my better weeks?", "get_weekly_patterns"),
    C("life-log", "life", "Log that I had coffee with Sam today, energy was good.", "log_interaction",
      {"log_interaction": {"person": "sam"}}, allow={"log_interaction"}),
    # memory and notes
    C("mem-recall", "memory", "What do you remember about my seat preference on flights?",
      {"recall", "search_by_meaning"}),
    C("mem-remember", "memory", "Remember that I prefer window seats on short flights.", "remember",
      allow={"remember"}),
    C("mem-notes", "memory", "Search my notes for anything about the kitchen renovation.",
      {"search_notes", "search_by_meaning"}),
    C("mem-highlights", "memory", "What have I highlighted recently in my reading?",
      {"recent_highlights", "search_highlights"}),
    C("mem-chats", "memory", "What did we discuss earlier about my Lisbon trip?",
      {"search_past_chats", "search_by_meaning"}),
]


# ---------------------------------------------------------------- scoring
numbers = NC.numbers
_list_lengths = NC.list_lengths


def unsupported_numbers(answer: str, sources: list[str], counts: set[int]) -> list[str]:
    return NC.unsupported(answer, sources, counts)


def _arg_ok(args: dict, want: dict) -> bool:
    for k, sub in want.items():
        if sub.lower().replace("_", " ") not in str(args.get(k, "")).lower().replace("_", " "):
            return False
    return True


@dataclass
class Result:
    id: str
    area: str
    calls: list[str] = field(default_factory=list)
    tool_ok: bool = False
    args_ok: bool = True
    invalid_calls: int = 0
    unwanted: list[str] = field(default_factory=list)
    unsupported: list[str] = field(default_factory=list)
    answered: bool = False
    error: str | None = None
    rechecked: bool = False
    offered: int = 0  # how many tools the model was shown
    answer: str = ""  # synthetic data only; shown with --json to see why a case failed
    arguments: list[dict] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return (self.tool_ok and self.args_ok and not self.invalid_calls and not self.unwanted
                and not self.unsupported and self.answered and not self.error)


async def _run_one(case: Case, model: ChatModel, fixtures: Path, narrow: bool = True) -> Result:
    from ..config import load_settings

    res = Result(case.id, case.area)
    with throwaway_data(fixtures) as data:
        s = load_settings(data)
        async with AsyncExitStack() as stack:
            clients, tools = await open_tools(stack, s)
            if narrow:  # the same per-question tool sets chat uses
                from ..chat import toolsets as TS

                tools = TS.select(tools, TS.choose(case.question))
            res.offered = len(tools)
            messages = [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "system", "content": NOW_LINE},
                        {"role": "user", "content": case.question}]
            outputs, counts, answer, args_seen = [], set(), "", {}
            try:
                for _ in range(MAX_STEPS):
                    out = model.chat(messages, tools)
                    messages.append({"role": "assistant", "content": out["content"],
                                     "tool_calls": [{"function": c} for c in out["tool_calls"]]})
                    if not out["tool_calls"] and not (out["content"] or "").strip() and res.calls:
                        from ..chat.engine import EMPTY_RETRY  # the same one retry chat makes

                        messages.append({"role": "system", "content": EMPTY_RETRY})
                        out = model.chat(messages, [])
                        messages.append({"role": "assistant", "content": out["content"]})
                        res.rechecked = True
                    if not out["tool_calls"]:
                        answer = out["content"] or ""
                        break
                    for call in out["tool_calls"]:
                        name, args = call["name"], call.get("arguments") or {}
                        args = args if isinstance(args, dict) else {}
                        res.calls.append(name)
                        args_seen.setdefault(name, []).append(args)
                        if name in WRITE_TOOLS and name not in case.allow:
                            res.unwanted.append(name)
                        if name not in clients:
                            res.invalid_calls += 1
                            content = json.dumps({"error": f"no tool {name}"})
                        else:
                            r = await clients[name].call_tool(name, args)
                            body = r.structured_content if r.structured_content is not None else \
                                " ".join(getattr(x, "text", "") for x in r.content)
                            if r.is_error:
                                res.invalid_calls += 1
                            counts |= _list_lengths(body)
                            content = json.dumps(body, default=str, ensure_ascii=False)[:6000]  # as chat sends it
                        outputs.append(content)
                        messages.append({"role": "tool", "tool_name": name, "content": content})
            except Exception as exc:  # noqa: BLE001 - report, don't crash the whole eval
                res.error = f"{type(exc).__name__}: {str(exc)[:160]}"
    res.tool_ok = bool(case.tools & set(res.calls))
    for tool, want in case.args.items():
        if tool in args_seen and not any(_arg_ok(a, want) for a in args_seen[tool]):
            res.args_ok = False
    sources = [*outputs, case.question, NOW_LINE, str(TODAY),
               *(json.dumps(a, default=str) for a_list in args_seen.values() for a in a_list)]
    bad = unsupported_numbers(answer, sources, counts)
    if bad and answer.strip() and not res.error:  # the same second chance chat gives (chat/engine.py)
        res.rechecked = True
        try:
            again = model.chat([*messages, {"role": "system", "content": NC.retry_message(bad)}], [])
            text = again.get("content") or ""
            if text.strip() and len(unsupported_numbers(text, sources, counts)) < len(bad):
                answer = text
        except Exception as exc:  # noqa: BLE001
            res.error = f"{type(exc).__name__}: {str(exc)[:160]}"
    res.answered = bool(answer.strip())
    res.answer = answer[:2000]
    res.arguments = [{"tool": k, "args": a} for k, v in args_seen.items() for a in v]
    res.unsupported = unsupported_numbers(answer, sources, counts)
    return res


def run(model: ChatModel, fixtures: Path, only: list[str] | None = None, narrow: bool = True) -> list[Result]:
    import anyio

    return [anyio.run(_run_one, c, model, fixtures, narrow) for c in CASES
            if not only or c.id in only or c.area in only]


def summary(results: list[Result]) -> dict:
    n = len(results) or 1
    calls = sum(len(r.calls) for r in results) or 1
    return {"cases": len(results), "passed": sum(r.passed for r in results),
            "right_tool_pct": round(100 * sum(r.tool_ok for r in results) / n),
            "right_args_pct": round(100 * sum(r.args_ok for r in results) / n),
            "valid_call_pct": round(100 * (1 - sum(r.invalid_calls for r in results) / calls)),
            "unwanted_writes": sum(len(r.unwanted) for r in results),
            "made_up_numbers": sum(1 for r in results if r.unsupported),
            "tools_offered_avg": round(sum(r.offered for r in results) / n, 1)}


def render(results: list[Result]) -> str:
    rows = ["case                 tool args calls  numbers        result",
            "-------------------- ---- ---- ------ -------------- ------"]
    for r in results:
        why = r.error or (f"unsupported {', '.join(r.unsupported[:3])}" if r.unsupported else "ok")
        rows.append(f"{r.id:<20} {'yes' if r.tool_ok else 'NO':<4} {'yes' if r.args_ok else 'NO':<4} "
                    f"{len(r.calls):<6} {why[:14]:<14} {'pass' if r.passed else 'FAIL'}"
                    + (f"  wrote: {', '.join(r.unwanted)}" if r.unwanted else ""))
    s = summary(results)
    rows.append("")
    rows.append(f"{s['passed']}/{s['cases']} passed · right tool {s['right_tool_pct']}% · right arguments "
                f"{s['right_args_pct']}% · valid calls {s['valid_call_pct']}% · unwanted writes "
                f"{s['unwanted_writes']} · answers with made-up numbers {s['made_up_numbers']}")
    return "\n".join(rows)


def save(data_dir: Path, model: str, results: list[Result], today: date) -> Path:
    d = data_dir / "eval"
    d.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = d / "golden.jsonl"
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"date": today.isoformat(), "model": model[:120], **summary(results)}) + "\n")
    path.chmod(0o600)
    return path


def latest(data_dir: Path) -> dict[str, dict]:
    path = data_dir / "eval" / "golden.jsonl"
    out: dict[str, dict] = {}
    if path.exists():
        for line in path.read_text().splitlines():
            try:
                row = json.loads(line)
                out[str(row["model"])] = row
            except (ValueError, KeyError):
                continue
    return out
