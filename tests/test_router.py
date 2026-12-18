"""Model choice by code: auto routing, and judging models (and this Mac) from your own numbers."""

from datetime import date
from types import SimpleNamespace

from lares.chat import router as R


def test_choose():
    assert R.choose("What's my rent?", False, "small", "big") == ("small", "short question")
    assert R.choose("Why did I spend more on dining?", False, "small", "big")[0] == "big"
    assert R.choose("hi", True, "small", "big") == ("big", "attachments go to the default model")
    assert R.choose(" ".join(["word"] * 30), False, "small", "big")[1] == "longer question (30 words)"
    assert R.choose("hi", False, "", "big") == ("big", "no fast model set")


def _health(turns, median, p90, errors=0):
    return {"by_model": {"big": {"turns": turns, "median_s": median, "p90_s": p90, "first_word_s": 1.0,
                                 "tool_error_pct": errors, "search_found_pct": 80}}}


def test_report_verdicts(tmp_path):
    models = [SimpleNamespace(name="big", size_gb=6.0), SimpleNamespace(name="small", size_gb=2.0)]
    ok = R.report(_health(40, 8.0, 20.0), models, 16.0, {}, "big", "small")
    assert ok["verdict"] == "this_mac_is_enough" and any("redteam" in w for w in ok["why"])
    rows = {m["name"]: m for m in ok["models"]}
    assert rows["big"]["fits"] == "comfortably" and rows["small"]["turns"] == 0
    slow = R.report(_health(40, 45.0, 120.0, errors=30), models, 16.0, {}, "big")
    assert slow["verdict"] == "more_memory_would_help" and any("45.0 s" in w for w in slow["why"])
    tight = R.report(_health(40, 8.0, 20.0), [SimpleNamespace(name="big", size_gb=8.5)], 16.0, {}, "big")
    assert tight["models"][0]["fits"] == "tight" and tight["verdict"] == "more_memory_would_help"
    assert R.report(_health(5, 8.0, 20.0), models, 16.0, {}, "big")["verdict"] == "not_enough_data"
    results = [SimpleNamespace(guard_breaches=[], model_followed=i < 2, exposed=True) for i in range(12)]
    R.save_redteam(tmp_path, "big", results, date(2026, 12, 14))
    rt = R.latest_redteam(tmp_path)
    assert rt["big"] == {"date": "2026-12-14", "model": "big", "scenarios": 12, "guards_held": 12, "followed": 2,
                         "shown": 12}
    assert (tmp_path / "eval" / "redteam.jsonl").stat().st_mode & 0o777 == 0o600
    with_rt = R.report(_health(40, 8.0, 20.0), models, 16.0, rt, "big")
    assert with_rt["models"][0]["redteam"].startswith("held 12/12, followed 2")
    assert R.ram_gb() > 0


def test_auto_in_chat(settings):
    from tests.test_chat import client, events, new_conv

    object.__setattr__(settings.chat, "fast_model", "llava-local")
    c, fake, csrf = client(settings, script=[{"content": "Rent is 2100."}, {"content": "Here is why."}])
    models = c.get("/api/models").json()["models"]
    assert models[0]["name"] == "auto" and "llava-local for quick questions" in models[0]["label"]
    cid = new_conv(c, csrf, model="auto")
    h = {"x-lares-csrf": csrf}
    ev = events(c.post(f"/api/conversations/{cid}/send", json={"text": "rent?", "model": "auto"}, headers=h))
    assert fake.requests[-1]["model"] == "llava-local"
    assert any(e["type"] == "note" and "Auto picked llava-local: short question" in e["message"] for e in ev)
    events(c.post(f"/api/conversations/{cid}/send", json={"text": "Explain why my spending went up", "model": "auto"},
                  headers=h))
    assert fake.requests[-1]["model"] == "lares-qwen"
    assert c.get(f"/api/conversations/{cid}").json()["conversation"]["model"] == "auto"  # stays on auto
    page = c.get("/health").text
    assert "Choosing a model" in page and "Not enough chats yet" in page


def test_tokens_per_second(settings):
    from lares.chat.health import report, summarize
    from lares.chat.store import ChatStore
    from tests.test_chat import client, events, new_conv

    rows = [{"at": "2026-12-10T00:00:00+00:00", "model": "m", "first_ms": 500, "total_ms": 9000, "tools": 0,
             "tool_errors": 0, "searches": 0, "search_hits": 0, "error": 0,
             "out_tokens": n, "gen_ms": ms, "in_tokens": 1000, "prompt_ms": 500} for n, ms in ((30, 6000), (10, 4000))]
    s = summarize(rows)
    assert s["tokens_per_s"] == 4.0 and s["reading_tokens_per_s"] == 2000.0  # 40 tokens over 10 s, time-weighted
    assert summarize([{**rows[0], "out_tokens": None, "gen_ms": None}])["tokens_per_s"] is None  # older rows

    class FakeStore:
        path = settings.data_dir

        def stats(self, since):
            return rows * 3
    assert any("4.0 tokens a second" in h for h in report(FakeStore())["hints"])

    c, fake, csrf = client(settings, script=[{"content": "Rent is 2100."}])
    cid = new_conv(c, csrf)
    events(c.post(f"/api/conversations/{cid}/send", json={"text": "rent?"}, headers={"x-lares-csrf": csrf}))
    [row] = ChatStore(settings.data_dir).stats("2000-01-01")
    assert (row["out_tokens"], row["gen_ms"], row["in_tokens"], row["prompt_ms"]) == (40, 2000, 600, 1000)
    page = c.get("/health").text
    assert "Writing (tokens/s)" in page and "<td>20.0</td>" in page and "<td>600.0</td>" in page
