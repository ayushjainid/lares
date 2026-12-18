"""`lares status` checks on the local model setup, against a scripted Ollama (no real model)."""

from lares.ops import model_checks as M

DIGEST = "65a395047da0" + "0" * 52


def fake(version="0.40.22", runner="mlx", ctx=16384, digest=DIGEST, loaded=True, fail=False):
    def fetch(method, path, body=None):
        if fail:
            raise OSError("down")
        if path == "/api/version":
            return {"version": version}
        if path == "/api/ps":
            return {"models": [{"name": "lares-qwen:latest", "runner": runner, "context_length": ctx}] if loaded else []}
        if path == "/api/tags":
            return {"models": [{"name": "lares-qwen:latest", "digest": digest}]}
        raise AssertionError(path)
    return fetch


def levels(checks):
    return {c.name: c.level for c in checks}


def test_healthy_setup(settings):
    M.pin(settings, fake())
    got = levels(M.checks(settings, fake(), apple_silicon=True))
    assert got == {"ollama_version": "ok", "model_engine": "ok", "model_pins": "ok"}


def test_old_ollama_wrong_engine_big_context_and_changed_model(settings):
    assert levels(M.checks(settings, fake(version="0.17.0"), True))["ollama_version"] == "alert"
    assert levels(M.checks(settings, fake(version="0.17.1"), True))["ollama_version"] == "ok"
    assert levels(M.checks(settings, fake(runner="llama.cpp"), True))["model_engine"] == "warn"
    assert levels(M.checks(settings, fake(runner="llama.cpp"), False))["model_engine"] == "ok"
    assert levels(M.checks(settings, fake(ctx=262144), True))["model_engine"] == "warn"
    assert levels(M.checks(settings, fake(loaded=False), True))["model_engine"] == "off"
    assert levels(M.checks(settings, fake(), True))["model_pins"] == "off"  # never pinned
    M.pin(settings, fake())
    changed = M.checks(settings, fake(digest="f" * 64), True)
    assert levels(changed)["model_pins"] == "warn" and "lares dev golden" in changed[-1].detail


def test_ollama_down_is_one_warning(settings):
    got = M.checks(settings, fake(fail=True), True)
    assert [c.level for c in got] == ["warn"]


def test_status_only_asks_ollama_when_given_a_fetcher(settings):
    from datetime import date

    from lares.ops.status import collect

    assert not {"ollama_version", "model_engine"} & {c.name for c in collect(settings, date(2026, 12, 15)).checks}
    names = {c.name for c in collect(settings, date(2026, 12, 15), ollama=fake()).checks}
    assert {"ollama_version", "model_engine", "model_pins"} <= names


def test_pins_store_digests_only(settings):
    pins = M.pin(settings, fake())
    assert pins == {"lares-qwen": DIGEST}
    p = settings.data_dir / "eval" / "model_digests.json"
    assert oct(p.stat().st_mode & 0o777) == "0o600"
