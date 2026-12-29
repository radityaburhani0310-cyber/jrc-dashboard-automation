"""Agent 4: Assign minimal 3 reviewer (+ extra_reviewers) di OJS."""

from typing import Optional

from playwright.sync_api import Page

from app.agents.base import AgentRunResult, BaseAgent
from app.agents.ojs_helpers import search_and_open_article
from app.core.sheets_client import format_sheet_timestamp


def collect_reviewers_from_row(row: dict) -> list[str]:
    """Extract reviewer_1..3 plus comma/semicolon-separated extra_reviewers."""
    reviewers = [
        (row.get("reviewer_1") or "").strip(),
        (row.get("reviewer_2") or "").strip(),
        (row.get("reviewer_3") or "").strip(),
    ]
    extra_raw = (row.get("extra_reviewers") or "").strip()
    if extra_raw:
        for part in extra_raw.replace(";", ",").split(","):
            name = part.strip()
            if name:
                reviewers.append(name)
    return [r for r in reviewers if r]


class AssignReviewerAgent(BaseAgent):
    name = "assign_reviewer"

    @staticmethod
    def _assign_single_reviewer(page: Page, reviewer_name: str) -> None:
        """
        Click Add Reviewer in OJS Review stage and select reviewer_name.
        NOTE: Selector modal Add Reviewer OJS perlu diverifikasi saat live run pertama.
        """
        add_btn = page.locator("a:has-text('Add Reviewer'), button:has-text('Add Reviewer')").first
        add_btn.wait_for(state="visible", timeout=10000)
        add_btn.click()
        page.wait_for_timeout(1000)

        search_input = page.locator(".pkp_modal input[type='search'], .pkp_modal input[type='text']").first
        if search_input.count() > 0:
            search_input.fill(reviewer_name)
            search_input.press("Enter")
            page.wait_for_timeout(1000)

        select_btn = page.locator(
            f".pkp_modal tr:has-text('{reviewer_name}') a:has-text('Select Reviewer'), "
            f".pkp_modal .listPanel__item:has-text('{reviewer_name}') button:has-text('Select')"
        ).first
        select_btn.wait_for(state="visible", timeout=10000)
        select_btn.click()
        page.wait_for_timeout(800)

        confirm_btn = page.locator(
            ".pkp_modal button:has-text('Add Reviewer'), .pkp_modal button[type='submit']"
        ).first
        confirm_btn.click()
        page.wait_for_timeout(1200)

    def execute(self, *, dry_run: bool) -> AgentRunResult:
        records = self.sheets.fetch_all_records()
        candidates = []
        for row in records:
            aid = str(row["article_id"])
            if row.get("current_stage") != "Peer-Review":
                continue
            if (row.get("review_status") or "").strip():
                continue
            if not (
                (row.get("reviewer_1") or "").strip()
                and (row.get("reviewer_2") or "").strip()
                and (row.get("reviewer_3") or "").strip()
            ):
                continue
            state = self.db.get_article_state(aid)
            if not state.reviewers_assigned:
                candidates.append(row)

        if not candidates:
            return AgentRunResult(summary="Tidak ada naskah yang memenuhi syarat Assign Reviewer (min. 3 reviewer).")

        if dry_run:
            for row in candidates:
                revs = collect_reviewers_from_row(row)
                self.db.add_log(
                    self.name,
                    "DRY_RUN",
                    f"[DRY-RUN] Artikel {row['article_id']}: akan assign {len(revs)} reviewer ({', '.join(revs)}) → review_status='Assigned'.",
                )
            return AgentRunResult(
                summary=f"[DRY-RUN] {len(candidates)} naskah siap di-assign reviewer.",
                processed=len(candidates),
            )

        processed = 0
        active_page: Optional[Page] = None
        with self.ojs.open_authenticated_page() as (_, page):
            active_page = page
            self.db.set_ojs_session_status("Session Active")
            for row in candidates:
                aid = str(row["article_id"])
                reviewers = collect_reviewers_from_row(row)
                try:
                    if not search_and_open_article(page, aid):
                        raise RuntimeError(f"Artikel {aid} tidak ditemukan di OJS All Active.")
                    for rev in reviewers:
                        self._assign_single_reviewer(page, rev)
                    self.db.upsert_article_state(aid, reviewers_assigned=True, last_error="")
                    self.sheets.upsert_article(
                        aid,
                        {
                            "review_status": "Assigned",
                            "last_updated": format_sheet_timestamp(),
                        },
                        dry_run=False,
                        existing_records=records,
                    )
                    processed += 1
                except Exception as exc:
                    shot = self.safe_screenshot(active_page)
                    self.db.upsert_article_state(aid, last_error=str(exc))
                    self.db.add_log(
                        self.name,
                        "ERROR",
                        f"Gagal assign reviewer artikel {aid}: {exc}",
                        screenshot_path=shot,
                    )

        return AgentRunResult(
            summary=f"Berhasil assign reviewer untuk {processed}/{len(candidates)} naskah.",
            processed=processed,
            errors=len(candidates) - processed,
        )
