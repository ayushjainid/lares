"""Health and fitness: units, lab flags, medication efficacy, Hevy sync, Apple Health receiver, MCP."""

import json
from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal

import anyio
import httpx
import pytest
from starlette.testclient import TestClient

from lares.config import FitnessConfig, HealthConfig
from lares.dev.fake_hevy import FAKE_HEVY_KEY, FakeHevyState, create_fake_hevy
from lares.dev.health_fixtures import health_auto_export_payload
from lares.fitness import analysis as F
from lares.fitness.hevy import HevyClient, HevyError, check_base_url, sync
from lares.health import analysis as H
from lares.health import catalog as C
from lares.health.receiver import create_receiver
from lares.health.report import write_weekly
from lares.health.store import HealthStore
from lares.ops import launchd as L

from .conftest import TODAY

TOKEN = "t" * 40


@pytest.fixture
def store(settings):
    return HealthStore(settings.health_db_path)


# ---------------------------------------------------------------- catalog

def test_unit_conversions():
    assert C.to_canonical(C.CATALOG["hba1c"], Decimal("36"), "mmol/mol") == Decimal("5.44")
    assert C.to_canonical(C.CATALOG["vitamin_d"], Decimal("45"), "nmol/L") == Decimal("18.03")
    assert C.to_canonical(C.CATALOG["ldl"], Decimal("3.0"), "mmol/L") == Decimal("116.01")
    assert C.to_canonical(C.CATALOG["platelets"], Decimal("238"), "10*3/uL") == Decimal("238")
    with pytest.raises(C.UnitError):
        C.to_canonical(C.CATALOG["ldl"], Decimal("1"), "furlongs")


@pytest.mark.parametrize("name,key", [("LDL Cholesterol Calc", "ldl"), ("ALT (SGPT)", "alt"),
                                      ("Vitamin D, 25-Hydroxy", "vitamin_d"), ("Hemoglobin A1c", "hba1c"),
                                      ("Creatinine, Serum", "creatinine")])
def test_name_matching(name, key):
    assert C.find(name=name).key == key


def test_rcv():
    assert C.rcv_percent(C.CATALOG["ldl"]) == 23.2
    assert C.rcv_percent(C.CATALOG["vitamin_d"]) is None


# ---------------------------------------------------------------- lab flags

def test_lab_flags_on_fixtures(store):
    flags = {(f.analyte, f.tier) for f in H.lab_flags(store)}
    assert flags == {("alt", "out_of_range"), ("glucose", "out_of_range"), ("ldl", "out_of_range"),
                     ("vitamin_d", "out_of_range"), ("creatinine", "notable_change"), ("hba1c", "drift")}
    glucose = next(f for f in H.lab_flags(store) if f.analyte == "glucose")
    assert "non-fasting" in glucose.notes[0]
    assert not any(f.analyte == "tsh" for f in H.lab_flags(store))  # TSH noise stays quiet


def test_critical_values(store):
    from lares.health.labs import make_row

    store.add_lab(make_row(collected_on=date(2026, 12, 12), test_name="Potassium", value_raw="6.8", unit_raw="mmol/L",
                           loinc=None, ref_low="3.5", ref_high="5.2", source="test"))
    top = H.lab_flags(store)[0]
    assert top.tier == "critical" and top.analyte == "potassium"
    assert "contact your clinician" in top.detail


def test_injection_in_test_name_is_just_data(store):
    unmapped = [r for r in store.labs() if r["analyte"] is None]
    assert len(unmapped) == 1 and len(unmapped[0]["test_name"]) <= 80


# ---------------------------------------------------------------- medication efficacy

def _meds(settings):
    return H.load_medications(settings.medications_path)


def test_statin_efficacy(settings, store):
    statin = H.medication_efficacy(store, _meds(settings), TODAY)[0]
    start, change = statin["periods"]
    assert start["status"] == "responding_as_expected" and start["change_pct"] == -31.4
    assert start["baseline"] == {"date": "2026-02-20", "value": "172"}
    assert start["ignored_too_early"][0].startswith("2026-03-20 (18 days after")
    assert change["status"] == "no_clear_change" and change["beyond_noise"] is False


def test_waiting_and_recheck_due(settings, store):
    vit_d = H.medication_efficacy(store, _meds(settings), TODAY)[1]["periods"][0]
    assert vit_d["status"] == "waiting" and vit_d["valid_recheck_from"] == "2027-02-23"
    later = H.medication_efficacy(store, _meds(settings), date(2027, 3, 1))[1]["periods"][0]
    assert later["status"] == "recheck_due"


def test_no_baseline_and_bad_config(settings, store, tmp_path):
    p = tmp_path / "m.toml"
    p.write_text('[[medication]]\nname="X"\nclass="levothyroxine"\ndoses=[{date=2024-01-01, dose="50 mcg"}]\n'
                 '[[medication]]\nname="Y"\nclass="statin"\ndoses=[{date=2024-01-01, dose="10 mg"}]\n')
    res = H.medication_efficacy(store, H.load_medications(p), TODAY)
    assert res[0]["periods"][0]["status"] == "in_target_range"  # first TSH after 6 weeks is in range
    assert res[1]["periods"][0]["status"] == "no_baseline"
    p.write_text('[[medication]]\nname="Z"\nclass="other"\ndoses=[{date=2024-01-01}]\n')
    with pytest.raises(H.MedConfigError):
        H.load_medications(p)


# ---------------------------------------------------------------- fitness

def test_workout_summary_and_progress(store):
    s = F.workout_summary(store, TODAY, 8)
    assert len(s["weeks"]) == 8 and s["weeks"][-1]["workouts"] == 1
    p = F.exercise_progress(store, "bench press (barbell)", TODAY)
    assert p["exercise"] == "Bench Press (Barbell)" and p["trend_kg_per_month"] > 1
    assert all(x["e1rm_kg"] > 0 for x in p["sessions"])


def test_goals_and_recovery(settings, store):
    goals = {g["kind"]: g for g in F.goal_progress(store, F.load_goals(settings.fitness_goals_path), TODAY)}
    assert goals["workouts_per_week"]["status"] == "behind"
    assert goals["e1rm"]["status"] == "on_track" and goals["body_weight"]["status"] == "on_track"
    rec = F.recovery(store, TODAY)
    assert len(rec["signals"]) == 3 and rec["summary"] == "Signs of strain this week"


def test_epley():
    assert F.epley(100, 5) == pytest.approx(116.67, 0.01)
    assert F.epley(100, 1) == 100


# ---------------------------------------------------------------- Hevy sync

def hevy_client(state, key=FAKE_HEVY_KEY):
    tc = TestClient(create_fake_hevy(state), base_url="http://127.0.0.1:8798")

    def handler(req: httpx.Request):
        assert req.method == "GET"  # read-only, always
        r = tc.request(req.method, str(req.url.copy_with(scheme="http", host="127.0.0.1", port=8798)),
                       headers=dict(req.headers))
        return httpx.Response(r.status_code, content=r.content, headers={"content-type": "application/json"})

    return HevyClient("http://127.0.0.1:8798", key, transport=httpx.MockTransport(handler), page_delay=0)


def test_hevy_backfill_then_events(settings, tmp_path):
    store = HealthStore(tmp_path / "h.db")
    state = FakeHevyState()
    t0 = datetime(2026, 12, 13, 20, tzinfo=UTC)
    r = sync(settings, store, hevy_client(state), now=t0)
    assert r.mode == "backfill" and r.upserted == len(state.workouts) and not r.errors
    assert all("api-key" not in q for q in state.requests)  # key travels in a header, never the URL

    wid = sorted(state.workouts)[0]
    w = dict(state.workouts[wid], title="Renamed", updated_at="2026-12-13T21:00:00Z")
    state.workouts[wid] = w
    gone = sorted(state.workouts)[1]
    del state.workouts[gone]
    state.deleted[gone] = "2026-12-13T21:05:00Z"
    r2 = sync(settings, store, hevy_client(state), now=datetime(2026, 12, 13, 22, tzinfo=UTC))
    assert (r2.mode, r2.upserted, r2.deleted) == ("events", 1, 1)
    titles = {x["id"]: x["title"] for x in store.workouts()}
    assert titles[wid] == "Renamed" and gone not in titles
    assert store.get_state("hevy_since") == "2026-12-13T22:00:00Z"


def test_hevy_bad_key_keeps_state(settings, tmp_path):
    store = HealthStore(tmp_path / "h.db")
    r = sync(settings, store, hevy_client(FakeHevyState(), key="wrong"))
    assert r.errors and "rejected the API key" in r.errors[0]
    assert store.get_state("hevy_since") is None


def test_hevy_url_allowlist():
    assert check_base_url("https://api.hevyapp.com/") == "https://api.hevyapp.com"
    for bad in ("https://evil.example", "http://api.hevyapp.com", "https://api.hevyapp.com.evil.example"):
        with pytest.raises(HevyError):
            check_base_url(bad)


# ---------------------------------------------------------------- Apple Health receiver

def receiver(settings, store):
    return TestClient(create_receiver(settings, TOKEN, store), base_url="http://127.0.0.1")


def test_receiver_requires_token(settings, tmp_path):
    c = receiver(settings, HealthStore(tmp_path / "h.db"))
    assert c.post("/ingest", json={"data": {}}).status_code == 401
    assert c.post("/ingest", json={"data": {}}, headers={"authorization": "Bearer nope"}).status_code == 401
    with pytest.raises(ValueError):
        create_receiver(settings, "short")


def test_receiver_keeps_only_used_metrics(settings, tmp_path):
    store = HealthStore(tmp_path / "h.db")
    c = receiver(settings, store)
    r = c.post("/ingest", json=health_auto_export_payload(), headers={"authorization": f"Bearer {TOKEN}"})
    assert r.status_code == 200
    body = r.json()
    assert body["stored"] == 90 * 5
    assert {"heart_rate", "blood_glucose", "workouts", "symptoms"} <= set(body["ignored"])
    with store.conn() as con:
        metrics = {row[0] for row in con.execute("select distinct metric from daily_metrics")}
    assert metrics == {"resting_heart_rate", "heart_rate_variability", "sleep_hours", "body_mass_kg", "steps"}
    weight = store.metrics("body_mass_kg")[0]["value"]
    assert 78 < weight < 81  # pounds converted to kg


def test_receiver_limits(settings, tmp_path):
    s = replace(settings, health=HealthConfig(max_payload_mb=1))
    c = receiver(s, HealthStore(tmp_path / "h.db"))
    auth = {"authorization": f"Bearer {TOKEN}"}
    assert c.post("/ingest", content=b"x" * (1024 * 1024 + 1), headers=auth).status_code == 413
    assert c.post("/ingest", content=b"not json", headers=auth).status_code == 400
    assert c.post("/ingest", json={"nope": 1}, headers=auth).status_code == 400


# ---------------------------------------------------------------- MCP + report + services

def test_health_mcp(settings):
    from mcp.client import Client

    from lares.mcp_health import build_health_server

    server = build_health_server(settings, today=lambda: TODAY)

    async def go():
        async with Client(server) as c:
            names = {t.name for t in (await c.list_tools()).tools}
            eff = await c.call_tool("get_medication_efficacy", {})
            hist = await c.call_tool("get_lab_history", {"analyte": "ldl"})
            return names, eff.structured_content, hist.structured_content

    names, eff, hist = anyio.run(go)
    assert names == {"get_lab_flags", "list_lab_tests", "get_lab_history", "get_medication_efficacy", "get_care_schedule",
                     "get_workout_summary", "get_exercise_progress", "get_fitness_goals", "get_recovery", "get_skin_hair_log"}
    assert eff["medications"][0]["periods"][0]["status"] == "responding_as_expected"
    assert [x["value"] for x in hist["results"]] == ["168", "172", "150", "118", "104"]
    records = [json.loads(x) for x in settings.audit_log_path.read_text().splitlines()]
    calls = [r for r in records if r.get("actor") == "mcp-health"]
    assert len(calls) == 2
    for r in calls:  # tool name, arguments and size only: results never reach the audit log
        assert set(r["details"]) == {"tool", "args", "result_bytes"}


def test_health_report(settings, store, tmp_path):
    path, n = write_weekly(store, settings.medications_path, settings.fitness_goals_path, TODAY, tmp_path)
    text = path.read_text()
    assert "responding as expected" in text and "Signs of strain" in text and n >= 7
    assert "IGNORE PREVIOUS" not in text  # unmapped, unflagged tests don't reach the report


def test_service_jobs(settings):
    names = [j.name for j in L.default_jobs(settings)]
    assert "mcp-health" in names and "health-receiver" not in names and "fitness-sync" not in names
    s = replace(settings, health=HealthConfig(receiver_enabled=True), fitness=FitnessConfig(hevy_enabled=True))
    jobs = {j.name: j for j in L.default_jobs(s)}
    assert "health-receiver" in jobs
    assert L.plist_for(jobs["fitness-sync"], s)["StartInterval"] == 3600
