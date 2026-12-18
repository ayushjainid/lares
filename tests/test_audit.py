import json

from lares.audit import AuditLog


def test_chain_verifies_and_detects_tampering(tmp_path):
    log = AuditLog(tmp_path / "audit.jsonl")
    for i in range(5):
        log.append("test", "event", n=i, amount="12.50")
    assert log.verify().ok and log.verify().records == 5

    lines = log.path.read_text().splitlines()
    rec = json.loads(lines[2])
    rec["details"]["amount"] = "1250.00"
    lines[2] = json.dumps(rec)
    log.path.write_text("\n".join(lines) + "\n")
    r = log.verify()
    assert not r.ok and "line 3" in r.error


def test_deleting_a_line_breaks_the_chain(tmp_path):
    log = AuditLog(tmp_path / "audit.jsonl")
    for i in range(3):
        log.append("test", "event", n=i)
    lines = log.path.read_text().splitlines()
    log.path.write_text("\n".join([lines[0], lines[2]]) + "\n")
    assert not log.verify().ok
