"""Agent 5: Memantau progres review & revisi di OJS dan memperbarui DB_Tracking."""

from typing import Optional

from playwright.sync_api import Page

from app.agents.base import AgentRunResult, BaseAgent
from app.agents.ojs_helpers import search_and_open_article
from app.core.sheets_client import format_sheet_timestamp


class CheckAgent(BaseAgent):
    name = "cek"

    @staticmethod
    def _inspect_review_progress(page: Page, current_stage: str) -> Optional[str]:
        """
        Inspect OJS review/revision page indicators and map to DB_Tracking review_status.
        NOTE: Pemetaan teks status OJS perlu diverifikasi terhadap tampilan detail paper JRC.
        """
        body = (page.locator("body").inner_text(timeout=5000) or "").lower()
        if current_stage == "Revision":
            if "revisions have been submitted" in body or "author has uploaded" in body:
                return "Rev Submitted"
            if "revisions requested" in body:
                return "Rev Requested"
            return None

        if "all reviews are in" in body or "review submitted" in body or "new reviews have been submitted" in body:
            return "Review Done"
        return None

    def execute(self, *, dry_run: bool) -> AgentRunResult:
        records = self.sheets.fetch_all_records()
        targets = [
            row
            for row in records
            if row.get("current_stage") in ("Peer-Review", "Revision")
        ]

        if not targets:
            return AgentRunResult(summary="Tidak ada naskah di tahap Peer-Review atau Revision untuk dicek.")

        updated = 0
        errors = 0
        active_page: Optional[Page] = None

        with self.ojs.open_authenticated_page() as (_, page):
            active_page = page
            self.db.set_ojs_session_status("Session Active")
            for row in targets:
                aid = str(row["article_id"])
                stage = row["current_stage"]
                current_status = row.get("review_status", "")
                try:
                    if not search_and_open_article(page, aid):
                        continue
                    detected = self._inspect_review_progress(page, stage)
                    if detected and detected != current_status:
                        action = self.sheets.upsert_article(
                            aid,
                            {
                                "review_status": detected,
                                "last_updated": format_sheet_timestamp(),
                            },
                            dry_run=dry_run,
                            existing_records=records,
                        )
                        if dry_run:
                            self.db.add_log(
                                self.name,
                                "DRY_RUN",
                                f"[DRY-RUN] Artikel {aid}: review_status akan diubah '{current_status}' → '{detected}' ({action}).",
                            )
                        updated += 1
                except Exception as exc:
                    errors += 1
                    shot = self.safe_screenshot(active_page)
                    self.db.add_log(
                        self.name,
                        "ERROR",
                        f"Gagal cek progres artikel {aid}: {exc}",
                        screenshot_path=shot,
                    )

        prefix = "[DRY-RUN] " if dry_run else ""
        return AgentRunResult(
            summary=f"{prefix}Memeriksa {len(targets)} naskah; {updated} pembaruan review_status.",
            processed=updated,
            errors=errors,
        )
