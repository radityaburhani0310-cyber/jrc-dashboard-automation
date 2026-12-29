"""Application configuration and JRC domain constants."""

from functools import lru_cache
from pathlib import Path
from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parents[2]

# Google Sheets Architecture
DB_TRACKING_TAB = "DB_Tracking"
READONLY_TABS = frozenset({"Active_Board"})

DB_TRACKING_HEADERS: tuple[str, ...] = (
    "article_id",
    "title",
    "author",
    "editor",
    "current_stage",
    "initial_check",
    "initial_decision",
    "ojs_synced",
    "reviewer_1",
    "reviewer_2",
    "reviewer_3",
    "extra_reviewers",
    "review_status",
    "apc_status",
    "apc_ref",
    "pub_status",
    "last_updated",
    "notes",
)

# Official Section Editors (Column D - Strict exact match)
OFFICIAL_SECTION_EDITORS: tuple[str, ...] = (
    "Prof. Ir. Slamet Riyadi, S.T., M.Sc., Ph.D.",
    "Ir. Karisma Trinanda Putra., S.ST., M.T., Ph.D",
    "Rama Okta Wiyagi, S.T., M.Eng., Ph.D.",
    "Cahya Damarjati, S.T., M.Eng., Ph.D.",
    "Toha Ardi Nugraha, S.T., M.Eng., Ph.D.",
    "Faaris Mujaahid, B.Eng., M.Sc.",
    "Tri Andi, S.T., M.Kom.",
)

# Official Reviewers (Columns I, J, K - Without academic titles)
OFFICIAL_REVIEWERS: tuple[str, ...] = (
    "Aris Rakhmadi",
    "Andi Abdul Halik Lateko",
    "Thorikul Huda",
    "Hasan Zidni",
    "Widi Hastomo Adi Saputro",
    "Mariana Syamsudin",
    "Sunneng Sandino Berutu",
    "Eko Fajar Cahyadi",
    "Anis Rahmawati Amna",
    "Hariyadi",
    "Hetty Rohayani",
    "Yeni Dwi Rahayu",
    "Agus Eko Minarno",
)

VALID_CURRENT_STAGES: tuple[str, ...] = (
    "Initial Review",
    "Peer-Review",
    "Revision",
    "Copyedit",
    "Published",
    "Declined",
)

VALID_INITIAL_CHECKS: tuple[str, ...] = (
    "Pass",
    "Minor Format",
    "Out of Scope",
    "Low Novelty",
)

VALID_INITIAL_DECISIONS: tuple[str, ...] = (
    "Pending",
    "Send to Review",
    "Declined",
)

VALID_REVIEW_STATUSES: tuple[str, ...] = (
    "Assigned",
    "Review Done",
    "Rev Requested",
    "Rev Submitted",
    "Editor Checked",
    "Accepted",
    "Rejected",
)

VALID_APC_STATUSES: tuple[str, ...] = (
    "Not Billed",
    "Invoiced",
    "Confirmed",
    "Paid",
    "Waived",
)

VALID_PUB_STATUSES: tuple[str, ...] = (
    "Queue",
    "Copyediting",
    "Layout",
    "Issue X",
    "Published",
)

TIMESTAMP_FORMAT = "%Y-%m-%d %H:%M"


class Settings(BaseSettings):
    """Runtime settings loaded from environment variables / .env file."""

    model_config = SettingsConfigDict(
        env_file=str(BASE_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # OJS
    ojs_base_url: str = "https://journal.umy.ac.id/index.php/jrc"
    ojs_login_url: str = "https://journal.umy.ac.id/index.php/jrc/login"
    ojs_submissions_url: str = "https://journal.umy.ac.id/index.php/jrc/submissions"
    ojs_username: str = ""
    ojs_password: str = ""

    # Google Sheets
    google_spreadsheet_id: str = "1bwX8aeXLDPdo3Q5gcGxk9rJ_OCFIKrPKJXaNUaT3oCU"
    google_service_account_json: Path = BASE_DIR / "credentials" / "service_account.json"
    google_apps_script_url: str = ""
    google_apps_script_token: str = ""

    # Storage
    data_dir: Path = BASE_DIR / "data"
    sqlite_db_path: Path = BASE_DIR / "data" / "jrc_automation.db"
    storage_state_path: Path = BASE_DIR / "data" / "storage_state.json"
    screenshots_dir: Path = BASE_DIR / "data" / "screenshots"

    # Automation
    default_dry_run: bool = True
    playwright_headless: bool = True
    playwright_channel: str = ""
    playwright_user_agent: str = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    )
    playwright_timeout_ms: int = 30000

    # Server
    app_host: str = "127.0.0.1"
    app_port: int = 8000
    log_level: str = "INFO"

    def ensure_directories(self) -> None:
        """Ensure required local runtime directories exist."""
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.screenshots_dir.mkdir(parents=True, exist_ok=True)
        self.sqlite_db_path.parent.mkdir(parents=True, exist_ok=True)


@lru_cache
def get_settings() -> Settings:
    """Return cached settings instance with ensured directories."""
    settings = Settings()
    settings.ensure_directories()
    return settings
