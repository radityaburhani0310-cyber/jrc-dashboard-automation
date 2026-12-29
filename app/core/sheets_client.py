"""Google Sheets client restricted strictly to DB_Tracking Upsert operations."""

from datetime import datetime
from pathlib import Path
import time
from typing import Any, Optional

import gspread
import httpx
from google.oauth2.service_account import Credentials

from app.core.config import (
    DB_TRACKING_HEADERS,
    DB_TRACKING_TAB,
    OFFICIAL_SECTION_EDITORS,
    READONLY_TABS,
    TIMESTAMP_FORMAT,
    VALID_APC_STATUSES,
    VALID_CURRENT_STAGES,
    VALID_INITIAL_CHECKS,
    VALID_INITIAL_DECISIONS,
    VALID_PUB_STATUSES,
    VALID_REVIEW_STATUSES,
)

SCOPES = ["https://www.googleapis.com/auth/spreadsheets"]


class SheetValidationError(ValueError):
    """Raised when payload violates DB_Tracking schema or dropdown rules."""


def format_sheet_timestamp(dt: Optional[datetime] = None) -> str:
    """Format timestamp as required by DB_Tracking: YYYY-MM-DD HH:MM."""
    return (dt or datetime.now()).strftime(TIMESTAMP_FORMAT)


def normalize_ojs_synced(value: Any) -> bool:
    """Normalize Google Sheets checkbox boolean values."""
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().upper() == "TRUE"
    return bool(value)


def validate_record_fields(fields: dict[str, Any]) -> dict[str, Any]:
    """Validate and normalize fields against DB_Tracking rules."""
    unknown = set(fields.keys()) - set(DB_TRACKING_HEADERS)
    if unknown:
        raise SheetValidationError(f"Kolom tidak dikenal: {sorted(unknown)}")

    cleaned = dict(fields)

    if "article_id" in cleaned:
        cleaned["article_id"] = str(cleaned["article_id"]).strip()
        if not cleaned["article_id"]:
            raise SheetValidationError("article_id tidak boleh kosong.")

    if "editor" in cleaned and cleaned["editor"]:
        if cleaned["editor"] not in OFFICIAL_SECTION_EDITORS:
            raise SheetValidationError(
                f"Section Editor '{cleaned['editor']}' tidak sesuai daftar resmi."
            )

    enum_rules = (
        ("current_stage", VALID_CURRENT_STAGES),
        ("initial_check", VALID_INITIAL_CHECKS),
        ("initial_decision", VALID_INITIAL_DECISIONS),
        ("review_status", VALID_REVIEW_STATUSES),
        ("apc_status", VALID_APC_STATUSES),
        ("pub_status", VALID_PUB_STATUSES),
    )
    for col, allowed in enum_rules:
        val = cleaned.get(col)
        if val not in (None, "") and val not in allowed:
            raise SheetValidationError(
                f"Nilai '{val}' pada kolom '{col}' tidak valid. Pilihan: {allowed}"
            )

    if "ojs_synced" in cleaned and cleaned["ojs_synced"] != "":
        cleaned["ojs_synced"] = normalize_ojs_synced(cleaned["ojs_synced"])

    if "last_updated" in cleaned and cleaned["last_updated"]:
        try:
            datetime.strptime(str(cleaned["last_updated"]), TIMESTAMP_FORMAT)
        except ValueError as exc:
            raise SheetValidationError(
                f"Format last_updated harus YYYY-MM-DD HH:MM, ditemukan: {cleaned['last_updated']}"
            ) from exc

    return cleaned


class SheetsClient:
    """Client for reading and upserting rows in Report JRC -> DB_Tracking."""

    def __init__(
        self,
        spreadsheet_id: str,
        service_account_json: Path,
        worksheet: Optional[Any] = None,
        apps_script_url: str = "",
        apps_script_token: str = "",
        http_client: Optional[httpx.Client] = None,
    ) -> None:
        self.spreadsheet_id = spreadsheet_id
        self.service_account_json = Path(service_account_json)
        self._worksheet = worksheet
        self.apps_script_url = apps_script_url.strip()
        self.apps_script_token = apps_script_token.strip()
        self._http_client = http_client

    def _use_apps_script(self) -> bool:
        return bool(self.apps_script_url) and self._worksheet is None

    def _apps_script_request(self, method: str, payload: dict[str, Any]) -> dict[str, Any]:
        self._assert_writable_tab(DB_TRACKING_TAB)
        max_attempts = 3
        last_exc: Optional[Exception] = None

        for attempt in range(max_attempts):
            client = self._http_client or httpx.Client(
                follow_redirects=True,
                timeout=45.0,
                headers={"Connection": "close"},
            )
            close_after = self._http_client is None
            try:
                if method == "GET":
                    resp = client.get(
                        self.apps_script_url,
                        params={"token": self.apps_script_token, "tab": DB_TRACKING_TAB},
                    )
                else:
                    resp = client.post(
                        self.apps_script_url,
                        json={"token": self.apps_script_token, "tab": DB_TRACKING_TAB, **payload},
                    )
                resp.raise_for_status()
                data = resp.json()
                if not data.get("ok"):
                    raise RuntimeError(data.get("error") or "Error tidak diketahui dari Apps Script.")
                return data
            except (httpx.TransportError, OSError) as exc:
                last_exc = exc
                if attempt < max_attempts - 1:
                    time.sleep(0.6 * (2 ** attempt))
                    continue
                raise
            finally:
                if close_after:
                    client.close()

        raise RuntimeError(f"Koneksi Apps Script gagal: {last_exc}")

    @staticmethod
    def _assert_writable_tab(tab_name: str) -> None:
        if tab_name in READONLY_TABS or tab_name != DB_TRACKING_TAB:
            raise PermissionError(
                f"Akses ditolak: Agent hanya boleh membaca/menulis tab '{DB_TRACKING_TAB}', bukan '{tab_name}'."
            )

    def _get_worksheet(self, tab_name: str = DB_TRACKING_TAB) -> Any:
        self._assert_writable_tab(tab_name)
        if self._worksheet is not None:
            return self._worksheet

        if not self.service_account_json.exists():
            raise FileNotFoundError(
                f"File Google Service Account JSON tidak ditemukan: {self.service_account_json}"
            )

        creds = Credentials.from_service_account_file(str(self.service_account_json), scopes=SCOPES)
        client = gspread.authorize(creds)
        spreadsheet = client.open_by_key(self.spreadsheet_id)
        ws = spreadsheet.worksheet(DB_TRACKING_TAB)
        self._worksheet = ws
        return ws

    def verify_headers(self) -> list[str]:
        """Verify row 1 headers match A1:R1 schema."""
        ws = self._get_worksheet(DB_TRACKING_TAB)
        headers = ws.row_values(1)
        expected = list(DB_TRACKING_HEADERS)
        if headers[: len(expected)] != expected:
            raise SheetValidationError(
                f"Header DB_Tracking tidak sesuai blueprint. Diharapkan: {expected}, Aktual: {headers}"
            )
        return headers

    def fetch_all_records(self) -> list[dict[str, Any]]:
        """Fetch all rows from DB_Tracking keyed by header name (plus 1-based _row_number)."""
        if self._use_apps_script():
            data = self._apps_script_request("GET", {})
            all_values = data.get("values") or []
        else:
            ws = self._get_worksheet(DB_TRACKING_TAB)
            all_values = ws.get_all_values()
        if not all_values:
            return []

        headers = all_values[0]
        if headers[: len(DB_TRACKING_HEADERS)] != list(DB_TRACKING_HEADERS):
            raise SheetValidationError(
                f"Header DB_Tracking tidak sesuai blueprint: {headers}"
            )

        records: list[dict[str, Any]] = []
        for row_idx, row in enumerate(all_values[1:], start=2):
            padded = row + [""] * (len(DB_TRACKING_HEADERS) - len(row))
            item = {
                col: padded[idx].strip() if isinstance(padded[idx], str) else padded[idx]
                for idx, col in enumerate(DB_TRACKING_HEADERS)
            }
            if not item["article_id"]:
                continue
            item["ojs_synced"] = normalize_ojs_synced(item["ojs_synced"])
            item["_row_number"] = row_idx
            records.append(item)
        return records

    def _build_row_values(self, data: dict[str, Any]) -> list[Any]:
        row: list[Any] = []
        for col in DB_TRACKING_HEADERS:
            val = data.get(col, "")
            if col == "ojs_synced":
                val = bool(val) if val != "" else False
            row.append(val)
        return row

    def _find_first_empty_row(self, ws: Any) -> int:
        """Find first empty row (>= 2) in column A so pre-formatted checkboxes don't push rows down."""
        col_a = ws.col_values(1)
        for idx in range(2, len(col_a) + 1):
            if not str(col_a[idx - 1]).strip():
                return idx
        return max(len(col_a) + 1, 2)

    def upsert_article(
        self,
        article_id: str,
        updates: dict[str, Any],
        *,
        dry_run: bool = False,
        existing_records: Optional[list[dict[str, Any]]] = None,
    ) -> str:
        """
        Insert or update a row in DB_Tracking using article_id as Primary Key.
        Returns 'INSERT', 'UPDATE', 'DRY_RUN_INSERT', or 'DRY_RUN_UPDATE'.
        """
        payload = validate_record_fields({"article_id": str(article_id), **updates})
        if "last_updated" not in payload or not payload["last_updated"]:
            payload["last_updated"] = format_sheet_timestamp()

        records = existing_records if existing_records is not None else self.fetch_all_records()
        match = next((r for r in records if str(r["article_id"]) == payload["article_id"]), None)

        if dry_run:
            return "DRY_RUN_UPDATE" if match else "DRY_RUN_INSERT"

        if match:
            merged = {k: match.get(k, "") for k in DB_TRACKING_HEADERS}
            merged.update(payload)
            row_values = self._build_row_values(merged)
            if self._use_apps_script():
                self._apps_script_request(
                    "POST",
                    {"action": "upsert", "article_id": payload["article_id"], "row_values": row_values},
                )
                return "UPDATE"
            ws = self._get_worksheet(DB_TRACKING_TAB)
            row_number = match["_row_number"]
            ws.update(f"A{row_number}:R{row_number}", [row_values], value_input_option="USER_ENTERED")
            return "UPDATE"

        new_row = {col: "" for col in DB_TRACKING_HEADERS}
        new_row.update(payload)
        row_values = self._build_row_values(new_row)
        if self._use_apps_script():
            self._apps_script_request(
                "POST",
                {"action": "upsert", "article_id": payload["article_id"], "row_values": row_values},
            )
            return "INSERT"
        ws = self._get_worksheet(DB_TRACKING_TAB)
        empty_row = self._find_first_empty_row(ws)
        ws.update(f"A{empty_row}:R{empty_row}", [row_values], value_input_option="USER_ENTERED")
        return "INSERT"

    def upsert_many(
        self,
        items: list[tuple[str, dict[str, Any]]],
        *,
        dry_run: bool = False,
        existing_records: Optional[list[dict[str, Any]]] = None,
    ) -> int:
        """
        Batch upsert multiple articles into DB_Tracking by article_id.
        Uses a single Apps Script batch_upsert request when supported, with automatic
        fallback to retried per-row upserts for older deployments.
        """
        if not items:
            return 0

        records = existing_records if existing_records is not None else self.fetch_all_records()
        by_id = {str(r["article_id"]): r for r in records}

        prepared: list[tuple[str, dict[str, Any], list[Any], Optional[dict[str, Any]]]] = []
        for article_id, updates in items:
            payload = validate_record_fields({"article_id": str(article_id), **updates})
            if not payload.get("last_updated"):
                payload["last_updated"] = format_sheet_timestamp()

            match = by_id.get(payload["article_id"])
            if match:
                merged = {k: match.get(k, "") for k in DB_TRACKING_HEADERS}
                merged.update(payload)
                row_values = self._build_row_values(merged)
            else:
                new_row = {col: "" for col in DB_TRACKING_HEADERS}
                new_row.update(payload)
                row_values = self._build_row_values(new_row)

            prepared.append((payload["article_id"], updates, row_values, match))

        if dry_run:
            return len(prepared)

        if self._use_apps_script():
            batch_payload = [
                {"article_id": aid, "row_values": row_values}
                for aid, _, row_values, _ in prepared
            ]
            try:
                self._apps_script_request(
                    "POST",
                    {"action": "batch_upsert", "items": batch_payload},
                )
                return len(prepared)
            except RuntimeError as exc:
                if "Action tidak dikenal" not in str(exc):
                    raise

            # Fallback for older Code.gs deployment without batch_upsert
            processed = 0
            for aid, _, row_values, _ in prepared:
                self._apps_script_request(
                    "POST",
                    {"action": "upsert", "article_id": aid, "row_values": row_values},
                )
                processed += 1
                time.sleep(0.15)
            return processed

        ws = self._get_worksheet(DB_TRACKING_TAB)
        col_a = ws.col_values(1)
        empty_rows = [
            idx for idx in range(2, len(col_a) + 1) if not str(col_a[idx - 1]).strip()
        ]
        next_extra = max(len(col_a) + 1, 2)
        processed = 0
        for _, _, row_values, match in prepared:
            if match:
                row_number = match["_row_number"]
            elif empty_rows:
                row_number = empty_rows.pop(0)
            else:
                row_number = next_extra
                next_extra += 1
            ws.update(f"A{row_number}:R{row_number}", [row_values], value_input_option="USER_ENTERED")
            processed += 1
        return processed
