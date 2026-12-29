"""Agent 3: Eksekusi Send to Review atau Declined di OJS berdasarkan initial_decision."""

from typing import Optional

from playwright.sync_api import Page

from app.agents.base import AgentRunResult, BaseAgent
from app.agents.ojs_helpers import search_and_open_article
from app.core.sheets_client import format_sheet_timestamp


class PeerReviewDecisionAgent(BaseAgent):
    name = "peer_review_decision"

    @staticmethod
    def _execute_decision_in_ojs(page: Page, decision: str) -> None:
        """
        Execute 'Send to Review' or 'Decline Submission' in OJS workflow.
        NOTE: Selector modal konfirmasi OJS perlu diverifikasi saat live run pertama.
        """
        if decision == "Send to Review":
            btn = page.locator(
                "a:has-text('Send to Review'), button:has-text('Send to Review')"
            ).first
        elif decision == "Declined":
            btn = page.locator(
                "a:has-text('Decline Submission'), button:has-text('Decline Submission'), a:has-text('Decline')"
            ).first
        else:
            raise ValueError(f"Keputusan tidak valid: {decision}")

        btn.wait_for(state="visible", timeout=10000)
        btn.click()
        page.wait_for_timeout(1000)

        confirm_btn = page.locator(
            ".pkp_modal button:has-text('Send to Review'), "
            ".pkp_modal button:has-text('Record Editorial Decision'), "
            ".pkp_modal button[type='submit']"
        ).first
        if confirm_btn.count() > 0:
            confirm_btn.click()
            page.wait_for_timeout(1500)

    def execute(self, *, dry_run: bool) -> AgentRunResult:
        records = self.sheets.fetch_all_records()
        candidates = []
        for row in records:
            aid = str(row["article_id"])
            decision = row.get("initial_decision", "")
            if row.get("current_stage") != "Initial Review":
                continue
            if decision not in ("Send to Review", "Declined"):
                continue
            state = self.db.get_article_state(aid)
            if not state.decision_sent:
                candidates.append(row)

        if not candidates:
            return AgentRunResult(summary="Tidak ada naskah dengan initial_decision siap dieksekusi.")

        if dry_run:
            for row in candidates:
                target_stage = "Peer-Review" if row["initial_decision"] == "Send to Review" else "Declined"
                self.db.add_log(
                    self.name,
                    "DRY_RUN",
                    f"[DRY-RUN] Artikel {row['article_id']}: eksekusi '{row['initial_decision']}' → current_stage='{target_stage}'.",
                )
            return AgentRunResult(
                summary=f"[DRY-RUN] {len(candidates)} naskah siap dieksekusi keputusannya.",
                processed=len(candidates),
            )

        processed = 0
        active_page: Optional[Page] = None
        with self.ojs.open_authenticated_page() as (_, page):
            active_page = page
            self.db.set_ojs_session_status("Session Active")
            for row in candidates:
                aid = str(row["article_id"])
                decision = row["initial_decision"]
                target_stage = "Peer-Review" if decision == "Send to Review" else "Declined"
                try:
                    if not search_and_open_article(page, aid):
                        raise RuntimeError(f"Artikel {aid} tidak ditemukan di OJS All Active.")
                    self._execute_decision_in_ojs(page, decision)
                    self.db.upsert_article_state(aid, decision_sent=True, last_error="")
                    self.sheets.upsert_article(
                        aid,
                        {
                            "current_stage": target_stage,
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
                        f"Gagal eksekusi decision '{decision}' artikel {aid}: {exc}",
                        screenshot_path=shot,
                    )

        return AgentRunResult(
            summary=f"Berhasil eksekusi decision untuk {processed}/{len(candidates)} naskah.",
            processed=processed,
            errors=len(candidates) - processed,
        )
