"""Which Lares tools a chat turn offers the model, chosen by code from the question's words.

Small local models pick tools worse as the list grows: offering all ~60 tools on every turn costs
accuracy and prompt time. So each area of life has its own short tool set, and code (not the model)
decides which areas a question touches. Questions that span areas ("get ready for my trip") get a
fixed plan: the union of the areas that question type always needs. A question that matches no area,
or a follow-up like "and last month?", falls back to the previous question's areas and then to every
tool, so nothing becomes unreachable.

The memory tools (recall, search by meaning, past chats) stay in every set: they are how the model
finds what isn't in a structured area.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

CORE = frozenset({"recall", "search_by_meaning", "search_past_chats"})

AREAS: dict[str, frozenset[str]] = {
    "money": frozenset({
        "explain_net_worth_change", "find_transactions", "get_anomalies", "get_budget_status",
        "get_card_rewards", "get_debts", "get_goal_progress", "get_monthly_summary", "get_net_worth",
        "get_spending_by_category", "list_subscriptions", "bills_due"}),
    "splits": frozenset({"get_split_balances", "list_split_friends", "list_split_proposals", "propose_split",
                         "find_transactions"}),
    "documents": frozenset({
        "bills_due", "expiring_documents", "find_documents", "list_documents", "read_document_text",
        "read_paperless_document",
        "recent_email", "recent_paperless_documents", "request_document", "search_documents", "search_email",
        "search_paperless"}),
    "health": frozenset({
        "get_care_schedule", "get_exercise_progress", "get_fitness_goals", "get_lab_flags", "get_lab_history",
        "get_medication_efficacy", "get_recovery", "get_skin_hair_log", "get_workout_summary", "list_lab_tests"}),
    "wellbeing": frozenset({
        "add_journal_entry", "get_journal_overview", "get_mood_trend", "get_wellbeing_status",
        "get_weekly_patterns", "read_journal", "get_practice_summary", "get_recovery"}),
    "people": frozenset({"get_relationships", "log_interaction", "list_split_friends", "get_split_balances"}),
    "travel": frozenset({"get_upcoming_trips", "plan_packing", "list_wardrobe", "get_preferences",
                         "expiring_documents", "get_calendar"}),
    "email": frozenset({"email_needs_me", "search_email", "recent_email", "bills_due", "get_calendar"}),
    "calendar": frozenset({"get_calendar", "email_needs_me", "get_upcoming_trips", "get_relationships"}),
    "food": frozenset({"get_preferences", "check_food", "plan_meals"}),
    "notes": frozenset({"read_wiki", "read_note", "recall", "remember", "forget", "recent_highlights", "search_highlights",
                        "search_notes", "search_by_meaning", "search_past_chats"}),
    "cloud": frozenset({"get_cloud_answer", "list_cloud_requests", "propose_cloud_request"}),
}

_W = r"\b(?:{})\b"
WORDS: dict[str, re.Pattern] = {k: re.compile(_W.format(v), re.I) for k, v in {
    "money": r"spen[dt]\w*|spending|budget\w*|net worth|money|income|sav(?:e|ed|ing|ings)|goals?|subscriptions?|"
             r"debts?|loans?|interest|cards?|cashback|rewards?|points|bills?|paid|pay|purchases?|bought|"
             r"transactions?|charges?|merchant|bank|account|invest\w*|portfolio|cash ?flow|expensive|cost|\$\d+|"
             r"unusual|anomal\w*|dining|groceries|rent|afford|balances?",
    "splits": r"splits?|splitting|owes?|owed|split ?wise|half each|settle\w*|iou",
    "documents": r"documents?|docs?|passport|licen[cs]e|insurance|lease|contract|receipts?|paperless|"
                 r"e-?mails?|inbox|expir\w*|renew\w*|warranty|policy|tax(?:es)?|statement|letter|certificate|visa|"
                 r"scan\w*|file[ds]?|pdf|transcripts?|degree|diploma|mark ?sheets?|ssn|social security|"
                 r"birth certificate|green card|registration|vault",
    "health": r"labs?|blood|vitamin|cholesterol|glucose|a1c|results?|medicat\w*|medicine|meds|pills?|doctor|"
              r"dentist|dental|clinic\w*|checkup|check-up|physical|vaccin\w*|sleep|recovery|hrv|steps|"
              r"workouts?|exercis\w*|gym|lift\w*|bench|squat|deadlift|run(?:ning)?|fitness|training|weight|health|"
              r"skin\w*|skincare|acne|breakouts?|pimples?|moisturi[sz]\w*|sunscreen|spf|serum|cleanser|hair|scalp|"
              r"dandruff|shedding|routine",
    "wellbeing": r"mood|journal\w*|feel(?:ing)?s?|burn ?out|stress\w*|anxi\w*|energy|wellbeing|well-being|"
                 r"happ\w*|better weeks|worse weeks|patterns?|practi[cs]e|guitar|hobb\w*|streak|check-?in",
    "people": r"friends?|family|mom|dad|partner|date[sd]?|dating|relationships?|touch|catch up|"
              r"birthday|coffee with|dinner with|met|meet(?:ing)?|call(?:ed)? \w+|people|person",
    "travel": r"trips?|travel\w*|pack\w*|flights?|fly(?:ing)?|vacation|holiday|carry-?on|luggage|suitcase|"
              r"wardrobe|clothes|jackets?|shirts?|shoes|wear|outfit\w*|lisbon|airport",
    "food": r"food|eat(?:ing)?|meals?|dinners?|lunch|breakfast|recipes?|cook\w*|allerg\w*|diet\w*|"
            r"restaurant|snacks?|peanut|vegetarian|vegan",
    "notes": r"remember|remind me what|notes?|obsidian|wiki|what have i (?:read|learn(?:ed|t))|topics?|"
             r"highlights?|readwise|reading|books?|articles?|papers?|"
             r"discuss\w*|talked about|earlier|forget|memory|memories|saved",
    "cloud": r"cloud|claude|bigger model|frontier",
    "email": r"e-?mails?|inbox|gmail|mail|repl(?:y|ies|ied)|respond\w*|follow(?:ed)?[ -]?ups?|waiting on|"
             r"to-?dos?|tasks?|attention|unread|invites?|invitations?|rsvp|security alert",
    "calendar": r"calendar|schedule\w*|agenda|meetings?|events?|invites?|busy|free (?:on|at|this|tomorrow)|"
                r"what'?s on|my day|today|tomorrow|this week|next week|monday|tuesday|wednesday|thursday|friday|"
                r"saturday|sunday",
}.items()}

# Question types that always need several areas: (words, areas). Checked before single areas.
PLANS: list[tuple[re.Pattern, tuple[str, ...], str]] = [
    (re.compile(r"\b(?:get ready|prepare|prep)\b.*\b(?:trip|travel|flight)|\b(?:trip|travel|flight)\b.*\bready\b", re.I),
     ("travel", "documents", "money"), "trip prep"),
    (re.compile(r"\b(?:doctor|clinician|appointment|visit|physical|checkup|check-up)\b", re.I),
     ("health", "documents", "wellbeing"), "clinician visit"),
    (re.compile(r"\b(?:how am i doing|how was my (?:week|month)|weekly review|monthly review|my week|"
                r"review my (?:week|month)|what changed)\b", re.I),
     ("money", "health", "wellbeing"), "review"),
]


@dataclass(frozen=True)
class Choice:
    areas: tuple[str, ...]  # empty means every tool
    plan: str = ""
    reason: str = ""

    @property
    def all_tools(self) -> bool:
        return not self.areas


def choose(text: str, previous: str = "") -> Choice:
    """Areas for this question; falls back to the previous question's areas, then to all tools."""
    for words, areas, name in PLANS:
        if words.search(text or ""):
            return Choice(areas, name, f"plan: {name}")
    hits = tuple(a for a, w in WORDS.items() if w.search(text or ""))
    if hits:
        return Choice(hits, "", "matched " + ", ".join(hits))
    if previous:
        prev = choose(previous)
        if not prev.all_tools:
            return Choice(prev.areas, prev.plan, "follow-up: " + prev.reason)
    return Choice((), "", "no area matched")


def names_for(choice: Choice) -> frozenset[str] | None:
    """Tool names to offer, or None for every tool."""
    if choice.all_tools:
        return None
    out = set(CORE)
    for a in choice.areas:
        out |= AREAS.get(a, frozenset())
    return frozenset(out)


def select(tools: list[dict], choice: Choice) -> list[dict]:
    """The tool list (each {"name", ...}) narrowed to the choice, keeping the given order."""
    names = names_for(choice)
    if names is None:
        return tools
    picked = [t for t in tools if t["name"] in names]
    return picked or tools  # never offer nothing: an unknown server setup falls back to everything


def label(choice: Choice) -> str:
    if choice.all_tools:
        return "all areas"
    return ", ".join(choice.areas)
