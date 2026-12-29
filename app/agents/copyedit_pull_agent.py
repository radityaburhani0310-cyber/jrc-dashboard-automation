"""Agent 3: Copyedit Crawler — tarik data naskah pada tahap Copyediting dari OJS ke DB_Tracking."""

from app.agents.base import AgentRunResult, BaseAgent
from app.agents.ojs_helpers import scrape_stage_pages, should_promote_stage
from app.core.sheets_client import format_sheet_timestamp


class CopyeditPullAgent(BaseAgent):
    name = "copyedit_pull"

    def execute(self, *, dry_run: bool) -> AgentRunResult:
        existing_records = self.sheets.fetch_all_records()
        by_id = {str(r["article_id"]): r for r in existing_records}

        with self.ojs.open_authenticated_page() as (_, page):
            try:
                self.db.set_ojs_session_status("Session Active")
                scraped = scrape_stage_pages(
                    page,
                    stage_name="Copyediting",
                    badge_class="pkpBadge--copyediting",
                )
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
        upsert_items: list[tuple[str, dict]] = []
        inserted_count = 0
        updated_count = 0

        for item in scraped:
            aid = item["article_id"]
            existing = by_id.get(aid)

            if existing is None:
                payload = {
                    "title": item["title"],
                    "author": item["author"],
                    "current_stage": "Copyedit",
                    "initial_decision": "Send to Review",
                    "ojs_synced": True,
                    "pub_status": "Copyediting",
                    "last_updated": ts,
                }
                upsert_items.append((aid, payload))
                by_id[aid] = payload
                inserted_count += 1
            else:
                updates: dict = {}
                cur_stage = existing.get("current_stage", "")
                if should_promote_stage(cur_stage, "Copyedit"):
                    updates["current_stage"] = "Copyedit"
                if not existing.get("ojs_synced"):
                    updates["ojs_synced"] = True
                if not (existing.get("pub_status") or "").strip():
                    updates["pub_status"] = "Copyediting"

                if updates:
                    updates["last_updated"] = ts
                    upsert_items.append((aid, updates))
                    updated_count += 1

        processed = self.sheets.upsert_many(
            upsert_items,
            dry_run=dry_run,
            existing_records=existing_records,
        )

        prefix = "[DRY-RUN] " if dry_run else ""
        return AgentRunResult(
            summary=(
                f"{prefix}Ditemukan {len(scraped)} naskah di OJS Copyediting; "
                f"{inserted_count} baru + {updated_count} diperbarui ke DB_Tracking ({processed} baris)."
            ),
            processed=processed,
        )
