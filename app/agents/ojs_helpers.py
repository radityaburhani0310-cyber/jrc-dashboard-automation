"""Shared OJS 3 UI navigation, stage progression, and scraping helpers."""

import re
from typing import Any, Optional

from playwright.sync_api import Page

STAGE_PRIORITY: dict[str, int] = {
    "": 0,
    "Initial Review": 1,
    "Peer-Review": 2,
    "Revision": 2,
    "Copyedit": 3,
    "Published": 4,
    "Declined": 4,
}


def should_promote_stage(current_stage: str, target_stage: str) -> bool:
    """Return True only when moving forward in editorial lifecycle (never downgrade)."""
    cur_rank = STAGE_PRIORITY.get((current_stage or "").strip(), 0)
    tgt_rank = STAGE_PRIORITY.get((target_stage or "").strip(), 0)
    return tgt_rank > cur_rank


_SCRAPE_STAGE_ITEMS_JS = """
([badgeClass, badgeTextPrefix]) => {
  const summaries = Array.from(document.querySelectorAll('.pkpListPanelItem__summary'));
  const visible = summaries.filter(el => el.offsetParent !== null);
  return visible
    .filter(el => {
      const stageBox = el.querySelector('.pkpListPanelItem--submission__stage');
      const badge = stageBox ? stageBox.querySelector('.pkpBadge') : null;
      if (badgeTextPrefix) {
        return Boolean(badge && badge.innerText.trim().toLowerCase().startsWith(badgeTextPrefix.toLowerCase()));
      }
      if (badgeClass) {
        if (!badge) return true;
        return badge.classList.contains(badgeClass);
      }
      return false;
    })
    .map(el => {
      const idEl = el.querySelector('.pkpListPanelItem--submission__id');
      const authorEl = el.querySelector('.pkpListPanelItem--submission__author');
      const titleEl = el.querySelector('.pkpListPanelItem--submission__title');
      const actEl = el.querySelector('.pkpListPanelItem--submission__activity');
      return {
        raw_id: idEl ? idEl.innerText.trim() : '',
        author: authorEl ? authorEl.innerText.trim() : '',
        title: titleEl ? titleEl.innerText.trim() : '',
        activity: actEl ? actEl.innerText.trim() : ''
      };
    });
}
"""


def extract_digits(raw_text: str) -> str:
    match = re.search(r"\d+", raw_text or "")
    return match.group(0) if match else ""


def _open_submissions_tab(page: Page, tab_label: str) -> None:
    tab = page.locator(
        f"[role='tab']:has-text('{tab_label}'):visible, "
        f"button:has-text('{tab_label}'):visible, "
        f"a:has-text('{tab_label}'):visible"
    ).first
    tab.wait_for(state="visible", timeout=15000)
    tab.click()
    page.wait_for_timeout(1200)


def open_all_active_tab(page: Page) -> None:
    """Switch to 'All Active' tab on the OJS Submissions page."""
    _open_submissions_tab(page, "All Active")


def open_archives_tab(page: Page) -> None:
    """Switch to 'Archives' tab on the OJS Submissions page."""
    _open_submissions_tab(page, "Archives")


def filter_stage(page: Page, stage_name: str, badge_class: str) -> bool:
    """
    Open visible Filters sidebar under All Active and select exact stage filter.
    Waits for OJS _submissions API response so both populated and empty stages resolve cleanly.
    """
    filters_btn = page.locator("button:has-text('Filters'):visible").first
    filters_btn.wait_for(state="visible", timeout=10000)

    if page.locator("button.pkpFilter__label[tabindex='0']:visible").count() == 0:
        filters_btn.click()
        page.wait_for_timeout(600)

    already_active = page.evaluate(
        """(targetName) => {
            const btns = Array.from(document.querySelectorAll("button.pkpFilter__label[tabindex='0']"))
                .filter(el => el.offsetParent !== null);
            const target = btns.find(el => el.innerText.trim() === targetName);
            if (!target) return 'missing';
            return target.classList.contains('-isActive') ? 'active' : 'inactive';
        }""",
        stage_name,
    )
    if already_active == "missing":
        raise RuntimeError(f"Tombol filter stage '{stage_name}' tidak ditemukan di OJS.")

    if already_active == "inactive":
        with page.expect_response(
            lambda r: "_submissions" in r.url and "stageIds" in r.url,
            timeout=15000,
        ) as resp_info:
            page.evaluate(
                """(targetName) => {
                    const actives = Array.from(document.querySelectorAll("button.pkpFilter__label.-isActive[tabindex='0']"))
                        .filter(el => el.offsetParent !== null && el.innerText.trim() !== targetName);
                    for (const a of actives) a.click();
                    const btns = Array.from(document.querySelectorAll("button.pkpFilter__label[tabindex='0']"))
                        .filter(el => el.offsetParent !== null);
                    const target = btns.find(el => el.innerText.trim() === targetName);
                    if (target) target.click();
                }""",
                stage_name,
            )
        try:
            data = resp_info.value.json()
            if int(data.get("itemsMax", 0)) == 0:
                return False
        except Exception:
            pass

    page.wait_for_function(
        """([targetName, badgeCls]) => {
            const btns = Array.from(document.querySelectorAll("button.pkpFilter__label.-isActive[tabindex='0']"));
            const active = btns.find(el => el.innerText.trim() === targetName);
            if (!active) return false;
            const visibleSummaries = Array.from(document.querySelectorAll('.pkpListPanelItem__summary'))
                .filter(el => el.offsetParent !== null);
            if (visibleSummaries.length === 0) return false;
            const hasWrongStage = visibleSummaries.some(el => {
                const badge = el.querySelector('.pkpListPanelItem--submission__stage .pkpBadge');
                return badge && !badge.classList.contains(badgeCls);
            });
            return !hasWrongStage;
        }""",
        arg=[stage_name, badge_class],
        timeout=15000,
    )
    page.wait_for_timeout(600)
    return True


def filter_stage_submission(page: Page) -> None:
    """Backward-compatible wrapper to select Stage: Submission."""
    filter_stage(page, "Submission", "pkpBadge--submission")


def _paginate_and_scrape(
    page: Page,
    *,
    badge_class: str,
    badge_text_prefix: str = "",
    max_pages: Optional[int] = None,
) -> list[dict[str, Any]]:
    collected: dict[str, dict[str, Any]] = {}
    seen_signatures: set[tuple[str, ...]] = set()
    pages_visited = 0

    while True:
        pages_visited += 1
        raw_items = page.evaluate(_SCRAPE_STAGE_ITEMS_JS, [badge_class, badge_text_prefix])
        page_items: list[dict[str, Any]] = []
        for raw in raw_items:
            aid = extract_digits(raw.get("raw_id", ""))
            if aid:
                page_items.append(
                    {
                        "article_id": aid,
                        "author": (raw.get("author") or "").strip(),
                        "title": (raw.get("title") or "").strip(),
                        "activity": (raw.get("activity") or "").strip(),
                    }
                )

        # Signature across all visible summaries (even if filtered out by badge_text_prefix)
        all_vis_ids = tuple(
            extract_digits(t)
            for t in page.evaluate(
                """() => Array.from(document.querySelectorAll('.pkpListPanelItem__summary'))
                    .filter(el => el.offsetParent !== null)
                    .map(el => (el.querySelector('.pkpListPanelItem--submission__id')?.innerText || ''))"""
            )
        )
        if all_vis_ids and all_vis_ids in seen_signatures:
            break
        if all_vis_ids:
            seen_signatures.add(all_vis_ids)

        for item in page_items:
            if item["article_id"] not in collected:
                collected[item["article_id"]] = item

        if max_pages is not None and pages_visited >= max_pages:
            break

        next_btn = page.locator(
            "button:has-text('Next page'):visible, a:has-text('Next page'):visible"
        ).first
        if next_btn.count() == 0 or not next_btn.is_visible() or not next_btn.is_enabled():
            break

        prev_first_id = all_vis_ids[0] if all_vis_ids else ""
        modal = page.locator(".pkp_modal.is_visible").first
        if modal.count() > 0:
            modal_text = (modal.inner_text() or "").strip()
            raise RuntimeError(f"Popup OJS menghalangi halaman: {modal_text or 'Modal terbuka'}")

        page.wait_for_timeout(2200)
        next_btn.click()
        try:
            page.wait_for_function(
                """(prevId) => {
                    if (document.querySelector('.pkp_modal.is_visible')) return true;
                    const nodes = Array.from(document.querySelectorAll('.pkpListPanelItem__summary'))
                        .filter(el => el.offsetParent !== null);
                    if (nodes.length === 0) return false;
                    const idEl = nodes[0].querySelector('.pkpListPanelItem--submission__id');
                    const match = (idEl ? idEl.innerText : '').match(/\\d+/);
                    return match ? match[0] !== prevId : false;
                }""",
                arg=prev_first_id,
                timeout=12000,
            )
        except Exception:
            break

        if page.locator(".pkp_modal.is_visible").count() > 0:
            modal_text = (page.locator(".pkp_modal.is_visible").first.inner_text() or "").strip()
            raise RuntimeError(f"Popup error OJS muncul saat pindah halaman: {modal_text}")
        page.wait_for_timeout(800)

    return list(collected.values())


def scrape_stage_pages(
    page: Page,
    *,
    stage_name: str,
    badge_class: str,
    max_pages: Optional[int] = None,
) -> list[dict[str, Any]]:
    """Scrape pagination pages under All Active -> Filters -> <stage_name>."""
    open_all_active_tab(page)
    enabled = filter_stage(page, stage_name, badge_class)
    if not enabled:
        return []
    return _paginate_and_scrape(page, badge_class=badge_class, max_pages=max_pages)


def scrape_archives_declined(page: Page, *, max_pages: int = 3) -> list[dict[str, Any]]:
    """Scrape recent Declined papers from the OJS Archives tab (bounded by max_pages for WAF safety)."""
    open_archives_tab(page)
    return _paginate_and_scrape(
        page,
        badge_class="",
        badge_text_prefix="Declined",
        max_pages=max_pages,
    )


def search_and_open_article(page: Page, article_id: str) -> bool:
    """
    Search for article_id in the visible All Active search bar and open its workflow page.
    Returns True if found and opened, False otherwise.
    """
    open_all_active_tab(page)

    search_input = page.locator(
        "input.pkpSearch__input:visible, input[type='search']:visible, input[placeholder*='Search']:visible"
    ).first
    search_input.wait_for(state="visible", timeout=10000)
    search_input.fill("")
    search_input.fill(str(article_id))
    search_input.press("Enter")
    page.wait_for_timeout(1500)

    row = page.locator(
        f".pkpListPanelItem__summary:visible:has-text('{article_id}'), "
        f".pkpListPanelItem--submission:visible:has-text('{article_id}'), "
        f".listPanel__item:visible:has-text('{article_id}')"
    ).first
    if row.count() == 0:
        return False

    view_link = row.locator("a.pkpListPanelItem--submission__link, a").first
    if view_link.count() > 0:
        view_link.click()
    else:
        row.click()
    page.wait_for_load_state("domcontentloaded")
    page.wait_for_timeout(1200)
    return True
