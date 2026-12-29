"""Base class and shared execution lifecycle for JRC automation agents."""

from abc import ABC, abstractmethod
from dataclasses import dataclass
import logging
from typing import Optional

from playwright.sync_api import Page

from app.core.config import Settings
from app.core.database import DatabaseManager
from app.core.ojs_session import OJSSessionManager, SessionExpiredError
from app.core.sheets_client import SheetsClient

logger = logging.getLogger(__name__)


@dataclass
class AgentRunResult:
    summary: str
    processed: int = 0
    errors: int = 0


class BaseAgent(ABC):
    """Abstract base agent handling dry-run state, locking, logging, and error screenshots."""

    name: str = ""

    def __init__(
        self,
        settings: Settings,
        db: DatabaseManager,
        sheets: SheetsClient,
        ojs: OJSSessionManager,
    ) -> None:
        self.settings = settings
        self.db = db
        self.sheets = sheets
        self.ojs = ojs

    @abstractmethod
    def execute(self, *, dry_run: bool) -> AgentRunResult:
        """Run agent business logic and return a summary result."""

    def safe_screenshot(self, page: Optional[Page]) -> Optional[str]:
        if page is None:
            return None
        try:
            return self.ojs.capture_error_screenshot(page, self.name)
        except Exception as exc:
            logger.warning("Gagal mengambil screenshot error untuk %s: %s", self.name, exc)
            return None

    def run(self) -> AgentRunResult:
        agent_cfg = self.db.get_agent(self.name)
        if agent_cfg and agent_cfg.get("status") == "Running":
            msg = f"Agent {self.name} sedang berjalan, eksekusi baru dilewati."
            self.db.add_log(self.name, "SKIPPED", msg)
            return AgentRunResult(summary=msg)

        dry_run = self.db.is_dry_run()
        self.db.update_agent_status(self.name, "Running", "Sedang berjalan...")

        try:
            result = self.execute(dry_run=dry_run)
            status_label = "DRY_RUN" if dry_run else "SUCCESS"
            self.db.update_agent_status(
                self.name, "Idle", result.summary, update_last_run=True
            )
            self.db.add_log(self.name, status_label, result.summary)
            return result

        except SessionExpiredError as exc:
            msg = str(exc)
            self.db.set_ojs_session_status("Session Expired — Perlu Re-login")
            self.db.update_agent_status(self.name, "Error", msg, update_last_run=True)
            self.db.add_log(self.name, "SESSION_EXPIRED", msg)
            return AgentRunResult(summary=msg, errors=1)

        except Exception as exc:
            msg = f"Error pada agent {self.name}: {exc}"
            logger.exception(msg)
            self.db.update_agent_status(self.name, "Error", msg, update_last_run=True)
            self.db.add_log(self.name, "ERROR", msg)
            return AgentRunResult(summary=msg, errors=1)
