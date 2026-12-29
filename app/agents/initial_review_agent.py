"""Agent 2: Assign Section Editor di OJS berdasarkan kolom editor di DB_Tracking."""

from typing import Optional

from playwright.sync_api import Page

from app.agents.base import AgentRunResult, BaseAgent
from app.agents.ojs_helpers import search_and_open_article
from app.core.config import OFFICIAL_SECTION_EDITORS
from app.core.sheets_client import format_sheet_timestamp


class InitialReviewAgent(BaseAgent):
    name = "initial_review"

    @staticmethod
    def _assign_editor_in_ojs(page: Page, editor_name: str) -> None:
        """
        Assign Section Editor inside OJS submission workflow page.
        NOTE: Selector UI internal halaman paper OJS perlu diverifikasi saat live run pertama.
        """
        assign_btn = page.locator(
            "a:has-text('Assign'), button:has-text('Assign')"
        ).first
        assign_btn.wait_for(state="visible", timeout=10000)
        assign_btn.click()
        page.wait_for_timeout(1000)

        # Cari nama editor pada modal Participants / Assign Editor OJS
        search_box = page.locator(".pkp_modal input[type='text'], .pkp_modal input[type='search']").first
        if search_box.count() > 0:
            # Gunakan kata inti nama tanpa gelar untuk pencarian fleksibel di OJS
            core_name = editor_name.split(",")[0].replace("Prof.", "").replace("Ir.", "").strip()
            search_box.fill(core_name)
            page.wait_for_timeout(800)

        option = page.locator(f".pkp_modal :text('{editor_name}')").first
        if option.count() == 0:
            core_name = editor_name.split(",")[0].replace("Prof.", "").replace("Ir.", "").strip()
            option = page.locator(f".pkp_modal :text('{core_name}')").first
        option.wait_for(state="visible", timeout=10000)
        option.click()

        submit_btn = page.locator(
            ".pkp_modal button[type='submit'], .pkp_modal button:has-text('OK')"
        ).first
        submit_btn.click()
        page.wait_for_timeout(1200)

    def execute(self, *, dry_run: bool) -> AgentRunResult:
        records = self.sheets.fetch_all_records()
        candidates = []
        for row in records:
            aid = str(row["article_id"])
            editor = row.get("editor", "")
            if row.get("current_stage") != "Initial Review" or not editor:
                continue
            if editor not in OFFICIAL_SECTION_EDITORS:
                self.db.add_log(
                    self.name,
                    "WARNING",
                    f"Artikel {aid}: editor '{editor}' tidak ada di daftar resmi.",
                )
                continue
            state = self.db.get_article_state(aid)
            if not state.editor_assigned:
                candidates.append(row)

        if not candidates:
            return AgentRunResult(summary="Tidak ada naskah yang perlu Assign Section Editor.")

        if dry_run:
            for row in candidates:
                self.db.add_log(
                    self.name,
                    "DRY_RUN",
                    f"[DRY-RUN] Akan assign Section Editor '{row['editor']}' ke artikel {row['article_id']} di OJS.",
                )
            return AgentRunResult(
                summary=f"[DRY-RUN] {len(candidates)} naskah siap di-assign Section Editor.",
                processed=len(candidates),
            )

        processed = 0
        active_page: Optional[Page] = None
        with self.ojs.open_authenticated_page() as (_, page):
            active_page = page
            self.db.set_ojs_session_status("Session Active")
            for row in candidates:
                aid = str(row["article_id"])
                editor = row["editor"]
                try:
                    if not search_and_open_article(page, aid):
                        raise RuntimeError(f"Artikel {aid} tidak ditemukan di OJS All Active.")
                    self._assign_editor_in_ojs(page, editor)
                    self.db.upsert_article_state(aid, editor_assigned=True, last_error="")
                    self.sheets.upsert_article(
                        aid,
                        {"ojs_synced": True, "last_updated": format_sheet_timestamp()},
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
                        f"Gagal assign editor untuk artikel {aid}: {exc}",
                        screenshot_path=shot,
                    )

        return AgentRunResult(
            summary=f"Berhasil assign Section Editor untuk {processed}/{len(candidates)} naskah.",
            processed=processed,
            errors=len(candidates) - processed,
        )
