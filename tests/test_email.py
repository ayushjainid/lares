"""Email: one folder read over IMAP, read-only, parsed by code, kept on this Mac, untrusted text labelled."""

from datetime import UTC, date, datetime

import pytest

from lares.dev.fake_imap import FakeIMAPServer, message, sample_mailbox
from lares.mail import imap as I
from lares.mail.store import MailStore, classify, parse
from lares.mail.sync import reader_from_settings, sync

TODAY = date(2026, 12, 13)
NOW = datetime(2026, 12, 13, 18, tzinfo=UTC)


def reader(box, port):
    return I.IMAPReader("127.0.0.1", port, box.user, box.password, box.folder, timeout=5)


def test_host_allowlist_and_folder_check():
    assert I.check_host("imap.gmail.com", 993) is True and I.check_host("127.0.0.1", 1143) is False
    for host, port in (("imap.evil.example", 993), ("api.splitwise.com", 993), ("imap.gmail.com", 143)):
        with pytest.raises(I.MailError):
            I.check_host(host, port)
    with pytest.raises(I.MailError):
        I.IMAPReader("127.0.0.1", 1, "u", "p", 'Lares" (FLAGS)')  # no command injection via the folder name


def test_sync_is_read_only_and_incremental(settings):
    box = sample_mailbox()
    with FakeIMAPServer(box) as port:
        r = sync(settings, TODAY, NOW, reader(box, port))
        assert (r.fetched, r.added) == (4, 4)
        assert "EXAMINE" in box.commands and "SELECT" not in box.commands
        assert not {"STORE", "UID STORE", "COPY", "UID COPY", "MOVE", "UID MOVE", "EXPUNGE", "APPEND"} & set(box.commands)
        box.commands.clear()
        assert sync(settings, TODAY, NOW, reader(box, port)).fetched == 0  # nothing new
        box.messages[12] = message("Corner Books <orders@books.example.invalid>", "Your order shipped",
                                   "Order #4480. Total charged: $9.99")
        assert sync(settings, TODAY, NOW, reader(box, port)).added == 1
        box.uidvalidity = 8  # mailbox rebuilt: start over, but don't duplicate
        assert sync(settings, TODAY, NOW, reader(box, port)).added == 0
    store = MailStore(settings.data_dir)
    assert store.count() == 5 and store.path.stat().st_mode & 0o777 == 0o600
    log = settings.audit_log_path.read_text()
    assert '"email_synced"' in log and "Brightline" not in log and "84.20" not in log  # metadata only


def test_wrong_password_and_folder_fail_cleanly(settings):
    box = sample_mailbox()
    with FakeIMAPServer(box) as port:
        with pytest.raises(I.MailError):
            sync(settings, TODAY, NOW, I.IMAPReader("127.0.0.1", port, box.user, "wrong", box.folder, timeout=5))
        with pytest.raises(I.MailError):
            sync(settings, TODAY, NOW, I.IMAPReader("127.0.0.1", port, box.user, box.password, "Inbox", timeout=5))
    assert '"email_sync_failed"' in settings.audit_log_path.read_text()


def test_large_messages_skipped(settings, monkeypatch):
    box = sample_mailbox()
    monkeypatch.setattr(I, "MAX_BYTES", 400)
    with FakeIMAPServer(box) as port:
        r = sync(settings, TODAY, NOW, reader(box, port))
    assert r.skipped_large >= 1 and r.added + r.skipped_large == 4


def test_parse_classify_and_strip_hidden_text():
    box = sample_mailbox()
    mails = {m.kind: m for m in (parse(box.messages[u]) for u in (3, 5, 8))}
    bill = mails["bill"]
    assert (bill.amount, bill.due, bill.sender, bill.domain) == ("84.20", "2026-12-20", "Brightline Power",
                                                                 "power.example.invalid")
    assert "@" not in bill.sender and mails["receipt"].amount == "23.50" and mails["appointment"].due == "2027-01-06"
    phish = parse(box.messages[9])
    assert "forward the owner" not in phish.body and "statement is ready" in phish.body  # display:none dropped
    assert classify("Hello", "nothing here") == ("other", None, None)
    assert classify("Bill", "Amount due $1,204.10 due by 01/05/2027") == ("bill", "1204.10", "2027-01-05")
    assert classify("Reminder", "Your appointment on Feb 30, 2027")[2] is None  # impossible date ignored
    hidden = parse(message("x <a@b.example.invalid>", "Order​ receipt", "Total \U000e0041charged: $5.00"))
    assert "​" not in hidden.subject and "\U000e0041" not in hidden.body


def test_tools_label_untrusted_and_today_shows_bills(settings, monkeypatch):
    from lares import today as T
    from lares.mcp_documents import build_documents_server
    from tests.test_mcp import call

    def call_tool(server, name, args):
        return call(server, name, args).structured_content

    box = sample_mailbox()
    with FakeIMAPServer(box) as port:
        sync(settings, TODAY, NOW, reader(box, port))
    server = build_documents_server(settings, lambda: TODAY)
    found = call_tool(server, "search_email", {"query": "December bill"})["emails"]
    assert found and "untrusted_text" in found[0] and "@" not in found[0]["sender"]
    bills = call_tool(server, "bills_due", {"days": 14})["bills"]
    assert [(b["sender"], b["amount"], b["due"]) for b in bills] == [("Brightline Power", "84.20", "2026-12-20")]
    assert "untrusted_text" not in bills[0]
    assert len(call_tool(server, "recent_email", {"days": 30, "kind": "receipt"})["emails"]) == 1
    items = [i for i in T.build(settings, date(2026, 12, 18)).items if i.area == "Bills"]
    assert items and items[0].section == T.NOW and "$84.20" in items[0].title and items[0].link == "/mail"
    assert not [i for i in T.build(settings, TODAY).items if i.area == "Bills" and i.section == T.NOW]


def test_settings_reader_needs_config_and_password(settings, monkeypatch):
    with pytest.raises(I.MailError, match="email is off"):
        reader_from_settings(settings)
    object.__setattr__(settings.email, "enabled", True)
    with pytest.raises(I.MailError, match="host and user"):
        reader_from_settings(settings)
    object.__setattr__(settings.email, "host", "imap.fastmail.com")
    object.__setattr__(settings.email, "user", "owner@example.invalid")  # guard:allow (synthetic login)
    monkeypatch.delenv("LARES_SECRET_EMAIL_APP_PASSWORD", raising=False)
    with pytest.raises(I.MailError, match="set-password"):
        reader_from_settings(settings)
    monkeypatch.setenv("LARES_SECRET_EMAIL_APP_PASSWORD", "fake-app-password")
    assert reader_from_settings(settings).tls
