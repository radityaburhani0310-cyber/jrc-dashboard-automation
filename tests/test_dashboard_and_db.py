"""Tests for SQLite idempotency, agent state, and FastAPI dashboard endpoints."""

from fastapi.testclient import TestClient

from app.agents.ojs_helpers import should_promote_stage
from app.agents.peer_review_pull_agent import infer_review_status
from app.core.config import Settings
from app.core.ojs_session import BOT_CHALLENGE_MARKERS, OJSSessionManager
from app.main import create_app


def _make_test_app(tmp_path):
    settings = Settings(
        data_dir=tmp_path,
        sqlite_db_path=tmp_path / "test.db",
        storage_state_path=tmp_path / "storage_state.json",
        screenshots_dir=tmp_path / "screenshots",
        default_dry_run=True,
    )
    return create_app(custom_settings=settings)


def test_database_idempotency_flags(tmp_path):
    app = _make_test_app(tmp_path)
    db = app.state.db

    state = db.get_article_state("24999")
    assert not state.editor_assigned
    assert not state.decision_sent
    assert not state.reviewers_assigned

    db.upsert_article_state("24999", editor_assigned=True)
    updated = db.get_article_state("24999")
    assert updated.editor_assigned is True
    assert updated.decision_sent is False


def test_dashboard_routes_and_toggles(tmp_path):
    app = _make_test_app(tmp_path)
    with TestClient(app) as client:
        r = client.get("/health")
        assert r.status_code == 200
        assert r.json()["dry_run"] is True

        home = client.get("/")
        assert home.status_code == 200
        assert "JRC Automation Dashboard" in home.text
        assert "1. Submission Crawler" in home.text
        assert "2. Peer-Review Crawler" in home.text
        assert "3. Copyedit Crawler" in home.text
        assert "4. Decline Crawler" in home.text
        assert "8. Agent Cek" in home.text
        assert "peer_review_pull" in app.state.coordinator.agents
        assert "copyedit_pull" in app.state.coordinator.agents
        assert "decline_pull" in app.state.coordinator.agents

        toggle = client.post("/api/dry-run/toggle")
        assert toggle.status_code == 200
        assert "LIVE Mode" in toggle.text

        sched = client.post("/api/agents/submission/schedule")
        assert sched.status_code == 200
        assert "Auto: ON" in sched.text
        assert "Sen &amp; Kam" in sched.text

        sched_time = client.post(
            "/api/agents/submission/schedule",
            data={"schedule_time": "14:30"},
        )
        assert sched_time.status_code == 200
        job = app.state.coordinator.scheduler.get_job("agent_submission")
        assert job is not None
        assert "day_of_week='mon,thu'" in str(job.trigger)
        assert "hour='14'" in str(job.trigger)
        assert "minute='30'" in str(job.trigger)

        conn = client.post(
            "/api/settings/connection",
            data={
                "apps_script_url": "https://script.google.com/macros/s/demo/exec",
                "apps_script_token": "tok-123",
                "ojs_username": "editor1",
                "ojs_password": "",
            },
        )
        assert conn.status_code == 200
        assert "Apps Script Web App" in conn.text
        assert app.state.coordinator.sheets.apps_script_url == "https://script.google.com/macros/s/demo/exec"

        hero = client.get("/partials/hero")
        assert hero.status_code == 200
        assert "Kesiapan Sistem" in hero.text

        pipe = client.get("/partials/pipeline")
        assert pipe.status_code == 200
        assert "Tracking System" in pipe.text


def test_ojs_session_pins_consistent_user_agent(tmp_path):
    settings = Settings(
        data_dir=tmp_path,
        sqlite_db_path=tmp_path / "test.db",
        storage_state_path=tmp_path / "storage_state.json",
        screenshots_dir=tmp_path / "screenshots",
    )
    mgr = OJSSessionManager(settings)
    interactive_ctx = mgr._context_kwargs(use_storage=False)
    headless_ctx = mgr._context_kwargs(use_storage=True)
    assert interactive_ctx["user_agent"] == headless_ctx["user_agent"]
    assert "HeadlessChrome" not in interactive_ctx["user_agent"]
    assert "security block" in BOT_CHALLENGE_MARKERS
    assert mgr._is_logged_in_jrc_url("https://journal.umy.ac.id/jrc/submissions") is True
    assert mgr._is_logged_in_jrc_url("https://journal.umy.ac.id/index.php/jrc/submissions") is True
    assert mgr._is_logged_in_jrc_url("https://journal.umy.ac.id/jrc/login") is False


def test_infer_review_status_mapping():
    assert infer_review_status("Waiting for reviewers to be assigned.") == ""
    assert infer_review_status("New reviews have been submitted.") == "Review Done"
    assert infer_review_status("Revisions have been requested.") == "Rev Requested"
    assert infer_review_status("Revisions have been submitted.") == "Rev Submitted"
    assert infer_review_status("3 reviewers assigned") == "Assigned"


def test_stage_progression_never_downgrades():
    assert should_promote_stage("", "Initial Review") is True
    assert should_promote_stage("Initial Review", "Peer-Review") is True
    assert should_promote_stage("Peer-Review", "Copyedit") is True
    assert should_promote_stage("Copyedit", "Declined") is True
    assert should_promote_stage("Copyedit", "Peer-Review") is False
    assert should_promote_stage("Declined", "Copyedit") is False
    assert should_promote_stage("Published", "Declined") is False
