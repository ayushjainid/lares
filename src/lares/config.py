"""Settings for lares.

Design rule: there is deliberately NO default data directory. Every command must be
told where the data lives via LARES_DATA_DIR (or --data-dir), so that development
and tests always run against the synthetic fixtures and nothing silently touches
your real ~/LifeData.
"""

from __future__ import annotations

import os
import re
import tomllib
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path


class ConfigError(RuntimeError):
    pass


# Splitwise descriptions come from this vocabulary only, never from free text such as
# bank merchant strings. Keys are ledger account prefixes; the longest prefix wins.
DEFAULT_CATEGORY_LABELS: dict[str, str] = {
    "Expenses:Food:Dining": "Dining",
    "Expenses:Food:Groceries": "Groceries",
    "Expenses:Food:Coffee": "Coffee",
    "Expenses:Food": "Food",
    "Expenses:Travel": "Travel",
    "Expenses:Transport": "Transport",
    "Expenses:Entertainment": "Entertainment",
    "Expenses:Shopping": "Shopping",
    "Expenses:Home": "Household",
    "Expenses:Utilities": "Utilities",
}

DEFAULT_EXTRA_DESCRIPTIONS = (
    "Shared expense", "Dinner", "Lunch", "Breakfast", "Drinks", "Gas", "Tickets",
    "Hotel", "Taxi", "Gift", "Rent", "Groceries",
)


@dataclass(frozen=True)
class BrokerPolicy:
    max_cost: Decimal = Decimal("500.00")
    max_pushes_per_day: int = 5
    proposal_ttl_hours: int = 72
    currency: str = "USD"
    category_labels: dict[str, str] = field(default_factory=lambda: dict(DEFAULT_CATEGORY_LABELS))
    extra_descriptions: tuple[str, ...] = DEFAULT_EXTRA_DESCRIPTIONS

    @property
    def allowed_descriptions(self) -> tuple[str, ...]:
        seen: dict[str, None] = {}
        for label in (*self.category_labels.values(), *self.extra_descriptions):
            seen.setdefault(label, None)
        return tuple(seen)


@dataclass(frozen=True)
class ApprovalConfig:
    # Expected value of the Tailscale-User-Login header that `tailscale serve` injects.
    # None means local development mode: no Tailscale header is required.
    owner_login: str | None = None
    host: str = "127.0.0.1"
    port: int = 8710
    # Host headers the approval page answers to (DNS-rebinding protection).
    extra_allowed_hosts: tuple[str, ...] = ()

    @property
    def allowed_hosts(self) -> list[str]:
        return ["127.0.0.1", "localhost", *self.extra_allowed_hosts]


@dataclass(frozen=True)
class AccessConfig:
    """Sign-in for the Lares pages (docs/SETUP.md section 54): Face ID / passkey or the 6-digit code opens a
    session that ends after `idle_minutes` with no activity (changeable on Settings)."""
    signin: bool = True
    idle_minutes: int = 15


IDLE_CHOICES = (5, 10, 15, 30, 60, 120, 240, 480)


@dataclass(frozen=True)
class NotifyConfig:
    # "none", "macos" (banner on this Mac only) or "ntfy" (push to your phone).
    # Notifications only ever carry fixed wording and a count; never amounts, names or merchants.
    backend: str = "none"
    ntfy_url: str | None = None  # e.g. https://ntfy.sh/<long-random-topic> or your self-hosted ntfy
    click_url: str | None = None  # where tapping the notification goes (your tailnet address)
    digest: bool = True  # Sunday: one "your week" notification instead of one per weekly report


@dataclass(frozen=True)
class BackupConfig:
    # restic repositories, e.g. "/Volumes/LifeBackup/lares-restic" and "b2:bucket-name:lares".
    repositories: tuple[str, ...] = ()
    keep_daily: int = 7
    keep_weekly: int = 8
    keep_monthly: int = 24
    # Repositories whose key on this Mac can't delete (e.g. a B2 key without deleteFiles): nightly
    # runs only add snapshots there, and `lares backup prune` asks for a separate admin key.
    append_only: tuple[str, ...] = ()


@dataclass(frozen=True)
class HeartbeatConfig:
    """Pings to Healthchecks (hc-ping.com) so a Mac that went quiet is noticed from outside."""
    enabled: bool = False
    interval_minutes: int = 5


@dataclass(frozen=True)
class FitnessConfig:
    hevy_enabled: bool = False  # hourly read-only sync from the Hevy API (needs Hevy Pro)
    hevy_base_url: str = "https://api.hevyapp.com"


@dataclass(frozen=True)
class FinanceConfig:
    simplefin_sync: str = "off"  # off | balances | transactions: daily read-only SimpleFIN sync
    model: str = ""  # local model that reads statements and guesses categories; "" = [chat] default_model
    auto_categorize: bool = True  # let the local model guess categories for merchants no rule knows
    accept_confidence: float = 0.8  # guesses at least this sure are booked; the rest wait for review
    cash_account: str = "Assets:Cash"  # where "Say it, it's logged" books spending unless you pick another


@dataclass(frozen=True)
class HealthConfig:
    receiver_enabled: bool = False  # run the Health Auto Export receiver as a service
    receiver_port: int = 8720  # Health Auto Export posts here (via tailscale serve)
    max_payload_mb: int = 25
    lab_pdf_model: str = ""  # local Ollama model used only when a lab PDF has no readable table; "" = off
    skin_vision_model: str = ""  # local Ollama vision model that reads skin and hair photos; "" = off
    ollama_url: str = "http://127.0.0.1:11434"


@dataclass(frozen=True)
class WeatherConfig:
    enabled: bool = True  # packing lists fetch weather from Open-Meteo (place name + rounded coordinates only)
    fake: bool = False  # dev fixtures only: deterministic offline weather, no network


@dataclass(frozen=True)
class WardrobeConfig:
    vision_model: str = ""  # a local Ollama vision model, e.g. "qwen2.5vl:7b" (you download it)
    ollama_url: str = "http://127.0.0.1:11434"


@dataclass(frozen=True)
class StandardNotesConfig:
    """Journal sync with a separate, journal-only Standard Notes account (docs/SETUP.md section 26)."""
    enabled: bool = False
    host: str = "https://api.standardnotes.com"
    tag: str = "journal"  # only notes in this tag are ever decrypted
    pull: bool = True  # bring notes you write in Standard Notes into Lares
    push: bool = True  # copy Lares journal days to Standard Notes


@dataclass(frozen=True)
class MoodConfig:
    """Mood read from journal text by the local model (nothing leaves the Mac)."""
    model: str = ""  # an Ollama chat model, e.g. "lares-qwen"; empty = off
    ollama_url: str = "http://127.0.0.1:11434"


@dataclass(frozen=True)
class TripsConfig:
    enabled: bool = False  # daily: look for trips in your calendar and prepare packing lists
    use_macos_calendar: bool = False  # read macOS Calendar via EventKit (asks for access once)
    calendars: tuple[str, ...] = ()  # limit to these calendar names; empty = all
    ics_paths: tuple[str, ...] = ()  # .ics files on disk to read as well
    home: str = ""  # your home city, so trips home aren't treated as trips away
    lead_days: int = 5
    level: str = "normal"
    bag: str | None = None


@dataclass(frozen=True)
class TodayConfig:
    # The Today page is bright and motivating by day and calm in the evening.
    theme: str = "auto"  # auto (by the clock) | day | evening
    morning_starts: str = "06:00"
    evening_starts: str = "18:30"
    lights_out: str = "23:00"  # shown in the evening's wind-down card
    wake_up: str = "06:30"
    personality: bool = True  # light, playful wording in low-stakes copy; false = plain copy


@dataclass(frozen=True)
class GatewayConfig:
    # Cloud escalation: the local model proposes, code redacts, the owner approves each request.
    enabled: bool = False
    base_url: str = "https://api.anthropic.com"  # loopback allowed for the fake in development
    model: str = "claude-opus-5-5"
    effort: str = "high"
    max_requests_per_day: int = 10
    max_chars: int = 6000
    hide_terms: tuple[str, ...] = ()  # extra words always replaced with [TERM_n] (your name, employer, street...)
    journal_lockout_hours: int = 6  # no cloud requests for this long after a model saw journal-derived data


@dataclass(frozen=True)
class PaperlessConfig:
    """Paperless-ngx for everyday documents, read-only, on this Mac (docs/SETUP.md section 28)."""
    enabled: bool = False
    base_url: str = "http://127.0.0.1:8000"  # loopback only: Paperless runs in OrbStack on this Mac
    hide_tags: tuple[str, ...] = ("private", "identity")  # documents with these tags are never shown to the model


@dataclass(frozen=True)
class ObsidianConfig:
    """The owner's Obsidian vault, read-only (docs/SETUP.md section 32). No vault path = off."""
    vault: str = ""  # path to the vault folder; relative paths are inside the data folder
    private_folders: tuple[str, ...] = ("Journal", "Daily", "Daily Notes")  # treated like the journal
    private_tags: tuple[str, ...] = ("journal", "diary")  # notes with these tags are treated like the journal
    hide_tags: tuple[str, ...] = ("private", "secret")  # notes with these tags are never read at all
    exclude_folders: tuple[str, ...] = ()  # folders never read (plus .obsidian, .trash; Readwise when synced)
    wiki_folder: str = "Wiki"  # the only folder Lares writes to (its compiled wiki); "" = never write
    raw_folders: tuple[str, ...] = ("Raw",)  # sources the wiki is compiled from (clippings, Readwise export, papers)
    wiki_model: str = ""  # local Ollama model that compiles the wiki ("" = the chat default)

    @property
    def enabled(self) -> bool:
        return bool(self.vault)


@dataclass(frozen=True)
class ReadwiseConfig:
    """Readwise highlights copied to this Mac, GET-only (docs/SETUP.md section 33)."""
    enabled: bool = False
    base_url: str = "https://readwise.io"  # loopback allowed for the fake


@dataclass(frozen=True)
class SpotifyConfig:
    """What's playing on Spotify, on Today; play, pause and skip (docs/SETUP.md section 43)."""
    enabled: bool = False
    client_id: str = ""  # from your own app in the Spotify developer dashboard (not a secret)
    accounts_url: str = "https://accounts.spotify.com"  # loopback allowed for the fake
    api_url: str = "https://api.spotify.com"  # loopback allowed for the fake
    redirect_port: int = 8899  # http://127.0.0.1:<port>/callback, registered in that app


@dataclass(frozen=True)
class EmailConfig:
    """One mail folder or label read over IMAP, read-only (docs/SETUP.md section 36)."""
    enabled: bool = False
    host: str = ""  # imap.gmail.com, imap.mail.me.com, imap.fastmail.com or outlook.office365.com
    port: int = 993
    user: str = ""  # the login for that account; the app password goes in the Keychain
    folder: str = "Lares"  # only this folder/label is read: file receipts, bills and appointments into it
    days: int = 90  # how far back to read
    max_messages: int = 300
    folders: tuple[str, ...] = ()  # read these instead of `folder`, e.g. ["INBOX", "[Gmail]/Sent Mail"]
    sent_folder: str = ""  # which of them holds what you sent (for "waiting on a reply")
    reply_days: int = 2  # a question to you unanswered this long becomes "Reply to"
    followup_days: int = 4  # your question unanswered this long becomes "Waiting on"
    sort_model: str = ""  # optional local model that sorts what the rules can't (fixed choices, checked)

    def all_folders(self) -> tuple[str, ...]:
        names = self.folders or (self.folder,)
        return names + ((self.sent_folder,) if self.sent_folder and self.sent_folder not in names else ())


@dataclass(frozen=True)
class CalendarConfig:
    """Google Calendar read through its private .ics address (docs/SETUP.md section 52)."""
    google: bool = False  # the addresses themselves live in the Keychain (`lares calendar add`)
    days_ahead: int = 60  # how far ahead Coming up and chat look


DEFAULT_TOOL_SERVERS = tuple(f"http://127.0.0.1:{p}/mcp" for p in (8701, 8702, 8703, 8704, 8705, 8707))


@dataclass(frozen=True)
class ChatConfig:
    """Lares chat at /chat (docs/SETUP.md section 34): local models only, on this Mac."""
    port: int = 8711
    default_model: str = "lares-qwen"
    fast_model: str = ""  # a smaller local model; with it set, "auto" sends short simple questions there
    ollama_url: str = "http://127.0.0.1:11434"
    tool_servers: tuple[str, ...] = DEFAULT_TOOL_SERVERS  # + the gateway (8706) when it's enabled
    url: str = "/chat/"  # where Today links to; dev uses the chat port directly
    today_url: str = ""  # where chat links back to Today; "" = same address
    whisper_url: str = ""  # local whisper.cpp server for voice input, e.g. http://127.0.0.1:8178; "" = off
    speak: bool = True  # read replies aloud with macOS's own voices (the `say` command) in voice mode
    voice: str = ""  # a macOS voice name for `say -v`; "" = system default
    max_upload_mb: int = 20
    learn: bool = True  # suggest memories from your own messages (you approve each on the Memories page)
    learn_model: str = ""  # "" = default_model
    learn_after_minutes: int = 20  # a chat must be quiet this long before it's read
    memories: bool = True  # start each turn with a short set of your saved memories
    memory_chars: int = 1200  # how much memory text each turn may carry
    num_ctx: int = 16384  # context window sent with every request; Ollama's own default can be far larger
    keep_alive: str = "30m"  # how long Ollama keeps the model loaded between turns
    think: str = "auto"  # auto: think only for analysis questions; on; off


def _think_mode(v) -> str:
    v = {True: "on", False: "off"}.get(v, str(v).strip().lower()) if isinstance(v, bool) else str(v).strip().lower()
    if v not in ("auto", "on", "off"):
        raise ConfigError("[chat] think must be auto, on or off")
    return v


SEMANTIC_SOURCES = ("memory", "documents", "paperless", "journal", "obsidian", "readwise", "chat")


@dataclass(frozen=True)
class SemanticConfig:
    """Meaning-based search: a local embedding model turns text into vectors kept on this Mac."""
    model: str = ""  # a local Ollama embedding model, e.g. "embeddinggemma"; "" = keyword search only
    ollama_url: str = "http://127.0.0.1:11434"
    sources: tuple[str, ...] = SEMANTIC_SOURCES


@dataclass(frozen=True)
class PrivacyConfig:
    """Where `lares status` looks to confirm nothing routes journal text to a cloud model."""
    ollama_config: str = "~/.ollama/server.json"  # Ollama's settings file (local-only switch)
    openwebui_db: str = ""  # Open WebUI's webui.db, to check it has no cloud model connections


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    splitwise_base_url: str
    policy: BrokerPolicy
    approval: ApprovalConfig
    secret_backend: str  # "keychain" (macOS Keychain via keyring) or "env" (dev/tests only)
    receivable_account: str = "Assets:Receivables:Splitwise"
    splitwise_mode: str = "manual"  # manual: splits stay on this Mac, you add lumps to Splitwise; api: Pro API
    splitwise_name: str = ""  # your name as it appears in Splitwise CSV exports
    notify: NotifyConfig = field(default_factory=NotifyConfig)
    backup: BackupConfig = field(default_factory=BackupConfig)
    heartbeat: HeartbeatConfig = field(default_factory=HeartbeatConfig)
    fitness: FitnessConfig = field(default_factory=FitnessConfig)
    finance: FinanceConfig = field(default_factory=FinanceConfig)
    trips: TripsConfig = field(default_factory=TripsConfig)
    wardrobe: WardrobeConfig = field(default_factory=WardrobeConfig)
    standardnotes: StandardNotesConfig = field(default_factory=StandardNotesConfig)
    mood: MoodConfig = field(default_factory=MoodConfig)
    privacy: PrivacyConfig = field(default_factory=PrivacyConfig)
    paperless: PaperlessConfig = field(default_factory=PaperlessConfig)
    semantic: SemanticConfig = field(default_factory=SemanticConfig)
    obsidian: ObsidianConfig = field(default_factory=ObsidianConfig)
    readwise: ReadwiseConfig = field(default_factory=ReadwiseConfig)
    spotify: SpotifyConfig = field(default_factory=SpotifyConfig)
    email: EmailConfig = field(default_factory=EmailConfig)
    calendar: CalendarConfig = field(default_factory=CalendarConfig)
    chat: ChatConfig = field(default_factory=ChatConfig)
    access: AccessConfig = field(default_factory=AccessConfig)
    health: HealthConfig = field(default_factory=HealthConfig)
    weather: WeatherConfig = field(default_factory=WeatherConfig)
    gateway: GatewayConfig = field(default_factory=GatewayConfig)
    today: TodayConfig = field(default_factory=TodayConfig)

    @property
    def finance_dir(self) -> Path:
        return self.data_dir / "finance"

    @property
    def ledger_path(self) -> Path:
        return self.finance_dir / "main.beancount"

    @property
    def splitwise_ledger_path(self) -> Path:
        return self.finance_dir / "splitwise.beancount"

    @property
    def imports_dir(self) -> Path:
        return self.finance_dir / "imports"

    @property
    def import_rules_path(self) -> Path:
        return self.finance_dir / "import_rules.toml"

    @property
    def broker_db_path(self) -> Path:
        return self.data_dir / "broker" / "broker.db"

    @property
    def audit_log_path(self) -> Path:
        return self.data_dir / "audit" / "audit.jsonl"

    @property
    def health_db_path(self) -> Path:
        return self.data_dir / "health" / "health.db"

    @property
    def medications_path(self) -> Path:
        return self.data_dir / "health" / "medications.toml"

    @property
    def care_path(self) -> Path:
        return self.data_dir / "health" / "care.toml"

    @property
    def fitness_goals_path(self) -> Path:
        return self.data_dir / "fitness" / "goals.toml"

    @property
    def lifestyle_db_path(self) -> Path:
        return self.data_dir / "lifestyle" / "lifestyle.db"

    @property
    def wardrobe_path(self) -> Path:
        return self.data_dir / "wardrobe" / "items.toml"

    @property
    def preferences_path(self) -> Path:
        return self.data_dir / "notes" / "preferences.toml"

    @property
    def people_path(self) -> Path:
        return self.data_dir / "relationships" / "people.toml"

    @property
    def journal_dir(self) -> Path:
        return self.data_dir / "journal"

    @property
    def hobby_goals_path(self) -> Path:
        return self.data_dir / "hobbies" / "goals.toml"

    @property
    def reports_dir(self) -> Path:
        return self.data_dir / "reports"

    @property
    def logs_dir(self) -> Path:
        return self.data_dir / "logs"

    @property
    def approval_url(self) -> str:
        return f"http://{self.approval.host}:{self.approval.port}/"


def resolve_data_dir(data_dir: str | os.PathLike[str] | None = None) -> Path:
    raw = data_dir or os.environ.get("LARES_DATA_DIR")
    if not raw:
        raise ConfigError(
            "LARES_DATA_DIR is not set. There is intentionally no default: point it at "
            "fixtures/data for development, or at your real data folder (e.g. ~/LifeData) "
            "only from the runtime user."
        )
    path = Path(raw).expanduser().resolve()
    if not path.is_dir():
        raise ConfigError(f"Data directory does not exist: {path}")
    return path


def _splitwise_mode(sw: dict) -> str:
    mode = str(sw.get("mode", "manual")).strip().lower()
    if mode not in ("manual", "api"):
        raise ConfigError('[splitwise] mode must be "manual" or "api"')
    return mode


def _access(a: dict) -> AccessConfig:
    idle = int(a.get("idle_minutes", 15))
    if not 1 <= idle <= 720:
        raise ConfigError("[access] idle_minutes must be between 1 and 720")
    return AccessConfig(signin=bool(a.get("signin", True)), idle_minutes=idle)


def load_settings(data_dir: str | os.PathLike[str] | None = None) -> Settings:
    root = resolve_data_dir(data_dir)
    cfg: dict = {}
    cfg_file = root / "config.toml"
    if cfg_file.exists():
        with cfg_file.open("rb") as fh:
            cfg = tomllib.load(fh)

    sw = cfg.get("splitwise", {})
    pol = cfg.get("policy", {})
    appr = cfg.get("approval", {})

    labels = dict(DEFAULT_CATEGORY_LABELS)
    labels.update(pol.get("category_labels", {}))
    policy = BrokerPolicy(
        max_cost=Decimal(str(pol.get("max_cost", "500.00"))),
        max_pushes_per_day=int(pol.get("max_pushes_per_day", 5)),
        proposal_ttl_hours=int(pol.get("proposal_ttl_hours", 72)),
        currency=str(pol.get("currency", "USD")),
        category_labels=labels,
        extra_descriptions=tuple(pol.get("extra_descriptions", DEFAULT_EXTRA_DESCRIPTIONS)),
    )
    approval = ApprovalConfig(
        owner_login=appr.get("owner_login") or None,
        host=str(appr.get("host", "127.0.0.1")),
        port=int(appr.get("port", 8710)),
        extra_allowed_hosts=tuple(appr.get("extra_allowed_hosts", ())),
    )
    if approval.host not in ("127.0.0.1", "localhost", "::1"):
        raise ConfigError("The approval page must bind to localhost; expose it with `tailscale serve`.")

    nt = cfg.get("notify", {})
    notify = NotifyConfig(
        backend=str(nt.get("backend", "none")),
        ntfy_url=nt.get("ntfy_url") or None,
        click_url=nt.get("click_url") or None,
        digest=bool(nt.get("digest", True)),
    )
    if notify.backend not in ("none", "macos", "ntfy"):
        raise ConfigError(f"notify.backend must be none, macos or ntfy, not {notify.backend!r}")
    if notify.backend == "ntfy" and not notify.ntfy_url:
        raise ConfigError("notify.backend = 'ntfy' needs notify.ntfy_url")
    bk = cfg.get("backup", {})
    backup = BackupConfig(
        repositories=tuple(str(r) for r in bk.get("repositories", ())),
        keep_daily=int(bk.get("keep_daily", 7)),
        keep_weekly=int(bk.get("keep_weekly", 8)),
        keep_monthly=int(bk.get("keep_monthly", 24)),
        append_only=tuple(str(r) for r in bk.get("append_only", ())),
    )
    unknown = [r for r in backup.append_only if r not in backup.repositories]
    if unknown:
        raise ConfigError("backup.append_only lists repositories that aren't in backup.repositories")

    hb = cfg.get("heartbeat", {})
    heartbeat = HeartbeatConfig(enabled=bool(hb.get("enabled", False)),
                                interval_minutes=int(hb.get("interval_minutes", 5)))
    if not 1 <= heartbeat.interval_minutes <= 60:
        raise ConfigError("heartbeat.interval_minutes must be 1-60")
    fit = cfg.get("fitness", {})
    fitness = FitnessConfig(hevy_enabled=bool(fit.get("hevy_enabled", False)),
                            hevy_base_url=str(fit.get("hevy_base_url", "https://api.hevyapp.com")))
    fin = cfg.get("finance", {})
    mode = str(fin.get("simplefin_sync", "off"))
    if mode not in ("off", "balances", "transactions"):
        raise ConfigError("[finance] simplefin_sync must be off, balances or transactions")
    try:
        accept = float(fin.get("accept_confidence", 0.8))
    except (TypeError, ValueError):
        accept = -1.0
    if not 0.5 <= accept <= 1.0:
        raise ConfigError("[finance] accept_confidence must be between 0.5 and 1.0")
    finance = FinanceConfig(simplefin_sync=mode, model=str(fin.get("model", "")),
                            auto_categorize=bool(fin.get("auto_categorize", True)), accept_confidence=accept,
                            cash_account=str(fin.get("cash_account", "Assets:Cash")))
    wr = cfg.get("wardrobe", {})
    wardrobe = WardrobeConfig(vision_model=str(wr.get("vision_model", "")),
                              ollama_url=str(wr.get("ollama_url", "http://127.0.0.1:11434")))
    sn = cfg.get("standardnotes", {})
    standardnotes = StandardNotesConfig(enabled=bool(sn.get("enabled", False)),
                                        host=str(sn.get("host", "https://api.standardnotes.com")),
                                        tag=str(sn.get("tag", "journal")).strip(), pull=bool(sn.get("pull", True)),
                                        push=bool(sn.get("push", True)))
    if not re.fullmatch(r"[\w .-]{1,40}", standardnotes.tag):
        raise ConfigError("[standardnotes] tag must be 1-40 letters, digits, spaces, dots or dashes")
    md = cfg.get("mood", {})
    mood = MoodConfig(model=str(md.get("model", "")), ollama_url=str(md.get("ollama_url", "http://127.0.0.1:11434")))
    tr = cfg.get("trips", {})
    trips = TripsConfig(enabled=bool(tr.get("enabled", False)), use_macos_calendar=bool(tr.get("use_macos_calendar", False)),
                        calendars=tuple(str(c) for c in tr.get("calendars", ())),
                        ics_paths=tuple(str(c) for c in tr.get("ics_paths", ())), home=str(tr.get("home", "")),
                        lead_days=max(1, min(int(tr.get("lead_days", 5)), 21)),
                        level=str(tr.get("level", "normal")), bag=tr.get("bag"))
    if trips.level not in ("normal", "lean", "ultralight") or trips.bag not in (None, "checked", "carry_on", "personal_item"):
        raise ConfigError("[trips] level must be normal/lean/ultralight; bag checked/carry_on/personal_item")
    hl = cfg.get("health", {})
    health = HealthConfig(receiver_enabled=bool(hl.get("receiver_enabled", False)),
                          receiver_port=int(hl.get("receiver_port", 8720)),
                          max_payload_mb=int(hl.get("max_payload_mb", 25)),
                          lab_pdf_model=str(hl.get("lab_pdf_model", "")),
                          skin_vision_model=str(hl.get("skin_vision_model", "")),
                          ollama_url=str(hl.get("ollama_url", "http://127.0.0.1:11434")))
    pl = cfg.get("paperless", {})
    paperless = PaperlessConfig(enabled=bool(pl.get("enabled", False)),
                                base_url=str(pl.get("base_url", "http://127.0.0.1:8000")),
                                hide_tags=tuple(str(t) for t in pl.get("hide_tags", ("private", "identity"))))
    ob = cfg.get("obsidian", {})

    def strs(key: str, default: tuple[str, ...]) -> tuple[str, ...]:
        v = ob.get(key, default)
        if not isinstance(v, (list, tuple)) or not all(isinstance(x, str) for x in v):
            raise ConfigError(f"[obsidian] {key} must be a list of names")
        return tuple(x.strip().strip("/") for x in v if x.strip())

    obsidian = ObsidianConfig(vault=str(ob.get("vault", "")).strip(),
                              private_folders=strs("private_folders", ObsidianConfig.private_folders),
                              private_tags=strs("private_tags", ObsidianConfig.private_tags),
                              hide_tags=strs("hide_tags", ObsidianConfig.hide_tags),
                              exclude_folders=strs("exclude_folders", ()),
                              wiki_folder=str(ob.get("wiki_folder", "Wiki")).strip().strip("/"),
                              raw_folders=strs("raw_folders", ObsidianConfig.raw_folders),
                              wiki_model=str(ob.get("wiki_model", "")).strip())
    sp = cfg.get("spotify", {})
    spotify = SpotifyConfig(enabled=bool(sp.get("enabled", False)), client_id=str(sp.get("client_id", "")).strip(),
                            accounts_url=str(sp.get("accounts_url", "https://accounts.spotify.com")),
                            api_url=str(sp.get("api_url", "https://api.spotify.com")),
                            redirect_port=int(sp.get("redirect_port", 8899)))
    if spotify.client_id and not re.fullmatch(r"[0-9a-f]{32}", spotify.client_id):
        raise ConfigError("[spotify] client_id must be the 32-character Client ID from your Spotify app")
    if not 1024 <= spotify.redirect_port <= 65535:
        raise ConfigError("[spotify] redirect_port must be between 1024 and 65535")
    rw = cfg.get("readwise", {})
    readwise = ReadwiseConfig(enabled=bool(rw.get("enabled", False)),
                              base_url=str(rw.get("base_url", "https://readwise.io")))
    em = cfg.get("email", {})
    email = EmailConfig(enabled=bool(em.get("enabled", False)), host=str(em.get("host", "")).strip().lower(),
                        port=int(em.get("port", 993)), user=str(em.get("user", "")).strip(),
                        folder=str(em.get("folder", "Lares")).strip() or "Lares",
                        days=max(1, min(int(em.get("days", 90)), 400)),
                        max_messages=max(1, min(int(em.get("max_messages", 300)), 2000)),
                        folders=tuple(str(x).strip() for x in em.get("folders", ()) if str(x).strip())[:6],
                        sent_folder=str(em.get("sent_folder", "")).strip(),
                        reply_days=max(1, min(int(em.get("reply_days", 2)), 30)),
                        followup_days=max(1, min(int(em.get("followup_days", 4)), 60)),
                        sort_model=str(em.get("sort_model", "")).strip())
    ch = cfg.get("chat", {})
    servers = ch.get("tool_servers", DEFAULT_TOOL_SERVERS)
    if not isinstance(servers, (list, tuple)) or not all(isinstance(x, str) for x in servers):
        raise ConfigError("[chat] tool_servers must be a list of URLs")
    chat = ChatConfig(port=int(ch.get("port", 8711)), default_model=str(ch.get("default_model", "lares-qwen")),
                      ollama_url=str(ch.get("ollama_url", "http://127.0.0.1:11434")), tool_servers=tuple(servers),
                      url=str(ch.get("url", "/chat/")), today_url=str(ch.get("today_url", "")).rstrip("/"),
                      whisper_url=str(ch.get("whisper_url", "")),
                      speak=bool(ch.get("speak", True)), voice=str(ch.get("voice", "")),
                      max_upload_mb=max(1, min(int(ch.get("max_upload_mb", 20)), 50)),
                      learn=bool(ch.get("learn", True)), learn_model=str(ch.get("learn_model", "")),
                      learn_after_minutes=max(1, int(ch.get("learn_after_minutes", 20))),
                      memories=bool(ch.get("memories", True)),
                      memory_chars=max(200, min(int(ch.get("memory_chars", 1200)), 4000)),
                      fast_model=str(ch.get("fast_model", "")).strip(),
                      num_ctx=max(2048, min(int(ch.get("num_ctx", 16384)), 131072)),
                      keep_alive=str(ch.get("keep_alive", "30m")).strip() or "30m",
                      think=_think_mode(ch.get("think", "auto")))
    se = cfg.get("semantic", {})
    semantic = SemanticConfig(model=str(se.get("model", "")), ollama_url=str(se.get("ollama_url", "http://127.0.0.1:11434")),
                              sources=tuple(str(x) for x in se.get("sources", SEMANTIC_SOURCES)))
    if set(semantic.sources) - set(SEMANTIC_SOURCES):
        raise ConfigError(f"[semantic] sources must be among {', '.join(SEMANTIC_SOURCES)}")
    gw = cfg.get("gateway", {})
    gateway = GatewayConfig(enabled=bool(gw.get("enabled", False)),
                            base_url=str(gw.get("base_url", "https://api.anthropic.com")),
                            model=str(gw.get("model", "claude-opus-5-5")),
                            effort=str(gw.get("effort", "high")),
                            max_requests_per_day=int(gw.get("max_requests_per_day", 10)),
                            max_chars=int(gw.get("max_chars", 6000)),
                            hide_terms=tuple(str(t) for t in gw.get("hide_terms", ())),
                            journal_lockout_hours=int(gw.get("journal_lockout_hours", 6)))
    if not 1 <= gateway.journal_lockout_hours <= 168:
        raise ConfigError("gateway.journal_lockout_hours must be 1-168")
    pv = cfg.get("privacy", {})
    privacy = PrivacyConfig(ollama_config=str(pv.get("ollama_config", "~/.ollama/server.json")),
                            openwebui_db=str(pv.get("openwebui_db", "")))
    if gateway.effort not in ("low", "medium", "high", "xhigh", "max"):
        raise ConfigError("gateway.effort must be low, medium, high, xhigh or max")
    td = cfg.get("today", {})
    today = TodayConfig(theme=str(td.get("theme", "auto")),
                        **{k: str(td.get(k, getattr(TodayConfig, k)))
                           for k in ("morning_starts", "evening_starts", "lights_out", "wake_up")},
                        personality=bool(td.get("personality", True)))
    if today.theme not in ("auto", "day", "evening"):
        raise ConfigError("[today] theme must be auto, day or evening")
    for k in ("morning_starts", "evening_starts", "lights_out", "wake_up"):
        if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", getattr(today, k)):
            raise ConfigError(f"[today] {k} must look like 18:30")
    if today.morning_starts >= today.evening_starts:
        raise ConfigError("[today] morning_starts must be before evening_starts")
    wx = cfg.get("weather", {})
    weather = WeatherConfig(enabled=bool(wx.get("enabled", True)), fake=bool(wx.get("fake", False)))

    settings = Settings(
        data_dir=root,
        splitwise_base_url=str(sw.get("base_url", "https://secure.splitwise.com/api/v3.0")),
        policy=policy,
        approval=approval,
        secret_backend=os.environ.get("LARES_SECRET_BACKEND", str(cfg.get("secret_backend", "keychain"))),
        receivable_account=str(cfg.get("finance", {}).get("receivable_account", "Assets:Receivables:Splitwise")),
        splitwise_mode=_splitwise_mode(sw),
        splitwise_name=str(sw.get("my_name", "")).strip()[:60],
        notify=notify,
        backup=backup,
        heartbeat=heartbeat,
        fitness=fitness,
        finance=finance,
        trips=trips,
        wardrobe=wardrobe,
        standardnotes=standardnotes,
        mood=mood,
        privacy=privacy,
        paperless=paperless,
        semantic=semantic,
        obsidian=obsidian,
        readwise=readwise,
        spotify=spotify,
        email=email,
        calendar=CalendarConfig(google=bool(cfg.get("calendar", {}).get("google", False)),
                                days_ahead=max(1, min(int(cfg.get("calendar", {}).get("days_ahead", 60)), 365))),
        chat=chat,
        access=_access(cfg.get("access", {})),
        health=health,
        weather=weather,
        gateway=gateway,
        today=today,
    )
    from . import db

    db.configure(settings)
    return settings
