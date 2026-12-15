import json
import sqlite3

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.factsales_subject import router
from config.settings import get_settings


TOKEN = "unit-test-token"


@pytest.fixture(autouse=True)
def _clear_settings_cache(monkeypatch):
    for name in (
        "FACTSALES_HUNT_INTERNAL_TOKEN",
        "HUNTS_DIR",
        "EMAIL_DB_PATH",
    ):
        monkeypatch.delenv(name, raising=False)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture
def client():
    app = FastAPI()
    app.include_router(router)
    return TestClient(app)


def _write_hunt(hunts_dir, hunt_id, lead):
    hunts_dir.mkdir(parents=True, exist_ok=True)
    (hunts_dir / f"{hunt_id}.json").write_text(
        json.dumps({
            "hunt_id": hunt_id,
            "status": "completed",
            "completed_at": "2026-10-28T13:10:49.954134+00:00",
            "result": {"leads": [lead]},
        }),
        encoding="utf-8",
    )


def _write_email_db(path, sequences=(), suppressions=()):
    conn = sqlite3.connect(str(path))
    conn.execute(
        "create table lead_email_sequences (id integer primary key, hunt_id text,"
        " lead_email text, status text)"
    )
    conn.execute(
        "create table email_suppressions (id integer primary key, email text,"
        " reason text, source text)"
    )
    conn.executemany(
        "insert into lead_email_sequences (id, hunt_id, lead_email, status) values (?,?,?,?)",
        sequences,
    )
    conn.executemany(
        "insert into email_suppressions (id, email, reason, source) values (?,?,?,?)",
        suppressions,
    )
    conn.commit()
    conn.close()


def test_missing_token_is_rejected(client, tmp_path, monkeypatch):
    monkeypatch.setenv("FACTSALES_HUNT_INTERNAL_TOKEN", TOKEN)
    monkeypatch.setenv("HUNTS_DIR", str(tmp_path / "hunts"))
    get_settings.cache_clear()
    resp = client.get("/api/v1/factsales/subject", params={"email": "buyer@example.factory"})
    assert resp.status_code == 401


def test_token_not_configured_is_503(client, tmp_path, monkeypatch):
    monkeypatch.setenv("FACTSALES_HUNT_INTERNAL_TOKEN", "")
    monkeypatch.setenv("HUNTS_DIR", str(tmp_path / "hunts"))
    get_settings.cache_clear()
    resp = client.get(
        "/api/v1/factsales/subject",
        params={"email": "buyer@example.factory"},
        headers={"X-Internal-Token": "anything"},
    )
    assert resp.status_code == 503


def test_subject_key_is_required(client, tmp_path, monkeypatch):
    monkeypatch.setenv("FACTSALES_HUNT_INTERNAL_TOKEN", TOKEN)
    monkeypatch.setenv("HUNTS_DIR", str(tmp_path / "hunts"))
    get_settings.cache_clear()
    resp = client.get("/api/v1/factsales/subject", headers={"X-Internal-Token": TOKEN})
    assert resp.status_code == 400


def test_absent_subject_reports_not_present(client, tmp_path, monkeypatch):
    hunts_dir = tmp_path / "hunts"
    _write_hunt(hunts_dir, "hunt-1", {
        "company_name": "Example Factory",
        "emails": ["someone-else@example.factory"],
    })
    monkeypatch.setenv("FACTSALES_HUNT_INTERNAL_TOKEN", TOKEN)
    monkeypatch.setenv("HUNTS_DIR", str(hunts_dir))
    monkeypatch.setenv("EMAIL_DB_PATH", str(tmp_path / "missing.db"))
    get_settings.cache_clear()
    resp = client.get(
        "/api/v1/factsales/subject",
        params={"email": "buyer@example.factory"},
        headers={"X-Internal-Token": TOKEN},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["present"] is False
    assert data["suppressed"] is False
    assert data["matches"] == []
    assert data["scanned"]["hunt_files"] == 1
    assert "note" in data


def test_hunt_lead_hit_is_present_without_pii(client, tmp_path, monkeypatch):
    hunts_dir = tmp_path / "hunts"
    _write_hunt(hunts_dir, "hunt-42", {
        "company_name": "Example Factory",
        "emails": ["Buyer@Example.Factory"],
        "decision_makers": [{"name": "Jane", "email": "jane@example.factory"}],
    })
    monkeypatch.setenv("FACTSALES_HUNT_INTERNAL_TOKEN", TOKEN)
    monkeypatch.setenv("HUNTS_DIR", str(hunts_dir))
    monkeypatch.setenv("EMAIL_DB_PATH", str(tmp_path / "missing.db"))
    get_settings.cache_clear()
    resp = client.get(
        "/api/v1/factsales/subject",
        params={"email": "buyer@example.factory"},
        headers={"X-Internal-Token": TOKEN},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["present"] is True
    assert data["matches"][0]["kind"] == "hunt_lead"
    assert data["matches"][0]["hunt_id"] == "hunt-42"
    # 零 PII：主体键本身不出现在回执里
    assert "buyer@example.factory" not in resp.text.lower()
    assert len(data["subject_fingerprint"]) == 16


def test_phone_hit_is_present(client, tmp_path, monkeypatch):
    hunts_dir = tmp_path / "hunts"
    _write_hunt(hunts_dir, "hunt-7", {
        "company_name": "Example Factory",
        "phone_numbers": ["+52 642 147 7497"],
    })
    monkeypatch.setenv("FACTSALES_HUNT_INTERNAL_TOKEN", TOKEN)
    monkeypatch.setenv("HUNTS_DIR", str(hunts_dir))
    monkeypatch.setenv("EMAIL_DB_PATH", str(tmp_path / "missing.db"))
    get_settings.cache_clear()
    resp = client.get(
        "/api/v1/factsales/subject",
        params={"phone": "+52 642 147 7497"},
        headers={"X-Internal-Token": TOKEN},
    )
    assert resp.status_code == 200
    assert resp.json()["present"] is True


def test_suppression_and_sequence_are_reported(client, tmp_path, monkeypatch):
    hunts_dir = tmp_path / "hunts"
    hunts_dir.mkdir(parents=True, exist_ok=True)
    db_path = tmp_path / "email_automation.db"
    _write_email_db(
        db_path,
        sequences=[(1, "hunt-9", "buyer@example.factory", "active")],
        suppressions=[(7, "buyer@example.factory", "asked to stop", "reply")],
    )
    monkeypatch.setenv("FACTSALES_HUNT_INTERNAL_TOKEN", TOKEN)
    monkeypatch.setenv("HUNTS_DIR", str(hunts_dir))
    monkeypatch.setenv("EMAIL_DB_PATH", str(db_path))
    get_settings.cache_clear()
    resp = client.get(
        "/api/v1/factsales/subject",
        params={"email": "buyer@example.factory"},
        headers={"X-Internal-Token": TOKEN},
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["present"] is True
    assert data["suppressed"] is True
    assert data["contacted"] is True
    kinds = {item["kind"] for item in data["matches"]}
    assert kinds == {"lead_sequence", "suppression"}
    assert "buyer@example.factory" not in resp.text.lower()


def test_bad_hunt_file_does_not_break_the_lookup(client, tmp_path, monkeypatch):
    hunts_dir = tmp_path / "hunts"
    hunts_dir.mkdir(parents=True, exist_ok=True)
    (hunts_dir / "broken.json").write_text("{not json", encoding="utf-8")
    monkeypatch.setenv("FACTSALES_HUNT_INTERNAL_TOKEN", TOKEN)
    monkeypatch.setenv("HUNTS_DIR", str(hunts_dir))
    monkeypatch.setenv("EMAIL_DB_PATH", str(tmp_path / "missing.db"))
    get_settings.cache_clear()
    resp = client.get(
        "/api/v1/factsales/subject",
        params={"email": "buyer@example.factory"},
        headers={"X-Internal-Token": TOKEN},
    )
    assert resp.status_code == 200
    assert resp.json()["present"] is False
