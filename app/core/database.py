"""SQLite persistence for idempotency tracking, execution logs, and agent state."""

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
import sqlite3
from typing import Iterator, Optional

from app.core.config import TIMESTAMP_FORMAT


AGENT_DEFINITIONS: tuple[dict, ...] = (
    {
        "name": "submission",
        "display_name": "1. Submission Crawler",
        "description": "Tarik naskah baru dari OJS (All Active → Submission) ke DB_Tracking.",
        "default_interval_minutes": 30,
    },
    {
        "name": "peer_review_pull",
        "display_name": "2. Peer-Review Crawler",
        "description": "Tarik data naskah tahap Review dari OJS (All Active → Review) ke DB_Tracking.",
        "default_interval_minutes": 30,
    },
    {
        "name": "copyedit_pull",
        "display_name": "3. Copyedit Crawler",
        "description": "Tarik data naskah tahap Copyediting dari OJS (All Active → Copyediting) ke DB_Tracking.",
        "default_interval_minutes": 30,
    },
    {
        "name": "decline_pull",
        "display_name": "4. Decline Crawler",
        "description": "Tarik data naskah Declined terbaru dari OJS (Archives) dan perbarui DB_Tracking.",
        "default_interval_minutes": 30,
    },
    {
        "name": "initial_review",
        "display_name": "5. Agent Initial Review",
        "description": "Assign Section Editor di OJS sesuai kolom editor di DB_Tracking.",
        "default_interval_minutes": 15,
    },
    {
        "name": "peer_review_decision",
        "display_name": "6. Agent Peer-Review Decision",
        "description": "Eksekusi Send to Review atau Declined di OJS.",
        "default_interval_minutes": 15,
    },
    {
        "name": "assign_reviewer",
        "display_name": "7. Agent Assign Reviewer",
        "description": "Assign minimal 3 reviewer (+ extra_reviewers) di OJS.",
        "default_interval_minutes": 15,
    },
    {
        "name": "cek",
        "display_name": "8. Agent Cek",
        "description": "Pantau progres review & revisi di OJS lalu perbarui review_status.",
        "default_interval_minutes": 60,
    },
)


def now_timestamp() -> str:
    """Return current local timestamp in blueprint format YYYY-MM-DD HH:MM."""
    return datetime.now().strftime(TIMESTAMP_FORMAT)


@dataclass
class ArticleSyncState:
    article_id: str
    editor_assigned: bool = False
    decision_sent: bool = False
    reviewers_assigned: bool = False
    last_error: str = ""
    updated_at: str = ""


class DatabaseManager:
    """Thread-safe SQLite manager for local automation state and logs."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.init_schema()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(self.db_path, timeout=15.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA journal_mode=WAL;")
            yield conn
            conn.commit()
        finally:
            conn.close()

    def init_schema(self, default_dry_run: bool = True) -> None:
        """Create required tables and seed default agent/app settings."""
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS article_sync_state (
                    article_id TEXT PRIMARY KEY,
                    editor_assigned INTEGER NOT NULL DEFAULT 0,
                    decision_sent INTEGER NOT NULL DEFAULT 0,
                    reviewers_assigned INTEGER NOT NULL DEFAULT 0,
                    last_error TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS execution_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    timestamp TEXT NOT NULL,
                    agent_name TEXT NOT NULL,
                    status TEXT NOT NULL,
                    message TEXT NOT NULL,
                    screenshot_path TEXT
                );

                CREATE TABLE IF NOT EXISTS agent_configs (
                    agent_name TEXT PRIMARY KEY,
                    display_name TEXT NOT NULL,
                    description TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'Idle',
                    auto_schedule INTEGER NOT NULL DEFAULT 0,
                    interval_minutes INTEGER NOT NULL DEFAULT 30,
                    schedule_days TEXT NOT NULL DEFAULT 'mon,thu',
                    schedule_time TEXT NOT NULL DEFAULT '09:00',
                    last_run_at TEXT NOT NULL DEFAULT '',
                    last_message TEXT NOT NULL DEFAULT ''
                );

                CREATE TABLE IF NOT EXISTS app_settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                """
            )

            existing_cols = {
                row["name"]
                for row in conn.execute("PRAGMA table_info(agent_configs)").fetchall()
            }
            if "schedule_days" not in existing_cols:
                conn.execute(
                    "ALTER TABLE agent_configs ADD COLUMN schedule_days TEXT NOT NULL DEFAULT 'mon,thu'"
                )
            if "schedule_time" not in existing_cols:
                conn.execute(
                    "ALTER TABLE agent_configs ADD COLUMN schedule_time TEXT NOT NULL DEFAULT '09:00'"
                )

            for agent in AGENT_DEFINITIONS:
                conn.execute(
                    """
                    INSERT INTO agent_configs
                    (agent_name, display_name, description, status, auto_schedule, interval_minutes)
                    VALUES (?, ?, ?, 'Idle', 0, ?)
                    ON CONFLICT(agent_name) DO UPDATE SET
                        display_name = excluded.display_name,
                        description = excluded.description
                    """,
                    (
                        agent["name"],
                        agent["display_name"],
                        agent["description"],
                        agent["default_interval_minutes"],
                    ),
                )

            conn.execute(
                "INSERT OR IGNORE INTO app_settings (key, value) VALUES ('dry_run', ?)",
                ("1" if default_dry_run else "0",),
            )
            conn.execute(
                "INSERT OR IGNORE INTO app_settings (key, value) VALUES ('ojs_session_status', 'Unknown')"
            )

    # --- App Settings ---

    def get_setting(self, key: str, default: str = "") -> str:
        with self._connect() as conn:
            row = conn.execute("SELECT value FROM app_settings WHERE key = ?", (key,)).fetchone()
            return row["value"] if row else default

    def set_setting(self, key: str, value: str) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO app_settings (key, value) VALUES (?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value
                """,
                (key, value),
            )

    def is_dry_run(self) -> bool:
        return self.get_setting("dry_run", "1") == "1"

    def set_dry_run(self, enabled: bool) -> None:
        self.set_setting("dry_run", "1" if enabled else "0")

    def get_ojs_session_status(self) -> str:
        return self.get_setting("ojs_session_status", "Unknown")

    def set_ojs_session_status(self, status: str) -> None:
        self.set_setting("ojs_session_status", status)

    # --- Agent Configs & Status ---

    def list_agents(self) -> list[dict]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM agent_configs ORDER BY display_name ASC").fetchall()
            return [dict(row) for row in rows]

    def get_agent(self, agent_name: str) -> Optional[dict]:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM agent_configs WHERE agent_name = ?", (agent_name,)
            ).fetchone()
            return dict(row) if row else None

    def update_agent_status(
        self,
        agent_name: str,
        status: str,
        last_message: Optional[str] = None,
        update_last_run: bool = False,
    ) -> None:
        with self._connect() as conn:
            if update_last_run and last_message is not None:
                conn.execute(
                    """
                    UPDATE agent_configs
                    SET status = ?, last_message = ?, last_run_at = ?
                    WHERE agent_name = ?
                    """,
                    (status, last_message, now_timestamp(), agent_name),
                )
            elif last_message is not None:
                conn.execute(
                    "UPDATE agent_configs SET status = ?, last_message = ? WHERE agent_name = ?",
                    (status, last_message, agent_name),
                )
            else:
                conn.execute(
                    "UPDATE agent_configs SET status = ? WHERE agent_name = ?",
                    (status, agent_name),
                )

    def set_agent_schedule(
        self,
        agent_name: str,
        enabled: bool,
        interval_minutes: Optional[int] = None,
        schedule_days: Optional[str] = None,
        schedule_time: Optional[str] = None,
    ) -> None:
        fields = ["auto_schedule = ?"]
        params: list = [1 if enabled else 0]
        if interval_minutes is not None:
            fields.append("interval_minutes = ?")
            params.append(max(1, interval_minutes))
        if schedule_days is not None:
            fields.append("schedule_days = ?")
            params.append(schedule_days.strip() or "mon,thu")
        if schedule_time is not None:
            cleaned_time = schedule_time.strip()
            if len(cleaned_time) == 5 and cleaned_time[2] == ":":
                fields.append("schedule_time = ?")
                params.append(cleaned_time)
        params.append(agent_name)

        with self._connect() as conn:
            conn.execute(
                f"UPDATE agent_configs SET {', '.join(fields)} WHERE agent_name = ?",
                tuple(params),
            )

    # --- Article Sync State (Idempotency) ---

    def get_article_state(self, article_id: str) -> ArticleSyncState:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM article_sync_state WHERE article_id = ?", (str(article_id),)
            ).fetchone()
            if not row:
                return ArticleSyncState(article_id=str(article_id))
            return ArticleSyncState(
                article_id=row["article_id"],
                editor_assigned=bool(row["editor_assigned"]),
                decision_sent=bool(row["decision_sent"]),
                reviewers_assigned=bool(row["reviewers_assigned"]),
                last_error=row["last_error"],
                updated_at=row["updated_at"],
            )

    def upsert_article_state(
        self,
        article_id: str,
        *,
        editor_assigned: Optional[bool] = None,
        decision_sent: Optional[bool] = None,
        reviewers_assigned: Optional[bool] = None,
        last_error: Optional[str] = None,
    ) -> ArticleSyncState:
        current = self.get_article_state(str(article_id))
        new_editor = current.editor_assigned if editor_assigned is None else editor_assigned
        new_decision = current.decision_sent if decision_sent is None else decision_sent
        new_reviewers = current.reviewers_assigned if reviewers_assigned is None else reviewers_assigned
        new_error = current.last_error if last_error is None else last_error
        ts = now_timestamp()

        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO article_sync_state
                (article_id, editor_assigned, decision_sent, reviewers_assigned, last_error, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(article_id) DO UPDATE SET
                    editor_assigned = excluded.editor_assigned,
                    decision_sent = excluded.decision_sent,
                    reviewers_assigned = excluded.reviewers_assigned,
                    last_error = excluded.last_error,
                    updated_at = excluded.updated_at
                """,
                (
                    str(article_id),
                    int(new_editor),
                    int(new_decision),
                    int(new_reviewers),
                    new_error,
                    ts,
                ),
            )
        return self.get_article_state(str(article_id))

    # --- Execution Logs ---

    def add_log(
        self,
        agent_name: str,
        status: str,
        message: str,
        screenshot_path: Optional[str] = None,
    ) -> int:
        with self._connect() as conn:
            cursor = conn.execute(
                """
                INSERT INTO execution_logs (timestamp, agent_name, status, message, screenshot_path)
                VALUES (?, ?, ?, ?, ?)
                """,
                (now_timestamp(), agent_name, status, message, screenshot_path),
            )
            return int(cursor.lastrowid)

    def get_recent_logs(self, limit: int = 50) -> list[dict]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM execution_logs ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
            return [dict(row) for row in rows]

    def get_sync_summary(self) -> dict[str, int]:
        """Return aggregate counts from article_sync_state for dashboard hero KPIs."""
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT
                    COUNT(*) AS total,
                    COALESCE(SUM(editor_assigned), 0) AS editor_assigned,
                    COALESCE(SUM(decision_sent), 0) AS decision_sent,
                    COALESCE(SUM(reviewers_assigned), 0) AS reviewers_assigned,
                    COALESCE(SUM(CASE WHEN last_error != '' THEN 1 ELSE 0 END), 0) AS with_errors
                FROM article_sync_state
                """
            ).fetchone()
            return {
                "total": int(row["total"]),
                "editor_assigned": int(row["editor_assigned"]),
                "decision_sent": int(row["decision_sent"]),
                "reviewers_assigned": int(row["reviewers_assigned"]),
                "with_errors": int(row["with_errors"]),
            }
