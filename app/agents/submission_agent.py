"""Agent 1: Tarik naskah baru dari OJS (All Active -> Filters -> Submission) ke DB_Tracking."""

from playwright.sync_api import Page

from app.agents.base import AgentRunResult, BaseAgent
from app.agents.ojs_helpers import scrape_stage_pages
from app.core.sheets_client import format_sheet_timestamp


class SubmissionAgent(BaseAgent):
    name = "submission"

    @staticmethod
    def _scrape_all_submission_pages(page: Page) -> list[dict]:
        return scrape_stage_pages(
            page,
            stage_name="Submission",
            badge_class="pkpBadge--submission",
        )

    def execute(self, *, dry_run: bool) -> AgentRunResult:
        existing_records = self.sheets.fetch_all_records()
        existing_ids = {str(r["article_id"]) for r in existing_records}

        with self.ojs.open_authenticated_page() as (_, page):
            try:
                self.db.set_ojs_session_status("Session Active")
                scraped = self._scrape_all_submission_pages(page)
            except Exception as exc:
                shot = self.safe_screenshot(page)
                if shot:
                    self.db.add_log(
                        self.name,
                        "SCREENSHOT",
                        f"Screenshot error: {exc}",
                        screenshot_path=shot,
                    )
                raise

        ts = format_sheet_timestamp()
        new_items: list[tuple[str, dict]] = []
        for item in scraped:
            aid = item["article_id"]
            if aid in existing_ids:
                continue
            existing_ids.add(aid)
            new_items.append(
                (
                    aid,
                    {
                        "title": item["title"],
                        "author": item["author"],
                        "current_stage": "Initial Review",
                        "initial_decision": "Pending",
                        "ojs_synced": False,
                        "last_updated": ts,
                    },
                )
            )

        inserted = self.sheets.upsert_many(
            new_items,
            dry_run=dry_run,
            existing_records=existing_records,
        )

        prefix = "[DRY-RUN] " if dry_run else ""
        return AgentRunResult(
            summary=f"{prefix}Ditemukan {len(scraped)} naskah di OJS Submission; {inserted} naskah baru di-upsert ke DB_Tracking.",
            processed=inserted,
        )
