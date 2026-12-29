"""APScheduler orchestration and agent registry."""

from concurrent.futures import ThreadPoolExecutor
from threading import Lock
import time
from typing import Dict, List, Optional

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger

from app.agents.assign_reviewer_agent import AssignReviewerAgent
from app.agents.base import BaseAgent
from app.agents.check_agent import CheckAgent
from app.agents.copyedit_pull_agent import CopyeditPullAgent
from app.agents.decline_pull_agent import DeclinePullAgent
from app.agents.initial_review_agent import InitialReviewAgent
from app.agents.peer_review_decision_agent import PeerReviewDecisionAgent
from app.agents.peer_review_pull_agent import PeerReviewPullAgent
from app.agents.submission_agent import SubmissionAgent
from app.core.config import Settings
from app.core.database import DatabaseManager
from app.core.ojs_session import OJSSessionManager
from app.core.sheets_client import SheetsClient


class AutomationCoordinator:
    """Coordinates agent execution, APScheduler jobs, and background worker threads."""

    def __init__(self, settings: Settings, db: DatabaseManager) -> None:
        self.settings = settings
        self.db = db
        self.sheets = SheetsClient(
            spreadsheet_id=settings.google_spreadsheet_id,
            service_account_json=settings.google_service_account_json,
            apps_script_url=db.get_setting("apps_script_url", settings.google_apps_script_url),
            apps_script_token=db.get_setting("apps_script_token", settings.google_apps_script_token),
        )
        saved_user = db.get_setting("ojs_username", "")
        saved_pass = db.get_setting("ojs_password", "")
        if saved_user:
            settings.ojs_username = saved_user
        if saved_pass:
            settings.ojs_password = saved_pass
        self.ojs = OJSSessionManager(settings)
        self.agents: Dict[str, BaseAgent] = {
            "submission": SubmissionAgent(settings, db, self.sheets, self.ojs),
            "initial_review": InitialReviewAgent(settings, db, self.sheets, self.ojs),
            "peer_review_decision": PeerReviewDecisionAgent(settings, db, self.sheets, self.ojs),
            "assign_reviewer": AssignReviewerAgent(settings, db, self.sheets, self.ojs),
            "cek": CheckAgent(settings, db, self.sheets, self.ojs),
            "peer_review_pull": PeerReviewPullAgent(settings, db, self.sheets, self.ojs),
            "copyedit_pull": CopyeditPullAgent(settings, db, self.sheets, self.ojs),
            "decline_pull": DeclinePullAgent(settings, db, self.sheets, self.ojs),
        }
        self.scheduler = BackgroundScheduler()
        self.executor = ThreadPoolExecutor(max_workers=3, thread_name_prefix="jrc-agent")
        self._sheets_cache_lock = Lock()
        self._sheets_cache_rows: Optional[List[dict]] = None
        self._sheets_cache_ts: float = 0.0

    def invalidate_sheets_cache(self) -> None:
        with self._sheets_cache_lock:
            self._sheets_cache_rows = None
            self._sheets_cache_ts = 0.0

    def get_cached_records(self, *, force_refresh: bool = False, ttl_seconds: float = 60.0) -> List[dict]:
        """Return DB_Tracking rows from a short-lived cache so tab/filter UI stays instant."""
        now = time.monotonic()
        with self._sheets_cache_lock:
            if (
                not force_refresh
                and self._sheets_cache_rows is not None
                and (now - self._sheets_cache_ts) < ttl_seconds
            ):
                return self._sheets_cache_rows

        rows = self.sheets.fetch_all_records()
        with self._sheets_cache_lock:
            self._sheets_cache_rows = rows
            self._sheets_cache_ts = time.monotonic()
        return rows

    def update_connection_settings(
        self,
        *,
        apps_script_url: str,
        apps_script_token: str,
        ojs_username: str,
        ojs_password: str,
    ) -> None:
        self.db.set_setting("apps_script_url", apps_script_url.strip())
        self.db.set_setting("apps_script_token", apps_script_token.strip())
        if ojs_username.strip():
            self.db.set_setting("ojs_username", ojs_username.strip())
            self.settings.ojs_username = ojs_username.strip()
        if ojs_password:
            self.db.set_setting("ojs_password", ojs_password)
            self.settings.ojs_password = ojs_password
        self.sheets.apps_script_url = apps_script_url.strip()
        self.sheets.apps_script_token = apps_script_token.strip()
        self.invalidate_sheets_cache()

    def start(self) -> None:
        if not self.scheduler.running:
            self.scheduler.start()
        self.sync_schedules_from_db()

    def shutdown(self) -> None:
        if self.scheduler.running:
            self.scheduler.shutdown(wait=False)
        self.executor.shutdown(wait=False)

    @staticmethod
    def _build_cron_trigger(schedule_days: str, schedule_time: str) -> CronTrigger:
        """Build weekly CronTrigger (default: Monday & Thursday at 09:00)."""
        days = (schedule_days or "mon,thu").strip() or "mon,thu"
        hour, minute = 9, 0
        try:
            parts = (schedule_time or "09:00").strip().split(":")
            if len(parts) == 2:
                hour = max(0, min(23, int(parts[0])))
                minute = max(0, min(59, int(parts[1])))
        except ValueError:
            hour, minute = 9, 0
        return CronTrigger(day_of_week=days, hour=hour, minute=minute)

    def sync_schedules_from_db(self) -> None:
        """Align APScheduler jobs with SQLite agent_configs (Senin & Kamis)."""
        for cfg in self.db.list_agents():
            name = cfg["agent_name"]
            job_id = f"agent_{name}"
            existing = self.scheduler.get_job(job_id)

            if cfg["auto_schedule"]:
                trigger = self._build_cron_trigger(
                    cfg.get("schedule_days", "mon,thu"),
                    cfg.get("schedule_time", "09:00"),
                )
                if existing:
                    self.scheduler.reschedule_job(job_id, trigger=trigger)
                else:
                    self.scheduler.add_job(
                        self.run_agent_sync,
                        trigger=trigger,
                        args=[name],
                        id=job_id,
                        replace_existing=True,
                        max_instances=1,
                    )
            elif existing:
                self.scheduler.remove_job(job_id)

    def run_agent_sync(self, agent_name: str) -> None:
        agent = self.agents.get(agent_name)
        if not agent:
            raise KeyError(f"Agent tidak dikenal: {agent_name}")
        try:
            agent.run()
        finally:
            self.invalidate_sheets_cache()

    def trigger_agent_async(self, agent_name: str) -> None:
        if agent_name not in self.agents:
            raise KeyError(f"Agent tidak dikenal: {agent_name}")
        self.executor.submit(self.run_agent_sync, agent_name)

    def trigger_session_check_async(self) -> None:
        def _check() -> None:
            status = self.ojs.check_session_status()
            self.db.set_ojs_session_status(status)
            self.db.add_log("ojs_session", "INFO", f"Status sesi OJS: {status}")

        self.executor.submit(_check)

    def trigger_interactive_login_async(self) -> None:
        def _login() -> None:
            self.db.set_ojs_session_status("Menunggu Login Manual...")
            try:
                status = self.ojs.launch_interactive_login()
                self.db.set_ojs_session_status(status)
                self.db.add_log("ojs_session", "SUCCESS", "Interactive login OJS berhasil; storage_state.json tersimpan.")
            except Exception as exc:
                self.db.set_ojs_session_status("Session Expired — Perlu Re-login")
                self.db.add_log("ojs_session", "ERROR", f"Interactive login gagal: {exc}")

        self.executor.submit(_login)
