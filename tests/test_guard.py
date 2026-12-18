"""The git guard blocks personal data and secrets, and the repository itself passes it."""

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GUARD = ROOT / "scripts" / "guard_sensitive.py"

# All values below are synthetic. Several are split so this file itself passes the guard.
BAD_LINES = {
    "assigned-secret": 'api_key = "' + "Zx81kQ0pLmN3vB7tR2wYcD4e" + '"',
    "github-token": "gh" + "p_" + "a" * 36,
    "anthropic-key": "sk-" + "ant-" + "b" * 30,
    "private-key": "-----BEGIN " + "OPENSSH PRIVATE KEY-----",
    "email-address": "reach me at someone" + "@gmail.com",
    "card-number": "card " + "4111 1111 1111 1111",  # guard:allow (public test card number)
    "ssn": "ssn " + "123-45-" + "6789",
    "passport-mrz": "P<" + "USADOE<<JANE<<<<<<<<<<",
    "home-path": "/Users/" + "realname/LifeData/x",
}


def run(*args, cwd=ROOT):
    return subprocess.run([sys.executable, str(GUARD), *args], cwd=cwd, capture_output=True, text=True)


def test_each_rule_fires(tmp_path):
    for rule, line in BAD_LINES.items():
        f = tmp_path / "notes.txt"
        f.write_text(line + "\n")
        r = run(str(f))
        assert r.returncode == 1 and f"[{rule}]" in r.stderr, (rule, r.stderr)


def test_blocked_paths(tmp_path):
    for rel in ("LifeData/finance/main.beancount", "statement.csv", "broker.db", ".env", "lab.pdf"):
        f = tmp_path / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("x")
        r = run(rel, cwd=tmp_path)
        assert r.returncode == 1, rel


def test_findings_do_not_echo_whole_secrets(tmp_path):
    f = tmp_path / "notes.txt"
    f.write_text(BAD_LINES["github-token"] + "\n")
    assert BAD_LINES["github-token"] not in run(str(f)).stderr


def test_pdf_xref_rows_are_not_cards_but_cards_in_pdfs_are(tmp_path):
    f = tmp_path / "fixtures" / "x.pdf"
    f.parent.mkdir()
    f.write_text("xref\n0 2\n0000000000 65535 f \n0000000009 00000 n \n")
    assert run(str(f.relative_to(tmp_path)), cwd=tmp_path).returncode == 0
    f.write_text("(card " + "4111 1111 1111 1111) Tj\n")  # guard:allow (public test card)
    assert run(str(f.relative_to(tmp_path)), cwd=tmp_path).returncode == 1


def test_allowed_dev_values_and_marker(tmp_path):
    f = tmp_path / "ok.txt"
    f.write_text("seed JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP\nkey dev-fake-key\nmail a@example.com\n"
                 "synthetic 4111111111111111  # guard:allow\n")
    assert run(str(f)).returncode == 0


def test_repository_is_clean():
    files = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True).stdout.split(b"\0")
    paths = [p.decode() for p in files if p and (ROOT / p.decode()).exists()]
    r = run(*paths)
    assert r.returncode == 0, r.stderr
