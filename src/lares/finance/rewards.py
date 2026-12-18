"""Card rewards, worked out by code: what each card earned, which card is best for each category, and what
paying with a different card would have earned. Nothing is looked up online.

You describe your cards once (Finance → Cards, kept in finance/cards.json): a base rate, bonus rates for
some of your own categories (with an optional spend cap per year, quarter or month), what a point is
worth in cents (1.0 for plain cashback) and the annual fee. A card is linked to its ledger account
(Liabilities:CreditCard:...) so its spending counts; a card you hold but haven't imported yet can be left
unlinked and still be suggested.

Rates are "per dollar": 3 means 3% cashback, or 3 points per dollar worth `cpp` cents each. Earned
rewards are estimates from your rules; your statement is the source of truth. Refunds take rewards back.
"""

from __future__ import annotations

import json
import re
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

from .analytics import under
from .categorize import CATEGORY_RE, category_of
from .ledger import Ledger, Txn

CARDS_FILE = "cards.json"
PERIODS = ("year", "quarter", "month")
CENT = Decimal("0.01")
MAX_CARDS, MAX_RULES = 12, 8
# Usually paid by bank transfer, or a card would charge a fee: never suggested for a card.
NOT_ON_CARDS = ("Expenses:Home:Rent", "Expenses:Taxes", "Expenses:Uncategorized")


class RewardsError(RuntimeError):
    pass


@dataclass
class Rule:
    categories: list[str]
    rate: float
    cap: float = 0.0  # spend at this rate per period; 0 = no cap
    period: str = "year"


@dataclass
class Card:
    name: str
    account: str = ""  # ledger account, or "" if not in the ledger yet
    base: float = 1.0
    cpp: float = 1.0  # cents per point (1.0 for cashback)
    fee: float = 0.0  # annual fee
    rules: list[Rule] = field(default_factory=list)

    def rate_for(self, category: str) -> tuple[float, int | None]:
        """(rate, rule index) for a category: the best matching bonus rule, else the base rate."""
        best: tuple[float, int | None] = (self.base, None)
        for i, r in enumerate(self.rules):
            if any(category == c or category.startswith(c + ":") for c in r.categories) and r.rate > best[0]:
                best = (r.rate, i)
        return best


def _name_ok(name: str) -> str:
    name = re.sub(r"\s+", " ", name or "").strip()[:40]
    if not name or not re.fullmatch(r"[\w .&'+-]+", name):
        raise RewardsError("give the card a short name (letters, numbers, spaces)")
    return name


def _num(x, lo: float, hi: float, what: str) -> float:
    try:
        v = float(x)
    except (TypeError, ValueError):
        raise RewardsError(f"check the {what}") from None
    if not lo <= v <= hi:
        raise RewardsError(f"the {what} should be between {lo:g} and {hi:g}")
    return v


def validate(card: Card, ledger: Ledger | None = None) -> Card:
    card.name = _name_ok(card.name)
    if card.account:
        if not card.account.startswith("Liabilities:") or (ledger and card.account not in ledger.open_accounts):
            raise RewardsError("link the card to one of your credit card accounts, or leave it unlinked")
    card.base = _num(card.base, 0, 20, "base rate")
    card.cpp = _num(card.cpp, 0.1, 5, "value of a point")
    card.fee = _num(card.fee, 0, 5000, "annual fee")
    rules = []
    for r in card.rules[:MAX_RULES]:
        cats = [c for c in r.categories if CATEGORY_RE.fullmatch(c) and c.startswith("Expenses:")][:20]
        if not cats:
            continue
        if r.period not in PERIODS:
            raise RewardsError("a cap is per year, quarter or month")
        rules.append(Rule(cats, _num(r.rate, 0, 20, "bonus rate"), _num(r.cap or 0, 0, 1e6, "cap"), r.period))
    card.rules = rules
    return card


def load_cards(finance_dir: Path) -> list[Card]:
    path = Path(finance_dir) / CARDS_FILE
    try:
        raw = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
        cards = []
        for c in raw[:MAX_CARDS]:
            rules = [Rule(**{k: v for k, v in r.items() if k in Rule.__dataclass_fields__}) for r in c.get("rules", [])]
            card = Card(**{k: v for k, v in c.items() if k in Card.__dataclass_fields__ and k != "rules"}, rules=rules)
            cards.append(validate(card))
        return cards
    except (ValueError, TypeError, OSError, RewardsError, AttributeError):
        return []


def save_cards(finance_dir: Path, cards: list[Card]) -> None:
    if len(cards) > MAX_CARDS:
        raise RewardsError(f"up to {MAX_CARDS} cards")
    names = [c.name.lower() for c in cards]
    if len(set(names)) != len(names):
        raise RewardsError("two cards have the same name")
    path = Path(finance_dir) / CARDS_FILE
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps([asdict(c) for c in cards], indent=1), encoding="utf-8")
    tmp.replace(path)


def upsert(finance_dir: Path, ledger: Ledger, card: Card, old_name: str = "") -> None:
    card = validate(card, ledger)
    cards = [c for c in load_cards(finance_dir) if c.name.lower() not in (old_name.lower(), card.name.lower())]
    if card.account and any(c.account == card.account for c in cards):
        raise RewardsError("another card is already linked to that account")
    save_cards(finance_dir, cards + [card])


def remove(finance_dir: Path, name: str) -> None:
    save_cards(finance_dir, [c for c in load_cards(finance_dir) if c.name.lower() != name.lower()])


# ---- what you earned ----

def _period_key(d: date, period: str) -> tuple:
    return (d.year,) if period == "year" else (d.year, (d.month - 1) // 3) if period == "quarter" else (d.year, d.month)


def _value(spend: Decimal, rate: float, cpp: float) -> Decimal:
    return (spend * Decimal(str(rate)) * Decimal(str(cpp)) / 100).quantize(CENT, ROUND_HALF_UP)


@dataclass
class Earn:
    txn_id: str
    card: str
    category: str
    spend: Decimal
    rate: float
    reward: Decimal
    best_card: str
    best_rate: float
    best_reward: Decimal

    @property
    def missed(self) -> Decimal:
        return max(self.best_reward - self.reward, Decimal(0))


def _card_postings(t: Txn, by_account: dict[str, Card]) -> Card | None:
    return next((by_account[p.account] for p in t.postings if p.account in by_account), None)


def _category_postings(t: Txn) -> list[tuple[str, Decimal]]:
    return [(p.account, p.units.number) for p in t.postings
            if p.units is not None and p.units.currency == "USD" and under(p.account, "Expenses")]


def best_for(cards: list[Card], category: str) -> tuple[Card | None, float]:
    """The card with the highest value per dollar for a category (bonus caps aside)."""
    best, value = None, -1.0
    for c in cards:
        rate, _ = c.rate_for(category)
        if rate * c.cpp > value:
            best, value = c, rate * c.cpp
    return best, max(value, 0.0)


def earnings(ledger: Ledger, cards: list[Card], start: date, end: date) -> list[Earn]:
    """Rewards on each card-paid expense from `start` to `end` (exclusive), caps applied in date order.
    Caps are counted from the start of each cap period, so they're right even for a mid-year start."""
    by_account = {c.account: c for c in cards if c.account}
    if not by_account:
        return []
    used: dict[tuple, Decimal] = defaultdict(Decimal)
    out = []
    for t in ledger.transactions:
        if t.date >= end:
            break
        card = _card_postings(t, by_account)
        if card is None:
            continue
        for cat, spend in _category_postings(t):
            rate, idx = card.rate_for(cat)
            if idx is not None and card.rules[idx].cap:
                rule = card.rules[idx]
                key = (card.name, idx, _period_key(t.date, rule.period))
                room = max(Decimal(str(rule.cap)) - used[key], Decimal(0))
                at_bonus = min(max(spend, Decimal(0)), room)
                used[key] += at_bonus
                reward = _value(at_bonus, rate, card.cpp) + _value(spend - at_bonus, card.base, card.cpp)
                eff = float(reward / spend * 100 / Decimal(str(card.cpp))) if spend else rate
            else:
                reward, eff = _value(spend, rate, card.cpp), rate
            if t.date < start:
                continue
            best, best_value = best_for(cards, cat)
            best_reward = (spend * Decimal(str(best_value)) / 100).quantize(CENT, ROUND_HALF_UP)
            if best is not None and best.name == card.name:
                best_reward = max(best_reward, reward)
            out.append(Earn(t.id, card.name, cat, spend, round(eff, 2), reward,
                            best.name if best else card.name, round(best_value, 2), max(best_reward, reward)))
    return out


@dataclass
class CardSummary:
    card: Card
    spend: Decimal
    earned: Decimal

    @property
    def effective(self) -> float:
        return float(self.earned / self.spend * 100) if self.spend > 0 else 0.0


@dataclass
class Summary:
    start: date
    end: date
    cards: list[CardSummary]
    earned: Decimal
    missed: Decimal
    missed_by_category: list[tuple[str, Decimal, str]]  # category, missed, better card
    best_by_category: list[tuple[str, Decimal, str, float]]  # category, your spend, best card, value per $ (%)


def summary(ledger: Ledger, cards: list[Card], start: date, end: date) -> Summary:
    rows = earnings(ledger, cards, start, end)
    per: dict[str, list[Earn]] = defaultdict(list)
    for e in rows:
        per[e.card].append(e)
    card_rows = [CardSummary(c, sum((e.spend for e in per[c.name]), Decimal(0)), sum((e.reward for e in per[c.name]),
                             Decimal(0))) for c in cards]
    missed: dict[str, Decimal] = defaultdict(Decimal)
    better: dict[str, str] = {}
    for e in rows:
        if e.missed > 0:
            missed[e.category] += e.missed
            better[e.category] = e.best_card
    spend_by: dict[str, Decimal] = defaultdict(Decimal)
    for t in ledger.transactions:
        if start <= t.date < end:
            for cat, v in _category_postings(t):
                spend_by[cat] += v
    best = []
    for cat, v in sorted(spend_by.items(), key=lambda kv: -kv[1]):
        if v <= 0 or cat.startswith(NOT_ON_CARDS):
            continue
        card, value = best_for(cards, cat)
        if card is not None:
            best.append((cat, v, card.name, round(value, 2)))
    return Summary(start, end, card_rows, sum((e.reward for e in rows), Decimal(0)), sum(missed.values(), Decimal(0)),
                   sorted(((k, v, better[k]) for k, v in missed.items()), key=lambda x: -x[1]), best)


def for_transaction(ledger: Ledger, cards: list[Card], t: Txn) -> list[Earn]:
    """Reward rows for one transaction (caps counted from the start of each cap period)."""
    return [e for e in earnings(ledger, cards, t.date, t.date + timedelta(days=1)) if e.txn_id == t.id]


def best_for_txn(ledger: Ledger, cards: list[Card], t: Txn) -> tuple[Card | None, float]:
    cats = _category_postings(t)
    if not cats:
        return None, 0.0
    cat = max(cats, key=lambda kv: kv[1])[0]
    return (None, 0.0) if cat.startswith(NOT_ON_CARDS) else best_for(cards, cat)


def category_for_merchant(ledger: Ledger, merchant: str) -> str | None:
    """The category you've most often used for a merchant (by name words), or None."""
    from .categorize import merchant_key

    key = merchant_key(merchant)
    if not key:
        return None
    seen: dict[str, int] = defaultdict(int)
    for t in ledger.transactions:
        if merchant_key(t.payee) == key or (key.split()[0] in merchant_key(t.payee).split()):
            c = category_of(t)
            if c.startswith("Expenses:"):
                seen[c] += 1
    return max(seen, key=seen.get) if seen else None


@dataclass
class FeeCheck:
    card: str
    fee: Decimal
    extra: Decimal  # a year's extra rewards over your other cards, on the categories where this card wins

    @property
    def worth_it(self) -> bool:
        return self.extra >= self.fee


def fee_checks(s: Summary, cards: list[Card]) -> list[FeeCheck]:
    days = max((s.end - s.start).days, 1)
    out = []
    for c in cards:
        if not c.fee:
            continue
        others = [o for o in cards if o.name != c.name]
        extra = Decimal(0)
        for cat, spend, _, _ in s.best_by_category:
            mine = c.rate_for(cat)[0] * c.cpp
            theirs = max((o.rate_for(cat)[0] * o.cpp for o in others), default=0.0)
            if mine > theirs:
                extra += spend * Decimal(str(mine - theirs)) / 100
        out.append(FeeCheck(c.name, Decimal(str(c.fee)), (extra * 365 / days).quantize(CENT, ROUND_HALF_UP)))
    return out


def bank_could_earn(ledger: Ledger, cards: list[Card], start: date, end: date) -> Decimal:
    """Rewards the best card would have paid on spending that went straight from a bank account (rent and
    taxes left out: cards usually charge a fee there)."""
    total = Decimal(0)
    for t in ledger.transactions:
        if not start <= t.date < end or not any(under(p.account, "Assets:Bank") for p in t.postings):
            continue
        for cat, v in _category_postings(t):
            if not cat.startswith(NOT_ON_CARDS):
                total += v * Decimal(str(best_for(cards, cat)[1])) / 100
    return total.quantize(CENT, ROUND_HALF_UP)
