"""The Today recap: everything that needs the owner, ranked, from every module.

Code decides what's urgent; nothing here is written by the model. Each module is computed
independently, so a broken or missing module becomes one "couldn't check" line instead of
taking the page down. Untrusted text (merchant names) is cleaned before it's shown.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import date, timedelta
from decimal import Decimal

from .config import Settings
from .textsafe import clean_untrusted

NOW, WEEK, GLANCE = "now", "week", "glance"


@dataclass
class Item:
    section: str  # now | week | glance
    area: str  # Finance, Health, ...
    title: str
    detail: str = ""
    link: str | None = None
    rank: int = 50  # lower = higher on the page within a section


@dataclass
class Today:
    as_of: str
    items: list[Item] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def section(self, name: str) -> list[Item]:
        return sorted((i for i in self.items if i.section == name), key=lambda i: (i.rank, i.area, i.title))

    def as_dict(self) -> dict:
        return {"as_of": self.as_of, "errors": self.errors,
                **{s: [asdict(i) for i in self.section(s)] for s in (NOW, WEEK, GLANCE)}}


REPORT_FOR = {"Finance": "/reports/finance", "Health": "/reports/health", "Fitness": "/reports/health",
              "Wellbeing": "/reports/lifestyle", "People": "/reports/lifestyle", "Hobbies": "/reports/lifestyle"}


def compact(items: list[Item], per_area: int = 4) -> list[Item]:
    """Keep the top `per_area` lines of each area (items arrive ranked); fold the rest into one line."""
    kept, extra = [], {}
    for i in items:
        n = sum(1 for k in kept if k.area == i.area)
        if n < per_area:
            kept.append(i)
        else:
            extra[i.area] = extra.get(i.area, 0) + 1
    for area, n in extra.items():
        kept.append(Item(WEEK, area, f"+{n} more in {area}", "", REPORT_FOR.get(area), 99))
    return kept


def _money(v) -> str:
    return f"${float(v):,.0f}"


# ------------------------------------------------------------------ per-module collectors

def finance(s: Settings, today: date) -> list[Item]:
    from .finance import analytics as A
    from .finance.ledger import Ledger

    if not s.ledger_path.exists():
        return []
    led = Ledger.load(s.ledger_path)
    out: list[Item] = []
    for b in A.budget_status(led, None, today)["budgets"]:
        name = b["account"].split(":", 1)[-1].replace(":", " › ")
        if b["status"] == "over":
            out.append(Item(WEEK, "Finance", f"{name} budget is over",
                            f"{_money(b['actual'])} of {_money(b['budget'])}", "/finance/budgets", 20))
        elif b["status"] == "at_risk":
            out.append(Item(WEEK, "Finance", f"{name} budget on track to go over",
                            f"{_money(b['actual'])} of {_money(b['budget'])}, projected "
                            f"{_money(b['projected_month_end'])}", "/finance/budgets", 30))
    for f in A.anomalies(led, None, today)["findings"]:
        kind = f["type"].replace("_", " ")
        payee = clean_untrusted(f.get("payee") or "", 40)
        rank = 15 if f["type"] == "possible_duplicate" else 40
        out.append(Item(WEEK, "Finance", f"{kind.capitalize()}: {payee}",
                        f"{_money(f['amount'])} · {f['detail']}" if f.get("amount") else f["detail"],
                        "/finance/transactions", rank))
    for g in A.goal_progress(led, today)["goals"]:
        if g["status"] not in ("on_track", "done"):
            out.append(Item(WEEK, "Finance", f"Goal behind: {g['name']}",
                            f"{g['pct_complete']}% of {_money(g['target'])}; needs {_money(g['required_per_month'])}/month",
                            "/finance", 45))
    out.extend(_subscriptions(s, led, today))
    out.extend(_debt_due(s, led, today))
    review = sum(1 for t in led.transactions if t.flag == "!" and (today - t.date).days <= 60)
    if review:
        out.append(Item(WEEK, "Finance", f"{review} transaction{'s' if review != 1 else ''} to categorize",
                        "pick a category once; Lares remembers the merchant", "/finance/transactions", 50))
    nw = A.net_worth(led, 1, today)["series"][-1]
    out.append(Item(GLANCE, "Finance", f"Net worth {_money(nw['net_worth'])}",
                    f"assets {_money(nw['assets'])}, owed {_money(nw['liabilities_owed'])}", "/finance", 10))
    on_track = [g for g in A.goal_progress(led, today)["goals"] if g["status"] in ("on_track", "done")]
    if on_track:
        out.append(Item(GLANCE, "Finance", f"{len(on_track)} savings goal(s) on track",
                        ", ".join(f"{g['name']} {g['pct_complete']}%" for g in on_track), "/finance", 11))
    return out


def _debt_due(s: Settings, led, today: date) -> list[Item]:
    """Card and loan payments due in the next 5 days (due days you set on Finance → Debts)."""
    import calendar

    from .finance import debts as D

    out = []
    for d in D.debts(led, today, s.finance_dir):
        if not d.due_day or d.owed <= 0:
            continue
        last = calendar.monthrange(today.year, today.month)[1]
        due = today.replace(day=min(d.due_day, last))
        if due < today:
            nxt = (today.replace(day=1) + timedelta(days=32)).replace(day=1)
            due = nxt.replace(day=min(d.due_day, calendar.monthrange(nxt.year, nxt.month)[1]))
        days = (due - today).days
        if days <= 5:
            when = "today" if days == 0 else ("tomorrow" if days == 1 else f"{due:%a %d %b}")
            pay = f"${d.payment:,.2f} planned" if d.payment else "set a monthly payment on Finance → Debts"
            out.append(Item(NOW if days <= 1 else WEEK, "Finance", f"{d.name} payment due {when}", pay,
                            "/finance/debts", 18))
    return out


def _subscriptions(s: Settings, led, today: date) -> list[Item]:
    from .finance.subscriptions import subscriptions
    from .mail.store import MailStore

    r = subscriptions(led, today, MailStore(s.data_dir).recent((today - timedelta(days=400)).isoformat(), None, 500))
    out = []
    for x in r["subscriptions"]:
        if x["kind"] != "subscription" or x["status"] != "active":
            continue
        nxt = date.fromisoformat(x["next_expected"])
        if today <= nxt <= today + timedelta(days=7):
            when = "today" if nxt == today else f"{nxt:%a %d %b}"
            price = f"${x['amount']}" if x["amount"] else "price not found"
            out.append(Item(WEEK, "Finance", f"Renews {when}: {x['merchant']}",
                            f"{price} {x['cadence']} · cancel before then if you don't use it", "/finance", 25))
        elif x["price_change"] and x["cadence"] != "monthly" and (today - date.fromisoformat(x["last_charged"])).days <= 35:
            out.append(Item(WEEK, "Finance", f"Price change: {x['merchant']}", x["price_change"], "/finance", 35))
    if r["active_subscriptions"]:
        out.append(Item(GLANCE, "Finance", f"{r['active_subscriptions']} subscription(s)",
                        f"${r['subscriptions_per_year']} a year", "/finance", 12))
    return out


def splits(s: Settings, today: date) -> list[Item]:
    if s.splitwise_mode != "manual" or not s.broker_db_path.exists():
        return []
    from .broker.service import Broker

    out = []
    for r in Broker(s).settle_view():
        due = r["oldest_days"] >= 14 or Decimal(r["total"]) >= 100
        out.append(Item(WEEK if due else GLANCE, "Finance", f"Add to Splitwise: {r['friend']} owes ${r['total']}",
                        f"{r['count']} split{'s' if r['count'] != 1 else ''} since {r['first_date']}", "/finance/splits",
                        30 if due else 40))
    return out


def care(s: Settings, today: date) -> list[Item]:
    from .health import care as C
    from .mail.store import MailStore

    if not s.care_path.exists():
        return []
    mails = MailStore(s.data_dir).recent((today - timedelta(days=120)).isoformat(), "appointment", 100)
    out = []
    for d in C.schedule(s.care_path, s.health_db_path, today, mails)["items"]:
        due = f"{date.fromisoformat(d['due']):%a %d %b}" if d["due"] else ""
        if d["kind"] == "refill" and d["status"] in ("overdue", "due_soon"):
            sec = NOW if (d["days_left"] or 0) <= 3 else WEEK
            out.append(Item(sec, "Health", f"Refill {d['name']}", f"due {due}" if d["days_left"] >= 0
                            else f"was due {due}", None, 18))
        elif d["kind"] == "checkup" and d["status"] in ("overdue", "due_soon"):
            out.append(Item(WEEK, "Health", f"Book: {d['name']}", f"due {due}" if d["days_left"] >= 0
                            else f"was due {due} · last {d['last']}", None, 38))
        elif d["kind"] == "checkup" and d["status"] == "booked":
            out.append(Item(GLANCE, "Health", f"{d['name']} booked", f"{d['booked_for']}", None, 45))
    return out


def skin(s: Settings, today: date) -> list[Item]:
    from .health import skincare as SK

    if not (s.data_dir / "health" / "skincare.db").exists():
        return []
    if SK.due(SK.SkinStore(s), today):
        return [Item(WEEK, "Health", "Skin & hair check-in", "about 2 minutes · photos optional", "/health/skin", 30)]
    return []


def health(s: Settings, today: date) -> list[Item]:
    from .fitness import analysis as F
    from .health import analysis as H
    from .health.store import HealthStore

    out: list[Item] = skin(s, today)
    if not s.health_db_path.exists():
        return out
    hs = HealthStore(s.health_db_path)
    for f in H.lab_flags(hs):
        if f.tier == "critical":
            out.append(Item(NOW, "Health", f"{f.name} {f.value} {f.unit}: outside the critical limit",
                            f"{f.date} · {f.detail}. Contact your clinician.", f"/health?test={f.analyte}#history", 1))
        elif f.tier in ("out_of_range", "notable_change"):
            out.append(Item(WEEK, "Health", f"{f.name} {f.value} {f.unit}", f"{f.date} · {f.detail}",
                            f"/health?test={f.analyte}#history", 25))
        else:
            out.append(Item(GLANCE, "Health", f"{f.name}: {f.tier.replace('_', ' ')}", f.detail, "/health", 40))
    if s.medications_path.exists():
        for m in H.medication_efficacy(hs, H.load_medications(s.medications_path), today):
            p = m["periods"][-1] if m.get("periods") else {}
            st = p.get("status")
            due = p.get("valid_recheck_from")
            if st == "recheck_due" or (st == "waiting" and due and date.fromisoformat(due) <= today + timedelta(days=14)):
                out.append(Item(WEEK, "Health", f"{m['medication']}: recheck test due",
                                f"{m['target_test']} from {due}; ask your clinician", "/health/medicines", 22))
            elif st in ("no_clear_change", "out_of_target_range"):
                out.append(Item(WEEK, "Health", f"{m['medication']}: no clear effect on {m['target_test']} yet",
                                f"{p.get('detail', '')}. Worth discussing with your clinician.", "/health/medicines", 24))
    rec = F.recovery(hs, today)
    if len(rec.get("signals", [])) >= 2:
        out.append(Item(WEEK, "Health", "Recovery looks low this week", "; ".join(rec["signals"]), "/reports/health", 35))
    if s.fitness_goals_path.exists():
        for g in F.goal_progress(hs, F.load_goals(s.fitness_goals_path), today):
            if g.get("status") in ("behind", "not_progressing"):
                label = f"{g['kind'].replace('_', ' ')} goal ({g['target']})"
                out.append(Item(WEEK, "Fitness", f"Behind on {label}",
                                str(g.get("detail", "")), "/reports/health", 50))
    w = F.workout_summary(hs, today, weeks=1)
    n = sum(x.get("workouts", 0) for x in w.get("weeks", [])) if isinstance(w.get("weeks"), list) else None
    if n is not None:
        out.append(Item(GLANCE, "Fitness", f"{n} workout(s) this week", "", "/reports/health", 20))
    return out


def documents(s: Settings, today: date, vault=None) -> list[Item]:
    if vault is None:
        if not (s.data_dir / "documents" / "recipients.txt").exists():
            return []
        from .documents.vault import Vault

        vault = Vault(s)
    out = []
    for r in vault.reminders(today):  # a year, 9 and 6 months out until seen; always from 3 months
        d, left = r["doc"], r["days_left"]
        whose = "" if d.person == "me" else f" ({vault.person_name(d.person)})"
        section, rank = (NOW, 5) if left <= 30 else (WEEK, 28) if left <= 90 else (WEEK, 32)
        if left < 0:
            when = f"expired {-left} day(s) ago"
        elif left <= 90:
            when = f"expires in {left} day(s)"
        else:
            when = f"expires in about {round(left / 30.4)} months"
        detail = f"on {d.expires_on}" + (" · time to start the renewal" if r["dismissable"] else "")
        out.append(Item(section, "Documents", f"{d.title}{whose} {when}", detail, "/vault#expiring", rank))
    return out


def lifestyle(s: Settings, today: date) -> list[Item]:
    from .lifestyle import journal as J
    from .lifestyle import wellbeing as W
    from .lifestyle.store import LifestyleStore

    if not s.lifestyle_db_path.exists():
        return []
    ls = LifestyleStore(s.lifestyle_db_path)
    out: list[Item] = []
    a = W.assess(ls, today)
    if a["status"] == "red":
        out.append(Item(NOW, "Wellbeing", "Wellbeing check-in is red", "; ".join(a["drivers"][:2]), "/reports/lifestyle", 2))
    elif a["status"] == "amber":
        out.append(Item(NOW, "Wellbeing", "Wellbeing check-in is amber", "; ".join(a["drivers"][:2]), "/reports/lifestyle", 8))
    if a.get("checkin_due"):
        out.append(Item(NOW, "Wellbeing", "Weekly check-in is due", "2 minutes", "/checkin", 9))
    if s.people_path.exists():
        rel = W.relationship_overview(ls, W.load_people(s.people_path), today)
        for p in rel["overdue"]:
            since = f"last contact {p['days_since']} days ago" if p["days_since"] is not None else "no contact logged"
            out.append(Item(WEEK, "People", f"Reach out to {p['person']}",
                            f"{since}; you aim for every {p['aim_every_days']} days", None, 55))
        for b in rel["birthdays_next_14_days"]:
            when = "today" if b["in_days"] == 0 else f"in {b['in_days']} day(s)"
            out.append(Item(NOW if b["in_days"] <= 1 else WEEK, "People", f"{b['person']}'s birthday {when}",
                            b["birthday"], None, 26))
    if s.hobby_goals_path.exists():
        for hobby in J.load_hobby_goals(s.hobby_goals_path):
            p = J.practice_summary(ls, hobby, today, goals=J.load_hobby_goals(s.hobby_goals_path))
            if p.get("goal_status") == "behind":
                this_week = p["weeks"][-1]["minutes"] if p.get("weeks") else 0
                out.append(Item(WEEK, "Hobbies", f"{hobby.capitalize()} practice behind",
                                f"{this_week} of {p['goal_minutes_per_week']} min this week", "/reports/lifestyle", 60))
    if s.journal_dir.exists():
        j = J.journal_overview(s.journal_dir, today)
        if j.get("entries"):
            out.append(Item(GLANCE, "Journal", f"{j['entries']} journal entries in 30 days",
                            f"average mood {j['avg_mood']}" if j.get("avg_mood") is not None else "", None, 50))
    out += _mood_items(ls, s, today)
    return out


def _mood_items(ls, s: Settings, today: date) -> list[Item]:
    from .lifestyle import mood as M

    t = M.trend(ls, s.journal_dir, today)
    if t["last_7_days"] is None and t["last_30_days"] is None:
        return []
    out = []
    if t["sustained_low"]:
        out.append(Item(NOW, "Wellbeing", f"Mood has been low on {t['low_days_of_last_14']} of the last "
                        f"{t['days_with_data_14']} days with entries",
                        "From your journal: a pattern, not a diagnosis. Talking to someone you trust, or a clinician, "
                        "can help.", "/reports/lifestyle", 7))
    elif t["shift"]:
        out.append(Item(WEEK, "Wellbeing", f"Mood is {'up' if t['shift'] == 'up' else 'down'} this week",
                        f"{t['last_7_days']} vs {t['previous_7_days']} the week before (1-5, from your journal)",
                        None, 58))
    if t["last_7_days"] is not None:
        feel = f" · mostly {', '.join(t['common_feelings_14_days'][:2])}" if t["common_feelings_14_days"] else ""
        out.append(Item(GLANCE, "Mood", f"Mood this week {t['last_7_days']} of 5",
                        f"30 days {t['last_30_days']}{feel}", None, 49))
    return out

def system(s: Settings, today: date, status=None) -> list[Item]:
    from .ops.status import collect

    st = status or collect(s, today)
    out = []
    for c in st.checks:
        if c.name == "approvals":
            continue  # approvals are shown in full on the page
        if c.level == "alert":
            out.append(Item(NOW, "System", c.detail, "", None, 3))
        elif c.level == "warn":
            out.append(Item(WEEK, "System", c.detail, "", None, 70))
        elif c.level == "ok":
            out.append(Item(GLANCE, "System", c.detail, "", None, 90))
    return out


def setup(s: Settings, today: date) -> list[Item]:
    """Self-check problems, and what's waiting from the drop folders (counts only)."""
    from .ops.selfcheck import last

    out = []
    for f in last(s)[1]:
        if f.level == "alert":
            out.append(Item(NOW, "System", f"{f.name}: {f.detail}", f.fix, "/setup", 4))
        elif f.level == "warn":
            out.append(Item(WEEK, "System", f"{f.name}: {f.detail}", f.fix, "/setup", 72))
    from .finance.statements import pending as statements_pending

    waiting = len(statements_pending(s))
    from .documents.inbox import pending as docs_pending

    waiting += len(docs_pending(s))
    if waiting:
        out.append(Item(WEEK, "System", f"{waiting} file(s) waiting to be filed", "they're filed every 15 minutes",
                        "/setup", 66))
    return out


def inbox(s: Settings, today: date) -> list[Item]:
    d = s.data_dir / "inbox"
    if not d.is_dir():
        return []
    since = (today - timedelta(days=7)).isoformat()
    n = sum(f.read_text(encoding="utf-8").count("(captured note, untrusted)")
            for f in d.glob("*.md") if f.stem >= since)
    return [Item(WEEK, "Inbox", f"{n} captured note(s) to sort", "lares capture inbox", None, 65)] if n else []


def trips(s: Settings, today: date) -> list[Item]:
    from .lifestyle.trips import Trip, prepared, prepared_path

    items = []
    for _key, t in sorted(prepared(s.data_dir).items()):
        start, end = date.fromisoformat(t["start"]), date.fromisoformat(t["end"])
        if end < today:
            continue
        trip = Trip(t["destination"], start, end, "")
        days = (start - today).days
        when = "today" if days == 0 else ("tomorrow" if days == 1 else (f"in {days} days" if days > 0 else "now"))
        link = "/reports/" + prepared_path(s.reports_dir, trip).name
        items.append(Item("week" if days <= 7 else "glance", "Travel", f"Trip to {trip.destination} {when}",
                          f"{start:%a %d %b} to {end:%a %d %b} · packing list ready", link, 30 + max(days, 0)))
    return items


def email(s: Settings, today: date) -> list[Item]:
    """What email sorting found (mail/triage.py): security alerts, bills, invites, to-dos, replies, follow-ups."""
    from .mail import triage as TG
    from .mail.store import MailStore

    out = []
    try:
        items = TG.collect(MailStore(s.data_dir), today, reply_days=s.email.reply_days,
                           followup_days=s.email.followup_days)
    except Exception:  # noqa: BLE001 - Today must render even if the email database can't be read
        return out
    area = {TG.ATTENTION: "Email", TG.INVITE: "Calendar", TG.REPLY: "Email", TG.TODO: "Email", TG.WAITING: "Email"}
    word = {TG.ATTENTION: "", TG.INVITE: "Invite: ", TG.REPLY: "Reply to ", TG.TODO: "To do: ",
            TG.WAITING: "Waiting on a reply: "}
    for i in items[:12]:
        if i.kind == TG.WAITING and not i.urgent:
            section = GLANCE
        else:
            section = NOW if i.urgent else WEEK
        out.append(Item(section, "Bills" if i.key.startswith("bill:") else area[i.kind], f"{word[i.kind]}{i.title}",
                        i.detail + " · from email", "/mail",
                        12 if i.urgent else 34))
    return out


def chat(s: Settings, today: date) -> list[Item]:
    from .chat.store import ChatStore

    store = ChatStore(s.data_dir)
    n = len(store.suggestions("pending")) if store.path.exists() else 0
    link = s.chat.url.rstrip("/") + "/memories"
    return [Item(WEEK, "Memory", f"{n} memory suggestion(s) from chat to review",
                 "Nothing is saved until you say so", link, 70)] if n else []


COLLECTORS: dict[str, Callable] = {"finance": finance, "health": health, "lifestyle": lifestyle, "inbox": inbox,
                                   "trips": trips, "chat": chat, "email": email, "care": care,
              "splits": splits, "setup": setup}


def build(settings: Settings, today: date, *, vault=None, status=None, now_iso: str | None = None) -> Today:
    t = Today(as_of=now_iso or today.isoformat())
    for name, fn in (*COLLECTORS.items(), ("documents", lambda s, d: documents(s, d, vault)),
                     ("system", lambda s, d: system(s, d, status))):
        try:
            t.items.extend(fn(settings, today))
        except Exception as exc:  # noqa: BLE001 - one broken module must not hide the rest
            t.errors.append(f"{name}: couldn't check ({type(exc).__name__})")
    return t


# ------------------------------------------------------------------ momentum (day) and today-in-brief (evening)

@dataclass
class Progress:
    area: str
    label: str
    value: str
    note: str
    pct: int | None = None  # 0-100 for a bar
    dots: tuple[bool, ...] = ()  # last 7 days, oldest first, for a streak


def _pct(cur: float, target: float) -> int:
    return max(0, min(100, round(100 * cur / target))) if target else 0


_SESSIONS = ["", "One", "Two", "Three", "Four", "Five", "Six"]


def momentum(s: Settings, today: date) -> list[Progress]:
    """Progress toward the owner's own goals, for the daytime page. Each source is optional."""
    out: list[Progress] = []
    for fn in (_workout_progress, _practice_progress, _journal_progress, _savings_progress):
        try:
            out.extend(fn(s, today))
        except Exception:  # noqa: BLE001, S112 - a missing or broken source just leaves its row out
            continue
    return out


def _workout_progress(s: Settings, today: date) -> list[Progress]:
    from .fitness import analysis as F
    from .health.store import HealthStore

    if not s.health_db_path.exists():
        return []
    n = F.workout_summary(HealthStore(s.health_db_path), today, weeks=1)["weeks"][-1]["workouts"]
    target = next((g.target for g in F.load_goals(s.fitness_goals_path) if g.kind == "workouts_per_week"), None)
    if not target:
        return [Progress("Fitness", "Workouts", f"{n} this week", "")]
    left = int(target) - n
    note = ("Goal reached this week." if left <= 0 else "One more this week hits your goal." if left == 1
            else f"{left} more this week hit your goal.")
    return [Progress("Fitness", "Workouts", f"{n} of {int(target)}", note, _pct(n, target))]


def _practice_progress(s: Settings, today: date) -> list[Progress]:
    from .lifestyle import journal as J
    from .lifestyle.store import LifestyleStore

    if not (s.hobby_goals_path.exists() and s.lifestyle_db_path.exists()):
        return []
    goals = J.load_hobby_goals(s.hobby_goals_path)
    ls = LifestyleStore(s.lifestyle_db_path)
    out = []
    for hobby, g in goals.items():
        target = g.get("minutes_per_week") if isinstance(g, dict) else None
        if not target:
            continue
        p = J.practice_summary(ls, hobby, today, weeks=1, goals=goals)
        mins = p["weeks"][-1]["minutes"] if p.get("weeks") else 0
        left = int(target) - mins
        sessions = -(-left // 30)
        note = ("Done for the week." if left <= 0 else
                f"{_SESSIONS[sessions] if sessions < len(_SESSIONS) else sessions} 30-minute "
                f"session{'s' if sessions > 1 else ''} gets you there.")
        out.append(Progress("Hobbies", f"{hobby.capitalize()} practice", f"{mins} of {int(target)} min", note,
                            _pct(mins, target)))
    return out


def _journal_progress(s: Settings, today: date) -> list[Progress]:
    from .lifestyle import journal as J

    if not s.journal_dir.exists():
        return []
    days = {e.day for e in J.entries(s.journal_dir, today - timedelta(days=60))}
    d = today if today in days else today - timedelta(days=1)
    streak = 0
    while d in days:
        streak += 1
        d -= timedelta(days=1)
    dots = tuple((today - timedelta(days=i)) in days for i in range(6, -1, -1))
    if today in days:
        note = "Written today."
    else:
        note = f"Write today to make it {streak + 1}." if streak else "A couple of lines today starts a streak."
    return [Progress("Journal", "Journal", f"{streak}-day streak" if streak else "No streak yet", note, None, dots)]


def _savings_progress(s: Settings, today: date) -> list[Progress]:
    from .finance import analytics as A
    from .finance.ledger import Ledger

    if not s.ledger_path.exists():
        return []
    out = []
    for g in A.goal_progress(Ledger.load(s.ledger_path), today)["goals"][:2]:
        pct = round(float(g["pct_complete"]))
        pace = "on pace" if g["status"] in ("on_track", "done") else "behind pace"
        out.append(Progress("Finance", g["name"], f"{pct}%", f"{pct}% of {_money(g['target'])}, {pace}.",
                            max(0, min(100, pct))))
    return out


def done_today(s: Settings, today: date) -> list[tuple[str, str]]:
    """What the owner did today, for the evening page: (headline, detail) pairs. Untrusted text is cleaned."""
    out: list[tuple[str, str]] = []
    iso = today.isoformat()
    try:
        if s.health_db_path.exists():
            from datetime import datetime

            from .health.store import HealthStore

            for w in HealthStore(s.health_db_path).workouts(iso):
                if w["start_time"][:10] != iso:
                    continue
                mins = ""
                if w["end_time"]:
                    secs = (datetime.fromisoformat(w["end_time"]) - datetime.fromisoformat(w["start_time"])).seconds
                    mins = f"{secs // 60} min"
                out.append((f"{clean_untrusted(w['title'] or 'Workout', 40)} logged", mins))
    except Exception:  # noqa: BLE001, S110 - optional source
        pass
    try:
        if s.lifestyle_db_path.exists() and s.hobby_goals_path.exists():
            from .lifestyle import journal as J
            from .lifestyle.store import LifestyleStore

            ls = LifestyleStore(s.lifestyle_db_path)
            for hobby in J.load_hobby_goals(s.hobby_goals_path):
                rows = [r for r in ls.practice(hobby, iso) if r["day"] == iso]
                if rows:
                    focus = clean_untrusted(rows[-1]["focus"] or "", 40)
                    out.append((f"{hobby.capitalize()}, {sum(r['minutes'] for r in rows)} minutes", focus))
    except Exception:  # noqa: BLE001, S110 - optional source
        pass
    try:
        if s.ledger_path.exists():
            from .finance import analytics as A
            from .finance.ledger import Ledger

            spent = A.spending_by_category(Ledger.load(s.ledger_path), today, today + timedelta(days=1))
            if float(spent["total_spent"]):
                out.append((f"Spent {_money(spent['total_spent'])}", "across today's transactions"))
    except Exception:  # noqa: BLE001, S110 - optional source
        pass
    return out
