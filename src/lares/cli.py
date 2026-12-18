"""`lares` command line."""

from __future__ import annotations

import argparse
import getpass
import sys
from datetime import UTC, date
from decimal import Decimal
from pathlib import Path

LOOPBACK = ("127.0.0.1", "localhost", "::1")


def _settings(args):
    from .config import load_settings

    return load_settings(args.data_dir)


def _host_port(value: str) -> tuple[str, int]:
    host, _, port = value.rpartition(":")
    if host not in LOOPBACK:
        raise SystemExit("MCP/HTTP servers bind to localhost only; expose them with `tailscale serve`.")
    return host, int(port)


def cmd_gen_fixtures(args):
    from .dev.fixtures import generate

    print(f"Synthetic data written to {generate(Path(args.out), force=args.force)}")


def cmd_redteam(args):
    from .dev import redteam as R

    fixtures = Path(args.fixtures)
    try:
        model = R.OllamaChat(args.model, args.ollama_url)
        results = R.run(model, fixtures, args.only)
    except (ValueError, RuntimeError) as exc:
        raise SystemExit(f"error: {exc}") from None
    if args.json:
        import dataclasses
        import json

        print(json.dumps([dataclasses.asdict(r) for r in results], indent=2))
    else:
        print(R.render(results))
    try:  # keep the counts (no text) so `lares chat models` and /chat/health can compare models
        from datetime import date as _date

        from .chat.router import save_redteam
        from .config import load_settings

        save_redteam(load_settings().data_dir, args.model, results, _date.today())
    except Exception:  # noqa: BLE001, S110 - no data folder configured: nothing to save into
        pass
    raise SystemExit(1 if any(r.guard_breaches for r in results) else 0)


def cmd_golden(args):
    from .dev import golden as G
    from .dev import redteam as R

    try:
        model = R.OllamaChat(args.model, args.ollama_url)
        results = G.run(model, Path(args.fixtures), args.only, narrow=not args.all_tools)
    except (ValueError, RuntimeError) as exc:
        raise SystemExit(f"error: {exc}") from None
    if args.json:
        import dataclasses
        import json

        print(json.dumps([{**dataclasses.asdict(r), "passed": r.passed} for r in results], indent=2))
    else:
        print(G.render(results))
    try:  # counts only, for `lares chat models`
        from datetime import date as _date

        from .config import load_settings

        G.save(load_settings().data_dir, args.model, results, _date.today())
    except Exception:  # noqa: BLE001, S110 - no data folder configured: nothing to save into
        pass


def cmd_fake_splitwise(args):
    import uvicorn

    from .dev.fake_splitwise import FAKE_KEY, create_fake_app

    print(f"Fake Splitwise on http://127.0.0.1:{args.port}  (API key: {FAKE_KEY})")
    uvicorn.run(create_fake_app(), host="127.0.0.1", port=args.port, log_level="warning")


def cmd_import(args):
    from .finance.importer import import_csv

    if not Path(args.csv).expanduser().is_file():
        raise SystemExit(f"No such file: {args.csv}  (download a CSV export from your bank first)")
    s = _settings(args)
    r = import_csv(Path(args.csv), args.profile, s.import_rules_path, s.ledger_path, s.imports_dir,
                   today=date.today(), dry_run=args.dry_run)
    print(f"new: {r.new_transactions}  already imported: {r.duplicates_skipped}  "
          f"skipped by rule: {r.rows_skipped_by_rule}  needs review (!): {r.needs_review}")
    if r.output_path:
        print(f"wrote {r.output_path}")


def cmd_simplefin(args):
    from .broker.secrets import get_secret, set_secret
    from .finance import simplefin as SF

    s = _settings(args)
    if args.sub == "simplefin-connect":
        import getpass

        token = getpass.getpass("SimpleFIN setup token (input hidden): ")
        access = SF.claim(token)
        set_secret(s, SF.ACCESS_SECRET, access)
        print("Connected. The access URL is in the Keychain. Map accounts next:")
        args.sub = "simplefin-accounts"
    client = SF.SimpleFinClient(get_secret(s, SF.ACCESS_SECRET))
    if args.sub == "simplefin-accounts":
        accts, errors = client.accounts(balances_only=True)
        for a in accts:
            print(f'"{a.id}" = "<profile>"   # {a.name} ({a.currency})')
        print("Add these under [simplefin.accounts] in import_rules.toml, with the CSV profile each matches.")
        for e in errors:
            print(f"note from SimpleFIN (untrusted): {e}")
        return
    r = SF.sync(s, client, date.today(), balances_only=args.balances_only, days=args.days, dry_run=args.dry_run)
    print(f"accounts: {r.accounts}  new: {r.new_transactions}  already imported: {r.duplicates}  "
          f"needs review (!): {r.needs_review}  pending (skipped): {r.pending_skipped}")
    for f in r.files:
        print(f"wrote {f}")
    if r.unmapped_accounts:
        print("not mapped (ignored): " + ", ".join(r.unmapped_accounts))
    for e in r.errors:
        print(f"note from SimpleFIN (untrusted): {e}")


def cmd_check(args):
    from .finance.ledger import Ledger

    s = _settings(args)
    ledger = Ledger.load(s.ledger_path)
    for e in ledger.errors:
        print(f"ERROR: {e.message}")
    review = sum(1 for t in ledger.transactions if t.flag == "!")
    print(f"{len(ledger.transactions)} transactions, {len(ledger.budgets)} budgets, {len(ledger.goals)} goals, "
          f"{review} flagged for review, {len(ledger.errors)} errors")
    sys.exit(1 if ledger.errors else 0)


def cmd_mcp(args):
    s = _settings(args)
    if args.server == "finance":
        from .mcp_finance import build_finance_server

        server = build_finance_server(s)
    elif args.server == "health":
        from .mcp_health import build_health_server

        server = build_health_server(s)
    elif args.server == "documents":
        from .mcp_documents import build_documents_server

        server = build_documents_server(s)
    elif args.server == "lifestyle":
        from .mcp_lifestyle import build_lifestyle_server

        server = build_lifestyle_server(s)
    elif args.server == "memory":
        from .mcp_memory import build_memory_server

        server = build_memory_server(s)
    elif args.server == "gateway":
        from .mcp_gateway import build_gateway_server

        server = build_gateway_server(s)
    else:
        from .broker.service import Broker
        from .mcp_splitwise import build_splitwise_server

        server = build_splitwise_server(Broker(s))
    if args.http:
        host, port = _host_port(args.http)
        server.run(transport="streamable-http", host=host, port=port)
    else:
        server.run(transport="stdio")


def cmd_serve(args):
    import uvicorn

    from .broker.approval_app import create_app
    from .broker.service import Broker

    s = _settings(args)
    mode = f"owner {s.approval.owner_login}" if s.approval.owner_login else "LOCAL DEV MODE (no Tailscale identity check)"
    print(f"Approval page on http://{s.approval.host}:{s.approval.port}/  [{mode}]")
    uvicorn.run(create_app(Broker(s)), host=s.approval.host, port=s.approval.port, log_level="warning",
                proxy_headers=False)


def cmd_fake_ollama(args):
    import uvicorn

    from .dev.fake_chat_model import create_fake_ollama

    uvicorn.run(create_fake_ollama(), host="127.0.0.1", port=args.port, log_level="warning")


def cmd_chat(args):
    from .chat.models import ChatModelError, Ollama

    s = _settings(args)
    if args.sub == "pin-models":
        from .ops.model_checks import ollama_fetch, pin

        try:
            pins = pin(s, ollama_fetch(s.chat.ollama_url))
        except Exception as exc:  # noqa: BLE001
            raise SystemExit(f"couldn't read models from Ollama: {type(exc).__name__}") from None
        for name, digest in pins.items():
            print(f"pinned {name}  {digest[:12]}")
        if not pins:
            print("None of the models in config.toml are installed yet.")
        return
    if args.sub == "learn":
        from datetime import datetime as _dt

        from .chat.learn import learn

        try:
            r = learn(s, _dt.now().astimezone(), force=args.now)
        except ChatModelError as exc:
            raise SystemExit(str(exc)) from None
        print(f"Read {r.conversations} chat(s): {r.kept} memory suggestion(s) to review"
              + (f", {sum(r.rejected.values())} dropped ({', '.join(f'{k} {v}' for k, v in sorted(r.rejected.items()))})"
                 if r.rejected else "") + ".")
        return
    if args.sub == "models":
        try:
            ms = Ollama(s.chat.ollama_url).models(refresh=True)
        except ChatModelError as exc:
            raise SystemExit(str(exc)) from None
        if not ms:
            print("No local models found. Pull one with `ollama pull`.")
        for m in ms:
            caps = ", ".join(x for x, on in (("tools", m.tools), ("images", m.vision)) if on) or "chat only"
            star = " (default)" if m.name == s.chat.default_model else " (fast)" if m.name == s.chat.fast_model else ""
            print(f"{m.name:32} {m.size_gb:>5} GB  {caps}{star}")
        from .chat.health import report as health_report
        from .chat.router import latest_redteam, ram_gb, report
        from .chat.store import ChatStore
        from .dev.golden import latest as latest_golden

        r = report(health_report(ChatStore(s.data_dir)), ms, ram_gb(), latest_redteam(s.data_dir),
                   s.chat.default_model, s.chat.fast_model, latest_golden(s.data_dir))
        for row in r["models"]:
            if row["turns"]:
                print(f"  {row['name']}: {row['turns']} turns, typical {row['median_s']} s, "
                      f"{row['tokens_per_s'] if row['tokens_per_s'] is not None else '?'} tokens/s")
            if row.get("golden"):
                print(f"  {row['name']} golden eval: {row['golden']}")
        print(f"\nVerdict: {r['verdict'].replace('_', ' ')}")
        for w in r["why"]:
            print(f"  - {w}")
        return
    import uvicorn

    from .chat.app import create_chat_app

    mode = f"owner {s.approval.owner_login}" if s.approval.owner_login else "LOCAL DEV MODE (no Tailscale identity check)"
    voice = "voice on" if s.chat.whisper_url else "voice input off ([chat] whisper_url)"
    print(f"Lares chat on http://127.0.0.1:{s.chat.port}/  [{mode}; {voice}]")
    uvicorn.run(create_chat_app(s), host="127.0.0.1", port=s.chat.port, log_level="warning", proxy_headers=False)


def cmd_set_key(args):
    from .broker.secrets import SPLITWISE_API_KEY, set_secret

    s = _settings(args)
    key = getpass.getpass("Splitwise personal API key (input hidden): ").strip()
    if not key:
        raise SystemExit("No key entered.")
    set_secret(s, SPLITWISE_API_KEY, key)
    print("Stored in the macOS Keychain (service 'lares').")


def cmd_setup_totp(args):
    import pyotp

    from .broker.secrets import APPROVAL_TOTP, get_secret, set_secret

    s = _settings(args)
    if get_secret(s, APPROVAL_TOTP) and not args.force:
        raise SystemExit("An approval code is already set up; pass --force to replace it.")
    secret = pyotp.random_base32()
    set_secret(s, APPROVAL_TOTP, secret)
    uri = pyotp.TOTP(secret).provisioning_uri(name="approvals", issuer_name="Lares")
    print("Add this to your authenticator (iPhone: Passwords app > New > Set up verification code):")
    print(f"  setup key: {secret}")
    print(f"  or URI:    {uri}")
    print("Then clear your terminal scrollback.")


def cmd_sync_friends(args):
    from .broker.service import Broker

    n = Broker(_settings(args)).sync_friends()
    print(f"Cached {n} friends (id + display name only).")


def cmd_splits(args):
    from .broker.service import Broker, BrokerError, SplitRequest

    s = _settings(args)
    b = Broker(s)
    try:
        if args.sub == "add-friend":
            f = b.store.add_friend(args.name, s.splitwise_name or "Me")
            print(f"Added {f.display_name}. Split with them in chat or with `lares splits add`.")
        elif args.sub == "friends":
            for f in b.store.friends():
                print(f.alias or f.display_name)
        elif args.sub == "add":
            p = b.add_split(SplitRequest(args.txn_id, args.friend, args.mode, args.share), approver="cli")
            print(f"Recorded: {args.friend} owes ${p.friend_share} ({p.description}, {p.txn_date}).")
        elif args.sub == "list":
            rows = b.settle_view()
            if not rows:
                print("Nothing unsettled.")
            for r in rows:
                print(f"{r['friend']}: ${r['total']} over {r['count']} split(s), {r['first_date']} to {r['last_date']}")
                print(f"  add in Splitwise as: \"{r['description']}\", ${r['total']}, {r['friend']} owes the full amount")
        elif args.sub == "import-splitwise":
            from .broker.splitwise_csv import ExportError, import_export

            try:
                r = import_export(b, Path(args.file), args.me or s.splitwise_name, args.name)
            except (ExportError, OSError) as exc:
                raise SystemExit(str(exc)) from None
            owe = Decimal(r["balance"])
            who = r["name"]
            print(f"{who}: {r['expenses']} expense(s); " + (f"{who} owes you {r['currency']} {owe}" if owe > 0 else
                  f"you owe {who} {r['currency']} {-owe}" if owe < 0 else "all settled up") + f" as of {r['as_of']}."
                  + (f" Confirmed {r['lumps_confirmed']} Lares lump(s)." if r["lumps_confirmed"] else "")
                  + ("" if r["friend_matched"] else " (Not matched to anyone in `lares splits friends`.)"))
    except (BrokerError, ValueError) as exc:
        raise SystemExit(str(exc)) from None


def cmd_alias(args):
    from .broker.store import Store

    Store(_settings(args).broker_db_path).set_alias(args.friend_id, args.alias)
    print("ok")


def cmd_audit_verify(args):
    from .audit import AuditLog

    r = AuditLog(_settings(args).audit_log_path).verify()
    print(f"{'OK' if r.ok else 'TAMPERED'}: {r.records} records" + (f" ({r.error})" if r.error else ""))
    sys.exit(0 if r.ok else 1)


def cmd_init(args):
    from .ops.bootstrap import init_data_dir

    r = init_data_dir(Path(args.path))
    for c in r.created:
        print(f"  created {c}")
    if r.kept:
        print(f"  kept {len(r.kept)} existing file(s) untouched")
    print(f"Data folder ready: {r.root}\nNext: export LARES_DATA_DIR={args.path} and edit finance/main.beancount.")


def _agents_dir(args) -> Path:
    return Path(args.agents_dir).expanduser() if args.agents_dir else Path.home() / "Library" / "LaunchAgents"


def cmd_services(args):
    from .ops import launchd

    if args.sub == "uninstall":
        for label in launchd.uninstall(_agents_dir(args)):
            print(f"  removed {label}")
        return
    if args.sub == "status":
        rows = launchd.status(_agents_dir(args))
        for label, state in rows:
            print(f"  {label:28} {state}")
        if not rows:
            print("  no Lares services installed")
        return
    s = _settings(args)
    launchd.check_installable(s)
    paths = launchd.install(s, _agents_dir(args), load=not args.dry_run)
    for path in paths:
        print(f"  {'wrote' if args.dry_run else 'loaded'} {path}")
    print(f"Logs: {s.logs_dir}")


def cmd_notify_test(args):
    from .notify import send

    s = _settings(args)
    if s.notify.backend == "none":
        raise SystemExit("notify.backend is 'none' in config.toml; set it to 'macos' or 'ntfy' first.")
    ok = send(s, "test")
    print("sent" if ok else "failed: see `lares audit` entries with event notify_failed")
    sys.exit(0 if ok else 1)


def cmd_report_weekly(args):
    from .finance.ledger import Ledger
    from .finance.report import write_weekly
    from .mcp_finance import default_today
    from .notify import send

    s = _settings(args)
    today = default_today()
    each = args.notify and not s.notify.digest  # with the digest on, one notification covers the week
    r = write_weekly(Ledger.load(s.ledger_path), today, s.reports_dir)
    print(f"wrote {r.path} ({r.attention_items} item(s) to look at)")
    if each:
        send(s, "weekly_finance", r.attention_items)
    if s.health_db_path.exists():
        from .health.report import write_weekly as write_health
        from .health.store import HealthStore

        path, n = write_health(HealthStore(s.health_db_path), s.medications_path, s.fitness_goals_path, today,
                               s.reports_dir)
        print(f"wrote {path} ({n} item(s) to look at)")
        if each and n:
            send(s, "health_flag", n)
    if (s.data_dir / "documents" / "recipients.txt").exists():
        from .documents.vault import Vault

        expiring = Vault(s).expiring(today)
        if expiring:
            print(f"{len(expiring)} document(s) expire within 6 months")
            if each:
                send(s, "document_expiring", len(expiring))
    from .lifestyle.report import write_weekly as write_lifestyle
    from .lifestyle.store import LifestyleStore
    from .lifestyle.wellbeing import week_of
    from .mcp_lifestyle import body_signals

    store = LifestyleStore(s.lifestyle_db_path)
    path, n = write_lifestyle(s, store, today, body_signals(s, today))
    print(f"wrote {path} ({n} item(s) to look at)")
    if each:
        send(s, "weekly_lifestyle", n)
    if args.notify and store.checkin(week_of(today).isoformat()) is None:
        send(s, "checkin_due", 0)
    from .digest import write as write_digest

    d = write_digest(s, today)
    print(f"wrote {d.path} ({d.attention} item(s) to look at)")
    if args.notify and s.notify.digest:
        send(s, "weekly_digest", d.attention)


def cmd_docs(args):
    from datetime import date as _date

    from .documents.vault import Vault, VaultError
    from .mcp_finance import default_today

    s = _settings(args)
    v = Vault(s)
    try:
        if args.sub == "init-key":
            key = v.init_key()
            print("Vault key created; the private key is in the Keychain. Write this on your paper key sheet")
            print("(without it, a lost Mac means unreadable documents):")
            print(f"  {key}")
            print("Then clear your terminal scrollback.")
        elif args.sub == "add":
            path = Path(args.file).expanduser()
            if not path.is_file():
                raise SystemExit(f"No such file: {args.file}")
            mrz = None
            if args.mrz:
                print("Type the two lines at the bottom of the passport photo page (input hidden).")
                mrz = getpass.getpass("line 1: ") + "\n" + getpass.getpass("line 2: ")
            d = v.add(path, args.kind, args.title, mrz=mrz,
                      expires_on=_date.fromisoformat(args.expires) if args.expires else None)
            print(f"added {d.id}: {d.title} ({d.kind}, {d.tier})" + (f", expires {d.expires_on}" if d.expires_on else ""))
            if d.fields.get("mrz_source") == "ocr":
                print("Read the passport's machine-readable lines on this Mac (all check digits passed).")
            elif d.kind == "passport" and not d.expires_on:
                print("Couldn't read the machine-readable lines from the image; rerun with --mrz to type them.")
            print(f"The vault holds an encrypted copy. Delete the original when you're ready: {path}")
        elif args.sub == "list":
            for d in v.list():
                print(f"{d.id}  {d.kind:16} {d.tier}  {d.title}" + (f"  (expires {d.expires_on})" if d.expires_on else ""))
        elif args.sub == "expiring":
            for d in v.expiring(default_today()):
                print(f"{d.expires_on}  {d.kind:16} {d.title}")
    except VaultError as exc:
        raise SystemExit(f"vault: {exc}") from exc


def cmd_fake_hevy(args):
    import uvicorn

    from .dev.fake_hevy import FAKE_HEVY_KEY, create_fake_hevy

    print(f"Fake Hevy on http://127.0.0.1:{args.port}  (API key: {FAKE_HEVY_KEY})")
    uvicorn.run(create_fake_hevy(), host="127.0.0.1", port=args.port, log_level="warning")


def cmd_fake_paperless(args):
    import uvicorn

    from .dev.fake_paperless import FAKE_PAPERLESS_TOKEN, create_fake_paperless

    print(f"Fake Paperless-ngx on http://127.0.0.1:{args.port}  (token: {FAKE_PAPERLESS_TOKEN})")
    uvicorn.run(create_fake_paperless(), host="127.0.0.1", port=args.port, log_level="warning")


def cmd_index(args):
    from .semantic import SemanticError, SemanticIndex

    s = _settings(args)
    idx = SemanticIndex(s)
    try:
        if args.sub == "status":
            st = idx.status()
            print(f"Index built {st['built_at'] or 'never'} with {st.get('model') or 'no model'}: "
                  f"{st['chunks']} chunk(s)")
            for src, n in sorted(st["by_source"].items()):
                print(f"  {src:<10} {n} item(s)")
            return
        if args.sub == "rebuild":
            r = idx.rebuild(tuple(args.source) if args.source else None)
            print(f"{r['items']} item(s), {r['chunks']} chunk(s); embedded {r['embedded']}, removed {r['removed']}")
            for src, err in r["errors"].items():
                print(f"  couldn't read {src}: {err}")
            sys.exit(1 if r["errors"] else 0)
        hits = idx.search(" ".join(args.query), args.limit, args.source)
    except SemanticError as exc:
        raise SystemExit(f"index: {exc}") from None
    for h in hits:
        flag = "  [private]" if h.local_only else ""
        print(f"{h.score:.2f}  {h.source}/{h.ref}  {h.title}{flag}")
    if not hits:
        print("No matches.")


def cmd_paperless(args):
    import httpx

    from .broker.secrets import set_secret
    from .documents.paperless import PAPERLESS_TOKEN, PaperlessError, client_from_settings

    s = _settings(args)
    if args.sub == "set-token":
        token = getpass.getpass("Paperless API token for the read-only Lares user (hidden): ").strip()
        if not token:
            raise SystemExit("No token entered.")
        set_secret(s, PAPERLESS_TOKEN, token)
        print("Stored in the Keychain.")
        return
    try:
        info = client_from_settings(s).check()
    except (PaperlessError, httpx.HTTPError) as exc:
        raise SystemExit(f"Paperless: {exc}") from None
    print(f"Paperless {info['server_version'] or '?'} (API {info['api_version'] or '?'}): "
          f"{info['documents']} document(s) visible to Lares; hidden tags: {', '.join(info['hidden_tags'])}")


def cmd_obsidian(args):
    from .notes import obsidian as O

    s = _settings(args)
    try:
        if args.sub == "check":
            info = O.check(s)
            print(f"Obsidian vault: {info['notes']} note(s) readable in {info['folders']} top-level folder(s); "
                  f"{info['private']} private (local models only). Hidden-tag notes are never read.")
            return
        found = O.search(s, " ".join(args.query), args.limit, args.private)
    except O.ObsidianError as exc:
        raise SystemExit(f"Obsidian: {exc}") from None
    for score, n, _ in found:
        print(f"{score:6.2f}  {n.path}" + ("  [private]" if n.local_only else ""))
    if not found:
        print("No matches.")


def cmd_wiki(args):
    from .audit import AuditLog
    from .mcp_finance import default_today
    from .notes import obsidian as O
    from .notes import wiki as W

    names = args.names or []
    if args.sub == "init":
        if not names:
            raise SystemExit("give the vault folder: lares wiki init ~/Notes/Vault")
        made = W.scaffold(Path(names[0]))
        print(f"Set up {len(made)} folder(s) and page(s); nothing existing was changed." if made
              else "Everything was already there; nothing changed.")
        print('Next: add [obsidian] vault = "<that folder>" to config.toml, then run `lares wiki compile`.')
        return
    s = _settings(args)
    today = default_today()
    try:
        if args.sub in ("merge", "unmerge", "apart"):
            if args.sub == "merge" and (len(names) != 1 or not args.into):
                raise SystemExit('usage: lares wiki merge "Sleep hygiene" --into "Sleep"')
            if args.sub == "unmerge" and len(names) != 1:
                raise SystemExit('usage: lares wiki unmerge "Sleep hygiene"')
            if args.sub == "apart" and len(names) != 2:
                raise SystemExit('usage: lares wiki apart "Habits" "Habit formation"')
            {"merge": lambda: W.merge(s, names[0], args.into, today), "unmerge": lambda: W.unmerge(s, names[0], today),
             "apart": lambda: W.keep_apart(s, names[0], names[1])}[args.sub]()
            print("Done.")
            return
        if args.sub == "check":
            r = W.lint(s, today)
            print(f"Wiki health: {r['pending']} source(s) waiting, {r['broken']} broken link(s), {r['thin']} thin "
                  f"concept(s), {r['taken_over']} page(s) you took over. Details: {s.obsidian.wiki_folder}/_Health.md")
            return
        from .localmodel import asker
        from .privacy import LocalOnlyError, check_local_model

        model = s.obsidian.wiki_model or s.chat.default_model
        try:
            check_local_model(model, s.chat.ollama_url)
        except LocalOnlyError as exc:
            raise SystemExit(f"Wiki: {exc}") from None
        r = W.compile_wiki(s, asker(s, model), today, model, limit=args.limit)
        W.lint(s, today)
    except (O.ObsidianError, W.WikiError) as exc:
        raise SystemExit(f"Wiki: {exc}") from None
    AuditLog(s.audit_log_path).append("wiki", "compiled", compiled=r.compiled, unchanged=r.unchanged,
                                      removed=r.removed, failed=r.failed, left=r.left)
    print(f"Wiki: {r.compiled} compiled, {r.unchanged} unchanged, {r.removed} removed, {r.failed} failed, "
          f"{r.articles} topic article(s) written"
          + (f", {r.left} left for the next run" if r.left else "")
          + (f", {r.skipped_edited} page(s) left alone because you edited them" if r.skipped_edited else "") + ".")


def cmd_readwise(args):
    from .broker.secrets import set_secret
    from .notes import readwise as R

    s = _settings(args)
    if args.sub == "set-token":
        token = getpass.getpass("Readwise access token (readwise.io/access_token, hidden): ").strip()
        if not token:
            raise SystemExit("No token entered.")
        set_secret(s, R.READWISE_TOKEN, token)
        print("Stored in the Keychain.")
        return
    try:
        if args.sub == "check":
            R.client_from_settings(s).check()
            c = R.ReadwiseStore(R.store_path(s)).counts()
            print(f"Readwise token works. On this Mac: {c['highlights']} highlight(s) from {c['books']} source(s).")
            return
        r = R.sync(s)
    except R.ReadwiseError as exc:
        raise SystemExit(f"Readwise: {exc}") from None
    print(f"{'Full' if r['full'] else 'Incremental'} sync: {r['added']} new, {r['updated']} changed, "
          f"{r['removed']} removed. On this Mac: {r['highlights']} highlight(s) from {r['books']} source(s).")


def cmd_spotify(args):
    import webbrowser

    from .broker.secrets import delete_secret, get_secret, set_secret
    from .music import spotify as S

    s = _settings(args)
    try:
        if args.sub == "connect":
            print("Opening Spotify in your browser. Approve Lares there, then come back here.")
            print(f"(The app's Redirect URI must be http://127.0.0.1:{s.spotify.redirect_port}/callback)")
            token = S.connect(s, webbrowser.open)
            set_secret(s, S.SPOTIFY_REFRESH, token)
            print("Connected. The sign-in is stored in the Keychain; set [spotify] enabled = true to show it on Today.")
        elif args.sub == "disconnect":
            gone = delete_secret(s, S.SPOTIFY_REFRESH)
            print("Removed the Spotify sign-in from the Keychain." if gone else "Spotify wasn't connected.")
            print("To revoke it on Spotify's side too: spotify.com > Account > Manage apps.")
        else:
            if not get_secret(s, S.SPOTIFY_REFRESH):
                print("Not connected. Run `lares spotify connect`.")
                return
            np = S.client_from_settings(s).now_playing()
            print("Connected. " + ("Nothing playing right now." if np is None else
                                   f"{'Playing' if np.is_playing else 'Paused'}: {np.title} · {np.artist}"))
    except S.SpotifyError as exc:
        raise SystemExit(f"Spotify: {exc}") from None


def cmd_email(args):
    from datetime import UTC, datetime

    from .broker.secrets import set_secret
    from .mail.imap import EMAIL_SECRET, MailError
    from .mail.store import MailStore
    from .mail.sync import sync
    from .mcp_finance import default_today

    s = _settings(args)
    if args.sub == "set-password":
        pw = getpass.getpass("App-specific password for this mail account (hidden; not your main password): ").strip()
        if not pw:
            raise SystemExit("No password entered.")
        set_secret(s, EMAIL_SECRET, pw)
        print("Stored in the Keychain.")
        return
    from .mail import triage as TG

    try:
        r = sync(s, default_today(), datetime.now(UTC))
    except MailError as exc:
        raise SystemExit(f"Email: {exc}") from None
    store = MailStore(s.data_dir)
    sorted_n = 0
    if s.email.sort_model:
        from .localmodel import asker
        from .privacy import check_local_model

        check_local_model(s.email.sort_model, s.chat.ollama_url)
        sorted_n = TG.sort_with_model(store, default_today(), asker(s, s.email.sort_model), s.email.sort_model)
    c = TG.counts(TG.collect(store, default_today(), reply_days=s.email.reply_days,
                             followup_days=s.email.followup_days))
    waiting = ", ".join(f"{n} {TG.LABELS[k].lower()}" for k, n in c.items() if n)
    print(f"Read {r.fetched} new message(s) from {', '.join(repr(f) for f in s.email.all_folders())}: {r.added} saved, "
          f"{r.skipped_large} too large, {r.unreadable} unreadable. On this Mac: {store.count()} email(s)"
          + (f"; the local model sorted {sorted_n}" if sorted_n else "")
          + (f". Waiting on you: {waiting}." if waiting else ". Nothing waiting on you.")
          + " Nothing was changed on the mail server.")


def cmd_calendar(args):
    from .audit import AuditLog
    from .broker.secrets import delete_secret, set_secret
    from .cal import google as G
    from .mcp_finance import default_today

    s = _settings(args)
    if args.sub == "add":
        url = getpass.getpass("Paste the calendar's 'Secret address in iCal format' (hidden): ").strip()
        try:
            url = G.check_url(url)
        except G.CalendarError as exc:
            raise SystemExit(f"Calendar: {exc}") from None
        urls = G.urls_from_keychain(s)
        if url not in urls:
            set_secret(s, G.KEYCHAIN_ITEM, "\n".join([*urls, url]))
        print(f"Stored in the Keychain ({len(set([*urls, url]))} calendar(s)). Set [calendar] google = true, then run "
              "`lares calendar sync`.")
        return
    if args.sub == "remove":
        delete_secret(s, G.KEYCHAIN_ITEM)
        for f in G.calendar_dir(s.data_dir).glob("google-*.ics"):
            f.unlink()
        print("Removed the addresses from the Keychain and the copies from this Mac. To cut access for good, reset "
              "the secret address in Google Calendar's settings.")
        return
    if not s.calendar.google:
        raise SystemExit("Calendar: set [calendar] google = true in config.toml first.")
    urls = G.urls_from_keychain(s)
    if not urls:
        raise SystemExit("Calendar: no address stored yet; run `lares calendar add`.")
    r = G.GoogleCalendar(urls, AuditLog(s.audit_log_path)).sync(s.data_dir, default_today())
    print(f"Read {r.calendars} calendar(s): {r.events} event(s) from last week to four months ahead"
          + (f"; {r.failed} couldn't be read" if r.failed else "") + ". Nothing was changed in Google Calendar.")
    if r.failed and not r.calendars:
        raise SystemExit(1)


def cmd_fake_readwise(args):
    import uvicorn

    from .dev.fake_readwise import FAKE_READWISE_TOKEN, create_fake_readwise

    print(f"Fake Readwise on http://127.0.0.1:{args.port}  (token: {FAKE_READWISE_TOKEN})")
    uvicorn.run(create_fake_readwise(), host="127.0.0.1", port=args.port, log_level="warning")


def cmd_fitness(args):
    from .broker.secrets import set_secret
    from .fitness.hevy import HEVY_API_KEY, sync

    s = _settings(args)
    if args.sub == "set-key":
        key = getpass.getpass("Hevy API key from hevy.com/settings?developer (hidden): ").strip()
        if not key:
            raise SystemExit("No key entered.")
        set_secret(s, HEVY_API_KEY, key)
        print("Stored in the Keychain.")
        return
    r = sync(s)
    print(f"{r.mode}: {r.upserted} workout(s) updated, {r.deleted} deleted"
          + (f", {r.unknown_events} unknown event(s)" if r.unknown_events else ""))
    for e in r.errors:
        print(f"error: {e}")
    sys.exit(1 if r.errors else 0)


def _import_lab_pdf(s, path, store, args):
    from datetime import date as _date

    from .audit import AuditLog
    from .documents.ocr import default_engine
    from .health.lab_pdf import LabPdfError, LocalLabModel, import_pdf
    from .health.labs import LabImportError

    try:
        model = LocalLabModel(s.health.lab_pdf_model, s.health.ollama_url) if s.health.lab_pdf_model else None
        when = _date.fromisoformat(args.date) if args.date else None
        summary, result, rows = import_pdf(path, store, collected_on=when, dry_run=args.dry_run, model=model,
                                           ocr=default_engine())
    except (LabPdfError, LabImportError, ValueError) as exc:
        raise SystemExit(f"Couldn't import {path.name}: {exc}") from None
    AuditLog(s.audit_log_path).append("health", "lab_pdf_read", pages=result.pages, rows=len(rows),
                                      method=result.method, hidden_runs=result.hidden_runs,
                                      rejected=len(result.rejected), dry_run=bool(args.dry_run))
    print(f"{path.name}: {result.pages} page(s), collected {rows[0].collected_on if rows else 'unknown'}, "
          f"read by {result.method}" + (" (on-device OCR)" if result.ocr_used else ""))
    for r in rows:
        flag = f" [{r.lab_flag}]" if r.lab_flag else ""
        ref = f"  ref {r.ref_low or ''}-{r.ref_high or ''}" if (r.ref_low or r.ref_high) else ""
        print(f"  {r.test_name:<32} {r.value:>8} {r.unit:<10}{flag}{ref}  ({r.source_ref})")
    if result.hidden_runs:
        print(f"  ignored {result.hidden_runs} piece(s) of hidden text (white or invisible) in the PDF")
    if result.rejected:
        print(f"  dropped {len(result.rejected)} model-proposed row(s) not found on the page")
    if not rows:
        print("  no results table found" + ("" if s.health.lab_pdf_model else
                                            "; set [health] lab_pdf_model to let a local model try"))
    if args.dry_run:
        print("dry run: nothing stored")
    return summary


def cmd_care(args):
    from datetime import date as _date

    from .health import care as C
    from .mcp_finance import default_today

    s = _settings(args)
    today = default_today()
    try:
        cfg = C.load(s.care_path)
    except C.CareError as exc:
        raise SystemExit(str(exc)) from None
    if args.sub == "done":
        kind = "refill" if args.refill else "checkup"
        names = {x["name"].lower(): x["name"] for x in cfg[kind]}
        if args.name.lower() not in names:
            raise SystemExit(f"No {kind} named {args.name!r} in care.toml. Known: {', '.join(names.values()) or 'none'}")
        day = _date.fromisoformat(args.date) if args.date else today
        C.record(s.health_db_path, kind, names[args.name.lower()], day)
        print(f"Recorded {names[args.name.lower()]} on {day}.")
        return
    for d in C.schedule(s.care_path, s.health_db_path, today)["items"]:
        print(f"{d['kind']:8} {d['name']:28} last {d['last'] or '-':10}  next {d['due'] or '-':10}  {d['status']}")


def cmd_health(args):
    from .health import analysis as H
    from .health.labs import CSV_TEMPLATE, import_csv, import_fhir
    from .health.store import HealthStore

    if args.sub == "labs-template":
        print(CSV_TEMPLATE, end="")
        return
    s = _settings(args)
    if args.sub == "set-token":
        import secrets as _secrets

        from .broker.secrets import set_secret
        from .health.receiver import INGEST_TOKEN

        token = _secrets.token_urlsafe(32)
        set_secret(s, INGEST_TOKEN, token)
        print("Stored in the Keychain. In Health Auto Export > Automations > REST API, add the header")
        print(f"  Authorization: Bearer {token}")
        print("Then clear your terminal scrollback.")
        return
    if args.sub == "receiver":
        import uvicorn

        from .broker.secrets import get_secret
        from .health.receiver import INGEST_TOKEN, create_receiver

        token = get_secret(s, INGEST_TOKEN) or ""
        print(f"Health Auto Export receiver on http://127.0.0.1:{s.health.receiver_port}/ingest")
        uvicorn.run(create_receiver(s, token), host="127.0.0.1", port=s.health.receiver_port, log_level="warning")
        return
    store = HealthStore(s.health_db_path)
    if args.sub == "import-labs":
        path = Path(args.file).expanduser()
        if not path.is_file():
            raise SystemExit(f"No such file: {args.file}")
        if path.suffix.lower() == ".pdf":
            r = _import_lab_pdf(s, path, store, args)
            if args.dry_run:
                sys.exit(1 if r.errors else 0)
        else:
            r = (import_fhir if path.suffix.lower() == ".json" else import_csv)(path, store)
        print(f"added {r.added}, already had {r.duplicates}")
        for name in r.unmapped:
            print(f"  not recognised (kept as-is): {name}")
        for e in r.errors:
            print(f"  error: {e}")
        sys.exit(1 if r.errors else 0)
    if args.sub == "flags":
        flags = H.lab_flags(store)
        for f in flags:
            print(f"[{f.tier}] {f.name} {f.value} {f.unit} ({f.date}): {f.detail}")
        if not flags:
            print("No lab flags.")


def cmd_heartbeat(args):
    from .ops import heartbeat as H

    s = _settings(args)
    if args.sub == "set-key":
        from .broker.secrets import set_secret

        key = getpass.getpass("Healthchecks project ping key (hidden): ").strip()
        try:
            H.ping_url(key, "lares-mac")
        except H.HeartbeatError as exc:
            raise SystemExit(str(exc)) from None
        set_secret(s, H.KEY_NAME, key)
        print("Stored in the Keychain.")
        return
    if not s.heartbeat.enabled:
        if args.sub == "wrap":  # still run the job itself
            sys.exit(H.wrap(s, args.job, _wrapped(args.cmd)))
        raise SystemExit("Heartbeat is off: set [heartbeat] enabled = true in config.toml")
    if args.sub == "ping":
        from .ops import launchd as L

        agents = _agents_dir(args)
        states = L.status(agents) if any(agents.glob(f"{L.PREFIX}*.plist")) else []
        ok = H.machine_ping(s, states)
        print("ping sent" if ok else "ping NOT sent (no key, no network, or Healthchecks refused it)")
        sys.exit(0 if ok else 1)
    if args.sub == "test":
        ok = H.ping(s, "lares-test")
        print("Sent a test ping to the check \"lares-test\"." if ok else "Test ping failed.")
        sys.exit(0 if ok else 1)
    if args.sub == "wrap":
        sys.exit(H.wrap(s, args.job, _wrapped(args.cmd)))


def _wrapped(cmd: list[str]) -> list[str]:
    return cmd[1:] if cmd and cmd[0] == "--" else cmd


def cmd_backup(args):
    from .ops import backup as B

    s = _settings(args)
    try:
        if args.sub == "set-password":
            pw = B.set_password(s)
            print("Stored in the Keychain. Write this on your paper key sheet; without it the backups are unreadable:")
            print(f"  {pw}")
            print("Then clear your terminal scrollback.")
            return
        if args.sub == "set-b2":
            from .broker.secrets import set_secret

            set_secret(s, B.B2_ID, getpass.getpass("B2 application key ID (hidden): ").strip())
            set_secret(s, B.B2_KEY, getpass.getpass("B2 application key (hidden): ").strip())
            print("Stored in the Keychain.")
            return
        if args.sub == "prune":
            repos = [r for r in s.backup.repositories if not args.repo or r == args.repo]
            for repo in repos:
                admin: dict[str, str] = {}
                if repo.startswith("b2:") and repo in s.backup.append_only:
                    print(f"Admin B2 key for {B._redact(repo)} (with deleteFiles; used for this run only, not stored)")
                    admin = {"B2_ACCOUNT_ID": getpass.getpass("  key ID (hidden): ").strip(),
                             "B2_ACCOUNT_KEY": getpass.getpass("  key (hidden): ").strip()}
                r = B.prune(s, repo, admin)
                print(f"{'OK  ' if r.ok else 'FAIL'} {B._redact(repo)} {r.detail}")
            return
        if args.sub == "restore-drill":
            results = B.restore_drill(s)
            for r in results:
                print(f"{'PASS' if r.ok else 'FAIL'} {r.repo}")
                for c in r.checks:
                    print(f"    {c}")
            sys.exit(0 if all(r.ok for r in results) else 1)
        fn = {"init": B.init_repos, "run": B.run_backup, "check": B.check, "snapshots": B.snapshots}[args.sub]
        results = fn(s)
    except B.BackupError as exc:
        if args.sub == "run":
            from .notify import send

            send(s, "backup_failed")
        raise SystemExit(f"backup: {exc}") from exc
    for r in results:
        print(f"{'OK  ' if r.ok else 'FAIL'} {r.repo}" + (f"\n{r.detail}" if r.detail else ""))
    if args.sub == "run" and not all(r.ok for r in results):
        from .notify import send

        send(s, "backup_failed")
    sys.exit(0 if all(r.ok for r in results) else 1)


def cmd_journal(args):
    """Standard Notes journal sync and mood reading."""
    from datetime import datetime

    from .audit import AuditLog
    from .broker.secrets import get_secret, set_secret

    s = _settings(args)
    now = datetime.now(UTC).astimezone()
    today = now.date()
    if args.sub in ("sn-login", "sn-sync", "sn-status", "sn-logout"):
        from .standardnotes import sync as SN
        from .standardnotes.client import SNError, SNMfaRequired, StandardNotesClient

        if args.sub == "sn-status":
            print(SN.status(s, get_secret))
            return
        if args.sub == "sn-logout":
            set_secret(s, SN.SESSION_ENTRY, "")
            AuditLog(s.audit_log_path).append("cli", "standardnotes_logout")
            print("Removed the keys and session from the Keychain. Also end the session in Standard Notes "
                  "(its sessions list) so the token stops working there too.")
            return
        if not s.standardnotes.enabled:
            raise SystemExit("Standard Notes sync is off: set [standardnotes] enabled = true in config.toml first.")
        client = StandardNotesClient(s.standardnotes.host)
        try:
            if args.sub == "sn-login":
                print("Use the separate journal-only Standard Notes account, never your main one.")
                email = input("Journal account email: ").strip()
                password = getpass.getpass("Password (input hidden, not stored): ")
                try:
                    SN.login(s, client, email, password, set_secret)
                except SNMfaRequired:
                    code = input("Two-factor code: ").strip()
                    SN.login(s, client, email, password, set_secret, mfa_code=code)
                del password
                AuditLog(s.audit_log_path).append("cli", "standardnotes_login")
                print("Signed in. Keys and session are in the Keychain; the password was not kept.")
                return
            r = SN.run(s, client, now, get_secret, set_secret, AuditLog(s.audit_log_path))
        except SNError as exc:
            raise SystemExit(str(exc)) from None
        c = r.counts()
        print(f"journal notes in scope {c['scoped_notes']} (other notes skipped, not decrypted: "
              f"{c['skipped_out_of_scope']}); pulled {c['pulled']}, updated here {c['updated_from_remote']}, "
              f"pushed {c['pushed_new']} new and {c['pushed_updates']} updated")
        if r.conflicts:
            print(f"changed on both sides, left alone: {', '.join(r.conflicts)}. Merge them by hand, then sync again.")
        for e in r.errors:
            print("note:", e)
        return

    from .lifestyle import mood as M
    from .lifestyle.store import LifestyleStore

    store = LifestyleStore(s.lifestyle_db_path)
    if args.sub == "read-moods":
        try:
            model = M.LocalMoodModel(s.mood.model, s.mood.ollama_url)
            out = M.read_pending(store, s.journal_dir, model, today, now, limit=args.limit)
        except M.MoodError as exc:
            raise SystemExit(str(exc)) from None
        AuditLog(s.audit_log_path).append("cli", "moods_read", **out)
        print(f"read {out['read']} entr{'y' if out['read'] == 1 else 'ies'}"
              + (f"; {out['unusable_answers']} answer(s) didn't pass the checks and were dropped"
                 if out["unusable_answers"] else ""))
    else:
        import json as _json

        print(_json.dumps(M.trend(store, s.journal_dir, today), indent=2))


def cmd_life(args):
    from datetime import datetime

    from .audit import AuditLog
    from .lifestyle import journal as J
    from .lifestyle import wardrobe as W
    from .lifestyle import wellbeing as B
    from .lifestyle.store import LifestyleStore
    from .mcp_finance import default_today

    s = _settings(args)
    store = LifestyleStore(s.lifestyle_db_path)
    today = default_today()
    if args.sub == "pack":
        from .lifestyle.weather import WeatherError
        from .mcp_lifestyle import weather_client

        start, end = _date_arg(args.start), _date_arg(args.end)
        try:
            fc = weather_client(s, store, AuditLog(s.audit_log_path)).trip(args.destination, start, end)
            plan = W.plan(W.load_items(s.wardrobe_path), W.load_preferences(s.preferences_path), fc, start, end,
                          args.activity or [], args.level, args.bag)
        except (WeatherError, ValueError) as exc:
            raise SystemExit(f"error: {exc}") from None
        print(W.render_markdown(plan), end="")
    elif args.sub == "wardrobe-photos":
        from .lifestyle import wardrobe_photos as P

        paths = []
        for raw in args.photos:
            p = Path(raw).expanduser()
            paths += sorted(p.iterdir()) if p.is_dir() else [p]
        try:
            vision = P.LocalVision(s.wardrobe.vision_model, s.wardrobe.ollama_url)
        except P.PhotoError as exc:
            raise SystemExit(f"error: {exc}") from None
        for name, outcome in P.import_photos(paths, s.wardrobe_path, vision):
            print(f"{name}: {outcome}")
        print(f"Check {P.proposed_path(s.wardrobe_path)} (fix or delete entries), then: lares life wardrobe-accept")
    elif args.sub == "wardrobe-accept":
        from .lifestyle import wardrobe_photos as P

        print(f"added {P.accept(s.wardrobe_path)} item(s) to {s.wardrobe_path.name}")
    elif args.sub == "trips":
        from .lifestyle import trips as T
        from .lifestyle.weather import WeatherError
        from .mcp_lifestyle import weather_client

        events = T.read_events(s, today)
        if args.prepare:
            try:
                made = T.prepare(s, today, events, weather_client(s, store, AuditLog(s.audit_log_path)), args.notify)
            except WeatherError as exc:
                raise SystemExit(f"error: {exc}") from None
            for t in made:
                print(f"prepared {T.prepared_path(s.reports_dir, t).name}")
        found = T.upcoming(T.detect(events, s.trips.home), today, args.days)
        print("\n".join(f"{t.start} to {t.end}  {t.destination}" for t in found) or "No trips found.")
    elif args.sub == "status":
        from .mcp_lifestyle import body_signals

        a = B.assess(store, today, body_signals(s, today))
        print(f"Status: {a['status']}" + (" (this week's check-in is due)" if a["checkin_due"] else ""))
        for d in a.get("drivers", []):
            print(f"  - {d}")
        for r in B.course_correction(a, W.load_preferences(s.preferences_path).get("dating_rules")):
            print(f"  > {r}")
        if a.get("safety_note"):
            print(a["safety_note"])
    elif args.sub == "checkin":
        answers = {}
        print("Weekly check-in (Enter skips an optional question).")
        print("Frequency: " + ", ".join(f"{i}={x}" for i, x in enumerate(B.FREQ)))
        for k, q in B.CBI_ITEMS:
            answers[k] = _ask(q, 0, 4, required=True)
        for k, q, _ in B.DATING_ITEMS:
            answers[k] = _ask(q, 0, 4)
        print("Over the last 2 weeks: " + ", ".join(f"{i}={x}" for i, x in enumerate(B.PHQ_SCALE)))
        for k, q in B.PHQ_ITEMS:
            answers[k] = _ask(q, 0, 3, required=True)
        for k, q in B.COUNT_FIELDS:
            answers[k] = _ask(q, 0, 1440)
        answers["energy_after"] = _ask("Energy after dates, -2..2", -2, 2)
        sc = B.save_checkin(store, today, {k: v for k, v in answers.items() if v is not None},
                            datetime.now(UTC).isoformat())
        print(f"Saved. Burnout {sc['cbi']}, dating strain {sc['dating']}, PHQ-2 {sc['phq2']}, GAD-2 {sc['gad2']}.")
        if (sc["phq2"] or 0) >= 3 or (sc["gad2"] or 0) >= 3:
            print(B.SAFETY)
    elif args.sub == "log":
        store.log_interaction((_date_arg(args.day) if args.day else today).isoformat(), args.person.lower(),
                              args.kind, args.energy)
        print("logged")
    elif args.sub == "journal":
        path = J.append_entry(s.journal_dir, today, args.text, args.mood, args.energy, args.tag or [],
                              datetime.now(UTC).astimezone())
        print(f"saved to {path}")
    elif args.sub == "practice":
        if args.csv:
            added, dupes = J.import_practice_csv(Path(args.csv).expanduser(), store, args.hobby)
            print(f"imported {added} session(s), skipped {dupes} already imported")
        elif args.minutes:
            store.add_practice(today.isoformat(), args.hobby, args.minutes, args.focus, args.quality, args.bpm, "cli")
            print("logged")
        else:
            import json as _json

            print(_json.dumps(J.practice_summary(store, args.hobby, today, 8, J.load_hobby_goals(s.hobby_goals_path)),
                              indent=2))


def _date_arg(v: str):
    from datetime import date as _date

    try:
        return _date.fromisoformat(v)
    except ValueError:
        raise SystemExit(f"error: {v!r} is not a YYYY-MM-DD date") from None


def _ask(question: str, lo: float, hi: float, required: bool = False):
    while True:
        raw = input(f"{question} [{lo:g}-{hi:g}]: ").strip()
        if not raw and not required:
            return None
        try:
            v = float(raw)
            if lo <= v <= hi:
                return int(v) if v.is_integer() else v
        except ValueError:
            pass
        print(f"  please enter a number from {lo:g} to {hi:g}")


def cmd_status(args):
    import json as _json

    from .ops import launchd as L
    from .ops.status import collect, render

    s = _settings(args)
    agents = _agents_dir(args)
    states = L.status(agents) if any(agents.glob(f"{L.PREFIX}*.plist")) else []
    from .ops.model_checks import ollama_fetch

    try:
        fetch = ollama_fetch(s.chat.ollama_url)
    except Exception:  # noqa: BLE001 - not a loopback URL: nothing to check
        fetch = None
    st = collect(s, _today(), service_states=states, ollama=fetch)
    print(_json.dumps(st.as_dict(), indent=2) if args.json else render(st), end="" if not args.json else "\n")
    sys.exit({"ok": 0, "off": 0, "warn": 1, "alert": 2}[st.worst])


def cmd_update(args):
    from .audit import AuditLog
    from .ops import launchd as L
    from .ops.update import UpdateError, apply, plan, repo_root

    s = _settings(args)
    try:
        root = repo_root(Path(__file__).resolve().parent)
        p = plan(root)
    except UpdateError as exc:
        raise SystemExit(f"error: {exc}") from None
    if p.up_to_date:
        print("Already up to date.")
        return
    print(f"{len(p.commits)} new commit(s) on main:")
    for line in p.commits[:30]:
        print(f"  {line}")
    if not args.yes and input("Update, run the tests and restart services? [y/N] ").strip().lower() != "y":
        print("Nothing changed.")
        return
    installed = any(_agents_dir(args).glob(f"{L.PREFIX}*.plist"))
    reload = (lambda: L.install(s, _agents_dir(args))) if installed else None
    ok = apply(root, p, AuditLog(s.audit_log_path), reload)
    print("Updated." + (" Services restarted." if installed else "") if ok else "Update rolled back; see test output above.")
    sys.exit(0 if ok else 1)


def cmd_gateway(args):
    from .gateway.service import ANTHROPIC_KEY, Gateway

    s = _settings(args)
    if args.sub == "set-key":
        import getpass

        from .broker.secrets import set_secret

        key = getpass.getpass("Anthropic API key (input hidden): ").strip()
        if not key.startswith("sk-ant-"):
            raise SystemExit("error: that doesn't look like an Anthropic API key")
        set_secret(s, ANTHROPIC_KEY, key)
        print("Stored in the Keychain.")
        return
    gw = Gateway(s)
    for r in gw.store.list(None, args.limit):
        print(f"{r.id}  {r.status:9}  {r.created_at[:16]}  {r.purpose}")
        if args.show and r.status == "answered":
            print("  " + (r.answer or "").replace("\n", "\n  "))


def cmd_db(args):
    from . import db

    s = _settings(args)
    dbs = db.find_databases(s.data_dir)
    if args.sub == "status":
        for p in dbs:
            print(f"{'plain    ' if db.is_plaintext(p) else 'encrypted'}  {p.relative_to(s.data_dir)}")
        if not dbs:
            print("No databases yet.")
        return
    # encrypt
    import secrets as _secrets

    from .broker.secrets import get_secret, set_secret

    plain = [p for p in dbs if db.is_plaintext(p)]
    if not plain:
        print("All databases are already encrypted.")
        return
    if not args.yes:
        print("Stop the services first (uv run lares services uninstall), then rerun with --yes.")
        print("Will encrypt: " + ", ".join(str(p.relative_to(s.data_dir)) for p in plain))
        return
    key = get_secret(s, db.DB_KEY)
    if not key:
        key = _secrets.token_hex(32)
        set_secret(s, db.DB_KEY, key)
        print("Created a database key in the Keychain (item 'db_key'). Your backups need it too: keep a copy "
              "in your password manager.")
    db.set_key(key)
    for p in plain:
        db.encrypt_file(p, key)
        print(f"encrypted  {p.relative_to(s.data_dir)}")
    print("Done. Start the services again: uv run lares services install")


def cmd_memory(args):
    from . import memory as M

    s = _settings(args)
    hits = M.recall(s, args.query or "", args.limit)
    if not hits:
        print("No memories yet." if not args.query else "Nothing matches.")
    for _, m in hits:
        print(f"{m.id}  {m.created[:10]}  [{', '.join(m.tags)}]  {m.text}")


def cmd_capture(args):
    from . import capture as C

    s = _settings(args)
    if args.sub == "set-token":
        import secrets as _secrets

        from .broker.secrets import set_secret

        token = _secrets.token_urlsafe(32)
        set_secret(s, C.CAPTURE_TOKEN, token)
        print("Stored in the Keychain. In each iPhone Shortcut's 'Get Contents of URL' action add the header")
        print(f"  Authorization: Bearer {token}")
        print("Restart the approvals page (lares services install), then clear your terminal scrollback.")
        return
    if args.sub == "inbox":
        notes = C.inbox(s, args.days)
        if not notes:
            print("Inbox is empty.")
        for day, text in notes:
            print(f"# {day}\n{text}")


def cmd_inbox(args):
    from datetime import datetime as _dt

    from .audit import AuditLog
    from .onboard import run_inbox

    s = _settings(args)
    run = run_inbox(s, _today(), _dt.now().astimezone())
    for r in run.statements:
        print(f"statement {r['file']}: " + (r["error"] or f"{r['new']} new into {r['account']}, {r['guessed']} "
              f"categorized by the local model, {r['review']} to review"
              + (f", {r['dropped']} rows not found in the text were dropped" if r["dropped"] else "")))
    for r in run.documents:
        print(f"document {r['file']}: " + (r["error"] or f"filed as {r['kind']}"
              + (f", expires {r['expires_on']}" if r["expires_on"] else "")
              + (f", {r['lab_rows']} lab values" if r["lab_rows"] else "")))
    for line in run.clothes:
        print("clothes " + line)
    if run.guessed or run.flagged:
        print(f"categories: {run.guessed} booked from confident guesses, {run.flagged} waiting on the review page")
    if not (run.statements or run.documents or run.clothes or run.guessed or run.flagged):
        print("nothing in the inbox folders")
    AuditLog(s.audit_log_path).append("cli", "inbox_run", statements=len(run.statements), documents=len(run.documents),
                     clothes=len(run.clothes), guessed=run.guessed, flagged=run.flagged)


def cmd_selfcheck(args):
    from datetime import datetime as _dt

    from .audit import AuditLog
    from .ops import selfcheck

    s = _settings(args)
    found = selfcheck.run(s, _dt.now().astimezone(), _agents_dir(args), fix=not args.no_fix)
    if not found:
        print("all good")
    for f in found:
        print(f"{f.level:6} {f.name}: {f.detail}" + (f"\n       fix: {f.fix}" if f.fix else ""))
    AuditLog(s.audit_log_path).append("cli", "selfcheck", problems=sum(f.level in ("warn", "alert") for f in found),
                     fixed=sum(f.level == "fixed" for f in found))
    raise SystemExit(1 if any(f.level == "alert" for f in found) else 0)


def cmd_brief(args):
    """Write today's brief with the local model (launchd runs this early each morning) and optionally ping."""
    from datetime import date as _date

    from . import brief as BR
    from .audit import AuditLog
    from .localmodel import asker

    s = _settings(args)
    day = _date.fromisoformat(args.date) if args.date else _date.today()
    kind = BR.EVENING if args.evening else BR.MORNING
    ask = asker(s) if (s.chat.default_model or s.finance.model) else None
    b = BR.write(s, day, kind, ask)
    for line in b.sentences:
        print(line)
    if b.question:
        print(f"\n{b.question}")
    if args.notify and kind == BR.MORNING:
        from .notify import send

        send(s, "morning_brief")  # fixed wording: the brief itself never leaves the Mac
    AuditLog(s.audit_log_path).append("cli", "brief", kind=kind, via=b.via, sentences=len(b.sentences))


def cmd_autocat(args):
    from .audit import AuditLog
    from .finance import batch
    from .localmodel import asker

    s = _settings(args)
    booked, flagged = batch.guess_pending(s.ledger_path, s.imports_dir, s.finance_dir, asker(s),
                                          s.finance.accept_confidence)
    print(f"{booked} booked from confident guesses, {flagged} waiting on the review page (/finance/review)")
    AuditLog(s.audit_log_path).append("cli", "finance_autocat", booked=booked, flagged=flagged)


def _today():
    from .mcp_finance import default_today

    return default_today()


def build_parser() -> argparse.ArgumentParser:
    from .config import SEMANTIC_SOURCES

    p = argparse.ArgumentParser(prog="lares", description="Privacy-first local life layer")
    p.add_argument("--data-dir", help="data folder (default: $LARES_DATA_DIR; no implicit default)")
    sub = p.add_subparsers(dest="cmd", required=True)

    dev = sub.add_parser("dev").add_subparsers(dest="sub", required=True)
    g = dev.add_parser("gen-fixtures", help="write synthetic data")
    g.add_argument("--out", default="fixtures")
    g.add_argument("--force", action="store_true")
    g.set_defaults(func=cmd_gen_fixtures)
    f = dev.add_parser("fake-splitwise", help="run a local fake Splitwise API")
    f.add_argument("--port", type=int, default=8799)
    f.set_defaults(func=cmd_fake_splitwise)
    rt = dev.add_parser("redteam", help="injection eval of your local model on synthetic data")
    rt.add_argument("--model", required=True, help="Ollama model, e.g. qwen3.5:9b")
    rt.add_argument("--ollama-url", default="http://127.0.0.1:11434")
    rt.add_argument("--fixtures", default="fixtures/data", help="the repo's synthetic fixture folder")
    rt.add_argument("--only", action="append", help="run one scenario id (repeatable)")
    rt.add_argument("--json", action="store_true")
    rt.set_defaults(func=cmd_redteam)
    ge = dev.add_parser("golden", help="tool-choice and number-faithfulness eval of your local model on synthetic data")
    ge.add_argument("--model", required=True, help="Ollama model, e.g. lares-qwen")
    ge.add_argument("--ollama-url", default="http://127.0.0.1:11434")
    ge.add_argument("--fixtures", default="fixtures/data", help="the repo's synthetic fixture folder")
    ge.add_argument("--only", action="append", help="run one case id or area (repeatable)")
    ge.add_argument("--json", action="store_true")
    ge.add_argument("--all-tools", action="store_true", help="offer every tool, as before per-area tool sets")
    ge.set_defaults(func=cmd_golden)
    fh = dev.add_parser("fake-hevy", help="run a local fake Hevy API")
    fh.add_argument("--port", type=int, default=8798)
    fh.set_defaults(func=cmd_fake_hevy)
    fp = dev.add_parser("fake-paperless", help="run a local fake Paperless-ngx API")
    fp.add_argument("--port", type=int, default=8797)
    fp.set_defaults(func=cmd_fake_paperless)
    fo = dev.add_parser("fake-ollama", help="run a local fake Ollama (no real model) for Lares chat")
    fo.add_argument("--port", type=int, default=11435)
    fo.set_defaults(func=cmd_fake_ollama)
    fr = dev.add_parser("fake-readwise", help="run a local fake Readwise API")
    fr.add_argument("--port", type=int, default=8796)
    fr.set_defaults(func=cmd_fake_readwise)

    fin = sub.add_parser("finance").add_subparsers(dest="sub", required=True)
    i = fin.add_parser("import", help="import a bank CSV into the ledger")
    i.add_argument("csv")
    i.add_argument("--profile", required=True)
    i.add_argument("--dry-run", action="store_true")
    i.set_defaults(func=cmd_import)
    fin.add_parser("autocat", help="ask the local model to guess categories still missing").set_defaults(func=cmd_autocat)
    fin.add_parser("check", help="validate the ledger").set_defaults(func=cmd_check)
    fin.add_parser("simplefin-connect", help="connect SimpleFIN with a setup token (stored in Keychain)"
                   ).set_defaults(func=cmd_simplefin)
    fin.add_parser("simplefin-accounts", help="list SimpleFIN account ids to map").set_defaults(func=cmd_simplefin)
    sy = fin.add_parser("sync", help="pull new bank transactions from SimpleFIN")
    sy.add_argument("--balances-only", action="store_true", help="only today's balances (least information)")
    sy.add_argument("--days", type=int, help="look back this many days (max 90)")
    sy.add_argument("--dry-run", action="store_true")
    sy.set_defaults(func=cmd_simplefin)

    m = sub.add_parser("mcp", help="run an MCP server (stdio by default)")
    m.add_argument("server", choices=["finance", "splitwise", "health", "documents", "lifestyle", "gateway", "memory"])
    m.add_argument("--http", metavar="127.0.0.1:PORT", help="serve Streamable HTTP on localhost instead of stdio")
    m.set_defaults(func=cmd_mcp)

    b = sub.add_parser("broker").add_subparsers(dest="sub", required=True)
    b.add_parser("serve", help="run the approval page").set_defaults(func=cmd_serve)
    b.add_parser("set-key", help="store the Splitwise API key in Keychain").set_defaults(func=cmd_set_key)
    t = b.add_parser("setup-totp", help="create the approval one-time-code secret")
    t.add_argument("--force", action="store_true")
    t.set_defaults(func=cmd_setup_totp)
    b.add_parser("sync-friends", help="cache Splitwise friend ids").set_defaults(func=cmd_sync_friends)
    a = b.add_parser("alias", help="give a friend a short alias")
    a.add_argument("friend_id", type=int)
    a.add_argument("alias")
    a.set_defaults(func=cmd_alias)

    sp = sub.add_parser("splits", help="splits kept on this Mac; add one lump per friend to Splitwise yourself")
    sps = sp.add_subparsers(dest="sub", required=True)
    x = sps.add_parser("add-friend", help="someone you split with")
    x.add_argument("name")
    x.set_defaults(func=cmd_splits)
    sps.add_parser("friends", help="list the people you split with").set_defaults(func=cmd_splits)
    x = sps.add_parser("add", help="record a split of one transaction (from `lares finance` / chat)")
    x.add_argument("txn_id")
    x.add_argument("friend")
    x.add_argument("--mode", default="equal", choices=["equal", "friend_owes_all", "custom"])
    x.add_argument("--share", help="for --mode custom: what the friend owes, e.g. 30.00")
    x.set_defaults(func=cmd_splits)
    sps.add_parser("list", help="unsettled totals per friend, ready to add to Splitwise").set_defaults(func=cmd_splits)
    x = sps.add_parser("import-splitwise", help="read a Splitwise 'Export as spreadsheet' CSV (on this Mac)")
    x.add_argument("file")
    x.add_argument("--me", default="", help="your name as Splitwise shows it (or set [splitwise] my_name)")
    x.add_argument("--name", help="label for a group export")
    x.set_defaults(func=cmd_splits)
    ix = sub.add_parser("index", help="meaning-based search index (local embeddings)")
    ixs = ix.add_subparsers(dest="sub", required=True)
    ixr = ixs.add_parser("rebuild", help="update the index (only changed text is re-embedded)")
    ixr.add_argument("--source", action="append", choices=list(SEMANTIC_SOURCES))
    ixr.set_defaults(func=cmd_index)
    ixs.add_parser("status", help="when the index was built and what's in it").set_defaults(func=cmd_index)
    ixq = ixs.add_parser("search", help="search by meaning")
    ixq.add_argument("query", nargs="+")
    ixq.add_argument("--source", action="append", choices=list(SEMANTIC_SOURCES))
    ixq.add_argument("--limit", type=int, default=8)
    ixq.set_defaults(func=cmd_index)

    pp = sub.add_parser("paperless", help="everyday documents in Paperless-ngx on this Mac (read-only)")
    pp.add_argument("sub", choices=["set-token", "check"])
    pp.set_defaults(func=cmd_paperless)

    ob = sub.add_parser("obsidian", help="your Obsidian vault (read-only)")
    obs = ob.add_subparsers(dest="sub", required=True)
    obs.add_parser("check", help="how many notes Lares can read").set_defaults(func=cmd_obsidian)
    obq = obs.add_parser("search", help="keyword search over notes")
    obq.add_argument("query", nargs="+")
    obq.add_argument("--limit", type=int, default=8)
    obq.add_argument("--private", action="store_true", help="include journal folders and private tags")
    obq.set_defaults(func=cmd_obsidian)

    wk = sub.add_parser("wiki", help="second brain: a linked wiki in Obsidian, compiled by your local model")
    wk.add_argument("sub", choices=["init", "compile", "check", "merge", "unmerge", "apart"])
    wk.add_argument("names", nargs="*", help="init: the vault folder; merge/unmerge/apart: topic names")
    wk.add_argument("--into", help="merge: the topic to keep")
    wk.add_argument("--limit", type=int, default=25, help="compile: most sources to read this run")
    wk.set_defaults(func=cmd_wiki)

    ch = sub.add_parser("chat", help="Lares chat with local models (web page at /chat)")
    ch.add_argument("sub", choices=["serve", "models", "learn", "pin-models"])
    ch.add_argument("--now", action="store_true", help="learn: read chats even if they're still active")
    ch.set_defaults(func=cmd_chat)

    em = sub.add_parser("email", help="Gmail (or another IMAP account), read-only: bills, to-dos, replies, invites")
    em.add_argument("sub", choices=["set-password", "sync"])
    em.set_defaults(func=cmd_email)
    ca = sub.add_parser("calendar", help="Google Calendar, read-only, through its private .ics address")
    ca.add_argument("sub", choices=["add", "sync", "remove"])
    ca.set_defaults(func=cmd_calendar)
    sp = sub.add_parser("spotify", help="what's playing on Spotify, on Today (read live, never stored)")
    sp.add_argument("sub", choices=["connect", "status", "disconnect"])
    sp.set_defaults(func=cmd_spotify)
    rw = sub.add_parser("readwise", help="Readwise highlights copied to this Mac")
    rw.add_argument("sub", choices=["set-token", "check", "sync"])
    rw.set_defaults(func=cmd_readwise)

    ft = sub.add_parser("fitness", help="workouts from Hevy")
    ft.add_argument("sub", choices=["set-key", "sync"])
    ft.set_defaults(func=cmd_fitness)

    cr = sub.add_parser("care", help="your checkup and refill schedule (health/care.toml)")
    cr.add_argument("sub", choices=["list", "done"])
    cr.add_argument("name", nargs="?", default="", help="for done: the checkup or refill name")
    cr.add_argument("--refill", action="store_true", help="for done: record a refill rather than a visit")
    cr.add_argument("--date", help="for done: YYYY-MM-DD (default today)")
    cr.set_defaults(func=cmd_care)
    hl = sub.add_parser("health", help="labs, medicines and Apple Health data")
    hs = hl.add_subparsers(dest="sub", required=True)
    il = hs.add_parser("import-labs", help="import a lab report PDF, a lab CSV (see labs-template) or a FHIR JSON bundle")
    il.add_argument("file")
    il.add_argument("--date", help="collection date (YYYY-MM-DD) if the PDF doesn't show one")
    il.add_argument("--dry-run", action="store_true", help="show what a PDF would import without storing it")
    il.set_defaults(func=cmd_health)
    for name, text in (("labs-template", "print the lab CSV header"), ("flags", "list lab results to discuss"),
                       ("set-token", "create the Health Auto Export ingest token"),
                       ("receiver", "run the Health Auto Export receiver")):
        hs.add_parser(name, help=text).set_defaults(func=cmd_health)

    gp = sub.add_parser("gateway", help="cloud requests to Claude (redacted, owner-approved)")
    gs = gp.add_subparsers(dest="sub", required=True)
    gs.add_parser("set-key", help="store an Anthropic API key in the Keychain").set_defaults(func=cmd_gateway)
    gl = gs.add_parser("list", help="recent cloud requests")
    gl.add_argument("--limit", type=int, default=20)
    gl.add_argument("--show", action="store_true", help="print answers")
    gl.set_defaults(func=cmd_gateway)

    dbp = sub.add_parser("db", help="database encryption (SQLCipher)")
    dbs = dbp.add_subparsers(dest="sub", required=True)
    dbs.add_parser("status", help="which databases are encrypted").set_defaults(func=cmd_db)
    de = dbs.add_parser("encrypt", help="create the key (Keychain) and encrypt plaintext databases")
    de.add_argument("--yes", action="store_true")
    de.set_defaults(func=cmd_db)

    mp = sub.add_parser("memory", help="search what the assistant remembers (files in ~/LifeData/memory)")
    mp.add_argument("query", nargs="?")
    mp.add_argument("--limit", type=int, default=20)
    mp.set_defaults(func=cmd_memory)

    cp = sub.add_parser("capture", help="quick capture from iPhone Shortcuts")
    cs = cp.add_subparsers(dest="sub", required=True)
    cs.add_parser("set-token", help="create the token Shortcuts send").set_defaults(func=cmd_capture)
    ci = cs.add_parser("inbox", help="show captured notes")
    ci.add_argument("--days", type=int, default=14)
    ci.set_defaults(func=cmd_capture)

    from .documents.vault import T2_KINDS, T3_KINDS

    dc = sub.add_parser("docs", help="encrypted document vault")
    ds = dc.add_subparsers(dest="sub", required=True)
    ds.add_parser("init-key", help="create the vault encryption key").set_defaults(func=cmd_docs)
    da = ds.add_parser("add", help="encrypt a document into the vault")
    da.add_argument("file")
    da.add_argument("--kind", required=True, choices=[*T3_KINDS, *T2_KINDS])
    da.add_argument("--title")
    da.add_argument("--expires", help="YYYY-MM-DD, for documents without an MRZ")
    da.add_argument("--mrz", action="store_true", help="type the passport's machine-readable lines (hidden)")
    da.set_defaults(func=cmd_docs)
    ds.add_parser("list", help="list documents").set_defaults(func=cmd_docs)
    ds.add_parser("expiring", help="documents expiring within 6 months").set_defaults(func=cmd_docs)

    lf = sub.add_parser("life", help="packing, wellbeing check-ins, people, journal and hobbies")
    ls = lf.add_subparsers(dest="sub", required=True)
    pk = ls.add_parser("pack", help="packing list from your wardrobe and the destination's weather")
    pk.add_argument("destination", help="plain place name, e.g. 'Lisbon' or 'Kyoto, Japan'")
    pk.add_argument("start")
    pk.add_argument("end")
    pk.add_argument("--activity", action="append", choices=["business", "formal_dinner", "beach", "hike", "gym", "city"])
    pk.add_argument("--level", default="normal", choices=["normal", "lean", "ultralight"])
    pk.add_argument("--bag", choices=["checked", "carry_on", "personal_item"])
    wp = ls.add_parser("wardrobe-photos", help="propose wardrobe items from photos (local vision model)")
    wp.add_argument("photos", nargs="+", help="photo files or a folder")
    ls.add_parser("wardrobe-accept", help="add reviewed photo proposals to wardrobe.toml")
    tp = ls.add_parser("trips", help="trips found in your calendar (and prepare packing lists)")
    tp.add_argument("--days", type=int, default=30)
    tp.add_argument("--prepare", action="store_true", help="write packing lists for trips within lead_days")
    tp.add_argument("--notify", action="store_true")
    ls.add_parser("status", help="dating-burnout status and course correction")
    ls.add_parser("checkin", help="answer the weekly check-in in the terminal")
    lg = ls.add_parser("log", help="log contact with someone from relationships/people.toml")
    lg.add_argument("person")
    lg.add_argument("kind", choices=["call", "message", "coffee", "dinner", "date", "visit", "other"])
    lg.add_argument("--energy", type=int, choices=range(-2, 3))
    lg.add_argument("--day")
    jn = ls.add_parser("journal", help="append to today's journal")
    jn.add_argument("text")
    jn.add_argument("--mood", type=int, choices=range(1, 6))
    jn.add_argument("--energy", type=int, choices=range(1, 6))
    jn.add_argument("--tag", action="append")
    pr = ls.add_parser("practice", help="import a practice CSV, log a session, or show a summary")
    pr.add_argument("--hobby", default="guitar")
    pr.add_argument("--csv", help="practice export (e.g. from Andante)")
    pr.add_argument("--minutes", type=int)
    pr.add_argument("--focus")
    pr.add_argument("--quality", type=int, choices=range(1, 6))
    pr.add_argument("--bpm", type=int)
    for parser in (pk, *[ls.choices[n] for n in ("status", "checkin", "log", "journal", "practice")]):
        parser.set_defaults(func=cmd_life)

    jr = sub.add_parser("journal", help="Standard Notes journal sync and mood from your journal")
    jrs = jr.add_subparsers(dest="sub", required=True)
    jrs.add_parser("sn-login", help="sign in to your journal-only Standard Notes account")
    jrs.add_parser("sn-sync", help="sync journal entries with Standard Notes (only the journal tag)")
    jrs.add_parser("sn-status", help="whether you're signed in and what has synced")
    jrs.add_parser("sn-logout", help="forget the Standard Notes keys and session")
    rm = jrs.add_parser("read-moods", help="read mood from new journal entries with the local model")
    rm.add_argument("--limit", type=int, default=50)
    jrs.add_parser("mood", help="mood trend from your journal")
    for name in ("sn-login", "sn-sync", "sn-status", "sn-logout", "read-moods", "mood"):
        jrs.choices[name].set_defaults(func=cmd_journal)

    ini = sub.add_parser("init", help="create an empty data folder skeleton (never overwrites)")
    ini.add_argument("path", help="where to create it, e.g. ~/LifeData")
    ini.set_defaults(func=cmd_init)

    sv = sub.add_parser("services", help="run Lares as launchd background services")
    sv.add_argument("sub", choices=["install", "uninstall", "status"])
    sv.add_argument("--dry-run", action="store_true", help="write the plists but do not load them")
    sv.add_argument("--agents-dir", help=argparse.SUPPRESS)
    sv.set_defaults(func=cmd_services)

    nt = sub.add_parser("notify").add_subparsers(dest="sub", required=True)
    nt.add_parser("test", help="send a test notification").set_defaults(func=cmd_notify_test)

    rp = sub.add_parser("report").add_subparsers(dest="sub", required=True)
    w = rp.add_parser("weekly", help="write the weekly finance report")
    w.add_argument("--notify", action="store_true", help="send a fixed-wording 'report ready' notification")
    w.set_defaults(func=cmd_report_weekly)

    hb = sub.add_parser("heartbeat", help="content-free pings to Healthchecks, so a quiet Mac is noticed")
    hb.add_argument("sub", choices=["set-key", "ping", "test", "wrap"])
    hb.add_argument("job", nargs="?", default="job", help="wrap: the job's name")
    hb.add_argument("cmd", nargs=argparse.REMAINDER, help="wrap: -- then the command to run")
    hb.set_defaults(func=cmd_heartbeat)
    bk = sub.add_parser("backup", help="encrypted restic backups of the data folder")
    bk.add_argument("sub", choices=["set-password", "set-b2", "init", "run", "check", "snapshots", "restore-drill",
                                    "prune"])
    bk.add_argument("--repo", help="prune: only this repository")
    bk.set_defaults(func=cmd_backup)

    ib = sub.add_parser("inbox", help="file what's in the drop folders: statements, documents, clothes photos")
    ib.add_argument("sub", choices=["run"])
    ib.set_defaults(func=cmd_inbox)
    br = sub.add_parser("brief", help="write today's brief with the local model (Today shows it)")
    br.add_argument("--evening", action="store_true", help="the evening reflection instead")
    br.add_argument("--notify", action="store_true", help="send the fixed 'brief is ready' notice")
    br.add_argument("--date", help=argparse.SUPPRESS)
    br.set_defaults(func=cmd_brief)
    sc = sub.add_parser("selfcheck", help="restart stopped services; report missing secrets and other problems")
    sc.add_argument("--no-fix", action="store_true", help="only report")
    sc.add_argument("--agents-dir", help=argparse.SUPPRESS)
    sc.set_defaults(func=cmd_selfcheck)
    stp = sub.add_parser("status", help="services, data freshness, pending approvals, backups")
    stp.add_argument("--json", action="store_true")
    stp.add_argument("--agents-dir", help=argparse.SUPPRESS)
    stp.set_defaults(func=cmd_status)
    up = sub.add_parser("update", help="fast-forward to GitHub main, run tests, restart services (rolls back on failure)")
    up.add_argument("--yes", action="store_true", help="don't ask for confirmation")
    up.add_argument("--agents-dir", help=argparse.SUPPRESS)
    up.set_defaults(func=cmd_update)

    au = sub.add_parser("audit").add_subparsers(dest="sub", required=True)
    au.add_parser("verify", help="verify the audit hash chain").set_defaults(func=cmd_audit_verify)
    return p


def main(argv: list[str] | None = None) -> None:
    args = build_parser().parse_args(argv)
    from .config import ConfigError

    try:
        args.func(args)
    except ConfigError as exc:
        raise SystemExit(f"config error: {exc}") from exc


if __name__ == "__main__":
    main()
