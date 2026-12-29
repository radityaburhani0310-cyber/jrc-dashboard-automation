"""FastAPI web dashboard and automation API for JRC (OJS <-> Google Sheets)."""

from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Optional

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from app.core.config import Settings, VALID_CURRENT_STAGES, get_settings
from app.core.database import DatabaseManager
from app.core.scheduler import AutomationCoordinator

TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"


def create_app(custom_settings: Optional[Settings] = None) -> FastAPI:
    settings = custom_settings or get_settings()
    settings.ensure_directories()

    db = DatabaseManager(settings.sqlite_db_path)
    db.init_schema(default_dry_run=settings.default_dry_run)
    coordinator = AutomationCoordinator(settings, db)

    @asynccontextmanager
    async def lifespan(app_instance: FastAPI):
        app_instance.state.settings = settings
        app_instance.state.db = db
        app_instance.state.coordinator = coordinator
        coordinator.start()
        try:
            yield
        finally:
            coordinator.shutdown()

    app = FastAPI(
        title="Dashboard Otomatisasi JRC",
        version="0.1.0",
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.state.db = db
    app.state.coordinator = coordinator

    templates = Jinja2Templates(directory=str(TEMPLATES_DIR))
    app.mount(
        "/screenshots",
        StaticFiles(directory=str(settings.screenshots_dir)),
        name="screenshots",
    )

    def _session_context(request: Request) -> dict:
        return {
            "request": request,
            "session_status": db.get_ojs_session_status(),
            "has_storage_state": coordinator.ojs.has_storage_state(),
            "dry_run": db.is_dry_run(),
            "spreadsheet_id": settings.google_spreadsheet_id,
        }

    def _agents_context(request: Request) -> dict:
        return {
            "request": request,
            "agents": db.list_agents(),
            "dry_run": db.is_dry_run(),
            "sync_summary": db.get_sync_summary(),
            "session_status": db.get_ojs_session_status(),
        }

    def _hero_context(request: Request) -> dict:
        agents = db.list_agents()
        session_ok = db.get_ojs_session_status() == "Session Active"
        sheets_ok = bool(coordinator.sheets.apps_script_url) or settings.google_service_account_json.exists()
        scheduled_count = sum(1 for a in agents if a["auto_schedule"])
        error_count = sum(1 for a in agents if a["status"] == "Error")
        readiness_score = (40 if session_ok else 0) + (40 if sheets_ok else 0) + (20 if error_count == 0 else 0)

        now = datetime.now()
        days_id = ("Senin", "Selasa", "Rabu", "Kamis", "Jumat", "Sabtu", "Minggu")
        months_id = ("Jan", "Feb", "Mar", "Apr", "Mei", "Jun", "Jul", "Agu", "Sep", "Okt", "Nov", "Des")
        date_label = f"{days_id[now.weekday()]}, {now.day} {months_id[now.month - 1]} {now.year}"

        return {
            "request": request,
            "date_label": date_label,
            "readiness_score": readiness_score,
            "session_ok": session_ok,
            "sheets_ok": sheets_ok,
            "scheduled_count": scheduled_count,
            "total_agents": len(agents),
            "error_count": error_count,
            "dry_run": db.is_dry_run(),
            "sync_summary": db.get_sync_summary(),
            "stages": VALID_CURRENT_STAGES,
        }

    def _logs_context(request: Request) -> dict:
        return {
            "request": request,
            "logs": db.get_recent_logs(limit=60),
        }

    def _connection_context(request: Request, feedback: str = "", feedback_ok: bool = True) -> dict:
        apps_url = coordinator.sheets.apps_script_url
        has_sa = settings.google_service_account_json.exists()
        if apps_url:
            sheets_mode = "Apps Script Web App"
        elif has_sa:
            sheets_mode = "Service Account JSON"
        else:
            sheets_mode = "Belum Terhubung"
        return {
            "request": request,
            "apps_script_url": apps_url,
            "apps_script_token": coordinator.sheets.apps_script_token,
            "ojs_username": settings.ojs_username,
            "has_ojs_password": bool(settings.ojs_password),
            "sheets_mode": sheets_mode,
            "feedback": feedback,
            "feedback_ok": feedback_ok,
        }

    @app.get("/health")
    def health() -> dict:
        return {
            "status": "ok",
            "dry_run": db.is_dry_run(),
            "ojs_session_status": db.get_ojs_session_status(),
        }

    @app.get("/", response_class=HTMLResponse)
    def dashboard_home(request: Request):
        ctx = {
            **_hero_context(request),
            **_session_context(request),
            **_agents_context(request),
            **_logs_context(request),
            **_connection_context(request),
        }
        return templates.TemplateResponse(request, "index.html", ctx)

    @app.get("/partials/hero", response_class=HTMLResponse)
    def partial_hero(request: Request):
        return templates.TemplateResponse(
            request, "partials/hero_overview.html", _hero_context(request)
        )

    @app.get("/partials/pipeline", response_class=HTMLResponse)
    def partial_pipeline(request: Request, stage: str = "", refresh: int = 0):
        rows = []
        stage_counts = {s: 0 for s in VALID_CURRENT_STAGES}
        total_count = 0
        error_msg = ""
        try:
            all_rows = coordinator.get_cached_records(force_refresh=bool(refresh))
            total_count = len(all_rows)
            for r in all_rows:
                st = r.get("current_stage", "")
                if st in stage_counts:
                    stage_counts[st] += 1
            rows = list(reversed(all_rows))
        except Exception as exc:
            error_msg = str(exc)
        return templates.TemplateResponse(
            request,
            "partials/pipeline_table.html",
            {
                "request": request,
                "rows": rows,
                "total_count": total_count,
                "stage_counts": stage_counts,
                "active_stage": stage,
                "stages": VALID_CURRENT_STAGES,
                "error_msg": error_msg,
            },
        )

    @app.get("/partials/session", response_class=HTMLResponse)
    def partial_session(request: Request):
        return templates.TemplateResponse(
            request, "partials/session_status.html", _session_context(request)
        )

    @app.get("/partials/agents", response_class=HTMLResponse)
    def partial_agents(request: Request):
        return templates.TemplateResponse(
            request, "partials/agent_cards.html", _agents_context(request)
        )

    @app.get("/partials/logs", response_class=HTMLResponse)
    def partial_logs(request: Request):
        return templates.TemplateResponse(
            request, "partials/logs_table.html", _logs_context(request)
        )

    @app.post("/api/dry-run/toggle", response_class=HTMLResponse)
    def toggle_dry_run(request: Request):
        new_state = not db.is_dry_run()
        db.set_dry_run(new_state)
        db.add_log(
            "system",
            "INFO",
            f"Mode Dry-Run diubah menjadi: {'AKTIF' if new_state else 'NONAKTIF (Live)'}",
        )
        return templates.TemplateResponse(
            request, "partials/session_status.html", _session_context(request)
        )

    @app.post("/api/session/check", response_class=HTMLResponse)
    def check_session(request: Request):
        coordinator.trigger_session_check_async()
        db.set_ojs_session_status("Memeriksa Sesi...")
        return templates.TemplateResponse(
            request, "partials/session_status.html", _session_context(request)
        )

    @app.post("/api/session/interactive-login", response_class=HTMLResponse)
    def interactive_login(request: Request):
        coordinator.trigger_interactive_login_async()
        db.set_ojs_session_status("Membuka Browser Login...")
        return templates.TemplateResponse(
            request, "partials/session_status.html", _session_context(request)
        )

    @app.post("/api/agents/{agent_name}/run", response_class=HTMLResponse)
    def run_agent_now(request: Request, agent_name: str):
        if agent_name not in coordinator.agents:
            raise HTTPException(status_code=404, detail="Agent tidak ditemukan")
        coordinator.trigger_agent_async(agent_name)
        return templates.TemplateResponse(
            request, "partials/agent_cards.html", _agents_context(request)
        )

    @app.post("/api/agents/{agent_name}/schedule", response_class=HTMLResponse)
    def toggle_agent_schedule(
        request: Request,
        agent_name: str,
        schedule_time: Optional[str] = Form(default=None),
        schedule_days: Optional[str] = Form(default=None),
    ):
        agent = db.get_agent(agent_name)
        if not agent:
            raise HTTPException(status_code=404, detail="Agent tidak ditemukan")

        if schedule_time is not None or schedule_days is not None:
            enabled = bool(agent["auto_schedule"])
            db.set_agent_schedule(
                agent_name,
                enabled,
                schedule_days=schedule_days,
                schedule_time=schedule_time,
            )
        else:
            enabled = not bool(agent["auto_schedule"])
            db.set_agent_schedule(agent_name, enabled)

        coordinator.sync_schedules_from_db()
        return templates.TemplateResponse(
            request, "partials/agent_cards.html", _agents_context(request)
        )

    @app.post("/api/settings/connection", response_class=HTMLResponse)
    def save_connection_settings(
        request: Request,
        apps_script_url: str = Form(default=""),
        apps_script_token: str = Form(default=""),
        ojs_username: str = Form(default=""),
        ojs_password: str = Form(default=""),
    ):
        coordinator.update_connection_settings(
            apps_script_url=apps_script_url,
            apps_script_token=apps_script_token,
            ojs_username=ojs_username,
            ojs_password=ojs_password,
        )
        db.add_log("system", "INFO", "Pengaturan koneksi Google Sheets / OJS diperbarui.")
        return templates.TemplateResponse(
            request,
            "partials/connection_settings.html",
            _connection_context(request, feedback="Pengaturan berhasil disimpan.", feedback_ok=True),
        )

    @app.post("/api/settings/test-sheets", response_class=HTMLResponse)
    def test_sheets_connection(request: Request):
        try:
            rows = coordinator.sheets.fetch_all_records()
            msg = f"Koneksi berhasil! Terbaca {len(rows)} baris dari tab DB_Tracking."
            db.add_log("system", "SUCCESS", msg)
            return templates.TemplateResponse(
                request,
                "partials/connection_settings.html",
                _connection_context(request, feedback=msg, feedback_ok=True),
            )
        except Exception as exc:
            msg = f"Gagal terhubung ke Google Sheets: {exc}"
            db.add_log("system", "ERROR", msg)
            return templates.TemplateResponse(
                request,
                "partials/connection_settings.html",
                _connection_context(request, feedback=msg, feedback_ok=False),
            )

    return app


app = create_app()
