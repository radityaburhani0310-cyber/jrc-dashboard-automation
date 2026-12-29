"""Shared Playwright OJS Session Manager with storage_state.json and bot-check handling."""

from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Iterator, Optional, Tuple

from playwright.sync_api import BrowserContext, Page, sync_playwright

from app.core.config import Settings

BOT_CHALLENGE_MARKERS = (
    "performing security verification",
    "are you a robot",
    "are you bot",
    "just a moment",
    "cf-turnstile",
    "verify you are human",
    "security block",
    "your request was blocked",
    "violation of web application firewall",
)


class SessionExpiredError(RuntimeError):
    """Raised when OJS session is missing, expired, or blocked by bot verification."""


class OJSSessionManager:
    """Manages a single shared Playwright storage_state.json for all OJS agents."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.storage_state_path = Path(settings.storage_state_path)
        self.screenshots_dir = Path(settings.screenshots_dir)
        self.screenshots_dir.mkdir(parents=True, exist_ok=True)
        self.storage_state_path.parent.mkdir(parents=True, exist_ok=True)

    def has_storage_state(self) -> bool:
        return self.storage_state_path.exists() and self.storage_state_path.stat().st_size > 2

    @staticmethod
    def is_bot_challenge(page: Page) -> bool:
        title = (page.title() or "").lower()
        try:
            body_text = (page.locator("body").inner_text(timeout=3000) or "").lower()
        except Exception:
            body_text = ""
        combined = f"{title}\n{body_text}"
        return any(marker in combined for marker in BOT_CHALLENGE_MARKERS)

    @staticmethod
    def _is_logged_in_jrc_url(url: str) -> bool:
        lower = (url or "").lower()
        return (
            "journal.umy.ac.id" in lower
            and "/jrc" in lower
            and "/login" not in lower
        )

    @staticmethod
    def is_login_page(page: Page) -> bool:
        url = (page.url or "").lower()
        if "/login" in url:
            return True
        return page.locator("input[name='username'], input#username").count() > 0

    def capture_error_screenshot(self, page: Page, agent_name: str) -> str:
        """Save an error screenshot and return its filename relative to screenshots_dir."""
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        filename = f"{agent_name}_{ts}.png"
        target = self.screenshots_dir / filename
        page.screenshot(path=str(target), full_page=True)
        return filename

    def _context_kwargs(self, *, use_storage: bool = False) -> dict:
        """Build consistent BrowserContext kwargs so OJS User-Agent never changes across runs."""
        kwargs: dict = {
            "viewport": {"width": 1366, "height": 900},
            "user_agent": self.settings.playwright_user_agent,
        }
        if use_storage:
            kwargs["storage_state"] = str(self.storage_state_path)
        return kwargs

    def _prefill_login_form(self, page: Page, *, only_if_empty: bool = False) -> None:
        username_loc = page.locator("input[name='username']").first
        if self.settings.ojs_username and username_loc.count() > 0:
            if not only_if_empty or not (username_loc.input_value() or "").strip():
                username_loc.fill(self.settings.ojs_username)
        password_loc = page.locator("input[name='password']").first
        if self.settings.ojs_password and password_loc.count() > 0:
            if not only_if_empty or not (password_loc.input_value() or ""):
                password_loc.fill(self.settings.ojs_password)
        remember = page.locator("input[name='remember']")
        if remember.count() > 0 and not remember.first.is_checked():
            remember.first.check()

    def _try_auto_relogin(self, page: Page) -> bool:
        """
        If redirected to OJS /login without a Cloudflare bot challenge and credentials are set,
        attempt a normal form submit with 'Keep me logged in' checked.
        Never attempts to solve or bypass any CAPTCHA/bot challenge.
        """
        if not (self.settings.ojs_username and self.settings.ojs_password):
            return False
        if self.is_bot_challenge(page) or not self.is_login_page(page):
            return False

        self._prefill_login_form(page)
        submit_btn = page.locator("button[type='submit'], button.submit").first
        if submit_btn.count() == 0:
            return False
        submit_btn.click()
        page.wait_for_load_state("domcontentloaded")
        page.wait_for_timeout(1500)

        if self.is_bot_challenge(page) or self.is_login_page(page):
            return False

        page.goto(self.settings.ojs_submissions_url, wait_until="domcontentloaded")
        page.wait_for_timeout(1500)
        return not self.is_bot_challenge(page) and not self.is_login_page(page)

    @contextmanager
    def open_authenticated_page(self, *, headless: Optional[bool] = None) -> Iterator[Tuple[BrowserContext, Page]]:
        """
        Open a Playwright context using shared storage_state.json and navigate directly
        to OJS Submissions URL (bypassing post-login homepage variations).
        Raises SessionExpiredError if login/bot challenge is detected.
        """
        if not self.has_storage_state():
            raise SessionExpiredError(
                "Session Expired — Perlu Re-login (storage_state.json belum tersedia)."
            )

        use_headless = self.settings.playwright_headless if headless is None else headless
        launch_kwargs = self._build_launch_kwargs(headless=use_headless)

        with sync_playwright() as pw:
            browser = self._launch_chromium(pw, launch_kwargs)
            context = browser.new_context(**self._context_kwargs(use_storage=True))
            page = context.new_page()
            page.set_default_timeout(self.settings.playwright_timeout_ms)
            try:
                page.goto(self.settings.ojs_submissions_url, wait_until="domcontentloaded")
                page.wait_for_timeout(1500)

                if self.is_bot_challenge(page):
                    shot = self.capture_error_screenshot(page, "session_security_block")
                    raise SessionExpiredError(
                        f"Akses OJS ditahan oleh Security Check / WAF ({shot}) — hentikan eksekusi sementara dan cek di browser."
                    )

                if self.is_login_page(page):
                    if not self._try_auto_relogin(page):
                        self.capture_error_screenshot(page, "session_expired")
                        raise SessionExpiredError("Session Expired — Perlu Re-login")

                # Persist refreshed OJS/Cloudflare cookies after successful access
                context.storage_state(path=str(self.storage_state_path))
                yield context, page
                context.storage_state(path=str(self.storage_state_path))
            finally:
                context.close()
                browser.close()

    def check_session_status(self) -> str:
        """Verify whether saved storage_state.json still grants access to OJS Submissions."""
        if not self.has_storage_state():
            return "Session Expired — Perlu Re-login"
        try:
            with self.open_authenticated_page(headless=True) as (_, page):
                if "/submissions" in (page.url or "").lower():
                    return "Session Active"
                return "Session Expired — Perlu Re-login"
        except SessionExpiredError:
            return "Session Expired — Perlu Re-login"
        except Exception as exc:
            return f"Session Check Error: {exc}"

    def _build_launch_kwargs(self, *, headless: bool) -> dict:
        kwargs: dict = {
            "headless": headless,
            "args": ["--disable-blink-features=AutomationControlled"],
        }
        if self.settings.playwright_channel:
            kwargs["channel"] = self.settings.playwright_channel
        return kwargs

    @staticmethod
    def _launch_chromium(pw, launch_kwargs: dict):
        try:
            return pw.chromium.launch(**launch_kwargs)
        except Exception:
            if "channel" not in launch_kwargs:
                for fallback_channel in ("chrome", "msedge"):
                    try:
                        return pw.chromium.launch(**launch_kwargs, channel=fallback_channel)
                    except Exception:
                        continue
            raise

    def launch_interactive_login(self, wait_timeout_seconds: int = 180) -> str:
        """
        Open a non-headless browser at OJS_LOGIN_URL so the human operator can pass
        Cloudflare 'Are you Bot?' verification and log in, then save storage_state.json.
        """
        launch_kwargs = self._build_launch_kwargs(headless=False)
        with sync_playwright() as pw:
            browser = self._launch_chromium(pw, launch_kwargs)
            context = browser.new_context(**self._context_kwargs(use_storage=False))
            page = context.new_page()
            try:
                page.goto(self.settings.ojs_login_url, wait_until="domcontentloaded")
                self._prefill_login_form(page)

                prefilled_after_challenge = False
                deadline = datetime.now().timestamp() + wait_timeout_seconds
                while datetime.now().timestamp() < deadline:
                    current_url = (page.url or "").lower()
                    if not prefilled_after_challenge and not self.is_bot_challenge(page) and self.is_login_page(page):
                        self._prefill_login_form(page, only_if_empty=True)
                        prefilled_after_challenge = True
                    # Logged in if redirected away from /login and not on Cloudflare challenge
                    if (
                        self._is_logged_in_jrc_url(current_url)
                        and not self.is_bot_challenge(page)
                        and not self.is_login_page(page)
                    ):
                        if "/submissions" not in current_url:
                            page.goto(self.settings.ojs_submissions_url, wait_until="domcontentloaded")
                            page.wait_for_timeout(1200)
                        if not self.is_login_page(page) and not self.is_bot_challenge(page):
                            context.storage_state(path=str(self.storage_state_path))
                            return "Session Active"
                    page.wait_for_timeout(1000)

                raise SessionExpiredError(
                    "Interactive login timeout — silakan ulangi dan selesaikan login OJS."
                )
            finally:
                context.close()
                browser.close()
