"""Agent 6: Tarik data naskah pada tahap Review (Peer-Review) dari OJS ke DB_Tracking."""

from app.agents.base import AgentRunResult, BaseAgent
from app.agents.ojs_helpers import scrape_stage_pages, should_promote_stage
from app.core.sheets_client import format_sheet_timestamp


def infer_review_status(activity_text: str) -> str:
    """Map OJS Review list activity notice into valid DB_Tracking review_status."""
    text = (activity_text or "").lower()
    if not text or "waiting for reviewers to be assigned" in text:
        return ""
    if "revisions have been submitted" in text:
        return "Rev Submitted"
    if "revisions have been requested" in text:
        return "Rev Requested"
    if "new reviews have been submitted" in text or "all reviews are in" in text:
        return "Review Done"
    if "reviews" in text or "reviewers" in text:
        return "Assigned"
    return ""


class PeerReviewPullAgent(BaseAgent):
    name = "peer_review_pull"

    def execute(self, *, dry_run: bool) -> AgentRunResult:
        existing_records = self.sheets.fetch_all_records()
        by_id = {str(r["article_id"]): r for r in existing_records}

        with self.ojs.open_authenticated_page() as (_, page):
            try:
                self.db.set_ojs_session_status("Session Active")
                scraped = scrape_stage_pages(
                    page,
                    stage_name="Review",
                    badge_class="pkpBadge--review",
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
            inferred_status = infer_review_status(item.get("activity", ""))
            existing = by_id.get(aid)

            if existing is None:
                payload = {
                    "title": item["title"],
                    "author": item["author"],
                    "current_stage": "Peer-Review",
                    "initial_decision": "Send to Review",
                    "ojs_synced": True,
                    "last_updated": ts,
                }
                if inferred_status:
                    payload["review_status"] = inferred_status
                upsert_items.append((aid, payload))
                by_id[aid] = payload
                inserted_count += 1
            else:
                updates: dict = {}
                if should_promote_stage(existing.get("current_stage", ""), "Peer-Review"):
                    updates["current_stage"] = "Peer-Review"
                if not existing.get("ojs_synced"):
                    updates["ojs_synced"] = True
                if not (existing.get("review_status") or "").strip() and inferred_status:
                    updates["review_status"] = inferred_status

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
                f"{prefix}Ditemukan {len(scraped)} naskah di OJS Review; "
                f"{inserted_count} baru + {updated_count} diperbarui ke DB_Tracking ({processed} baris)."
            ),
            processed=processed,
        )
