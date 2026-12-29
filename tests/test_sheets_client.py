"""Tests for SheetsClient validation, Active_Board protection, and Upsert logic."""

from pathlib import Path
import json
import httpx
import pytest

from app.core.config import DB_TRACKING_HEADERS, OFFICIAL_SECTION_EDITORS
from app.core.sheets_client import SheetValidationError, SheetsClient


class FakeWorksheet:
    def __init__(self, rows=None):
        self.rows = rows if rows is not None else [list(DB_TRACKING_HEADERS)]
        self.updated_calls = []
        self.appended_calls = []

    def row_values(self, idx):
        return self.rows[idx - 1]

    def col_values(self, col_idx):
        return [row[col_idx - 1] if len(row) >= col_idx else "" for row in self.rows]

    def get_all_values(self):
        return self.rows

    def update(self, cell_range, values, value_input_option="USER_ENTERED"):
        self.updated_calls.append((cell_range, values, value_input_option))
        row_num = int(cell_range.split(":")[0][1:])
        while len(self.rows) < row_num:
            self.rows.append([""] * len(DB_TRACKING_HEADERS))
        self.rows[row_num - 1] = values[0]

    def append_row(self, values, value_input_option="USER_ENTERED"):
        self.appended_calls.append((values, value_input_option))
        self.rows.append(values)


def test_active_board_write_is_forbidden():
    with pytest.raises(PermissionError):
        SheetsClient._assert_writable_tab("Active_Board")


def test_upsert_inserts_new_article_and_updates_existing():
    ws = FakeWorksheet()
    client = SheetsClient("dummy-id", Path("missing.json"), worksheet=ws)

    # Dry-run insert
    dry_res = client.upsert_article(
        "24501",
        {"title": "Test Paper", "author": "Jane Doe", "current_stage": "Initial Review"},
        dry_run=True,
    )
    assert dry_res == "DRY_RUN_INSERT"
    assert len(ws.appended_calls) == 0

    # Live insert
    res1 = client.upsert_article(
        "24501",
        {
            "title": "Test Paper",
            "author": "Jane Doe",
            "current_stage": "Initial Review",
            "initial_decision": "Pending",
            "ojs_synced": False,
            "last_updated": "2026-12-18 15:00",
        },
        dry_run=False,
    )
    assert res1 == "INSERT"
    assert ws.updated_calls[0][0] == "A2:R2"

    # Live update by article_id (not row number)
    res2 = client.upsert_article(
        "24501",
        {
            "editor": OFFICIAL_SECTION_EDITORS[0],
            "ojs_synced": True,
            "last_updated": "2026-12-18 15:10",
        },
        dry_run=False,
    )
    assert res2 == "UPDATE"
    assert ws.updated_calls[1][0] == "A2:R2"
    assert ws.updated_calls[1][1][0][3] == OFFICIAL_SECTION_EDITORS[0]
    assert ws.updated_calls[1][1][0][7] is True


def test_insert_fills_preformatted_empty_row_2_before_row_500():
    preformatted_row = [""] * len(DB_TRACKING_HEADERS)
    preformatted_row[7] = "FALSE"
    ws = FakeWorksheet(rows=[list(DB_TRACKING_HEADERS), list(preformatted_row), list(preformatted_row)])
    client = SheetsClient("dummy-id", Path("missing.json"), worksheet=ws)

    res = client.upsert_article(
        "35001",
        {"title": "Preformatted Row Test", "author": "Adi", "last_updated": "2026-12-28 08:50"},
        dry_run=False,
    )
    assert res == "INSERT"
    assert ws.updated_calls[0][0] == "A2:R2"


def test_rejects_non_official_editor():
    ws = FakeWorksheet()
    client = SheetsClient("dummy-id", Path("missing.json"), worksheet=ws)
    with pytest.raises(SheetValidationError):
        client.upsert_article("24502", {"editor": "Nama Tidak Resmi"}, dry_run=True)


def test_rejects_invalid_timestamp_format():
    ws = FakeWorksheet()
    client = SheetsClient("dummy-id", Path("missing.json"), worksheet=ws)
    with pytest.raises(SheetValidationError):
        client.upsert_article("24502", {"last_updated": "18/12/2026"}, dry_run=True)


def test_apps_script_bridge_read_and_upsert():
    rows = [list(DB_TRACKING_HEADERS)]
    captured_posts = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            assert request.url.params["token"] == "sec-123"
            assert request.url.params["tab"] == "DB_Tracking"
            return httpx.Response(200, json={"ok": True, "values": rows})

        body = json.loads(request.content.decode("utf-8"))
        captured_posts.append(body)
        assert body["token"] == "sec-123"
        assert body["tab"] == "DB_Tracking"
        rows.append(body["row_values"])
        return httpx.Response(200, json={"ok": True, "operation": "INSERT"})

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    client = SheetsClient(
        "dummy-id",
        Path("missing.json"),
        apps_script_url="https://script.google.com/macros/s/fake/exec",
        apps_script_token="sec-123",
        http_client=http_client,
    )

    assert client.fetch_all_records() == []
    op = client.upsert_article(
        "24555",
        {"title": "Paper Bridge", "author": "Ali", "last_updated": "2026-12-18 15:40"},
        dry_run=False,
    )
    assert op == "INSERT"
    assert len(captured_posts) == 1
    assert captured_posts[0]["article_id"] == "24555"
    fetched = client.fetch_all_records()
    assert len(fetched) == 1
    assert fetched[0]["title"] == "Paper Bridge"


def test_apps_script_retries_transient_read_error_and_falls_back_from_batch():
    rows = [list(DB_TRACKING_HEADERS)]
    attempts = {"post": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200, json={"ok": True, "values": rows})

        body = json.loads(request.content.decode("utf-8"))
        if body["action"] == "batch_upsert":
            return httpx.Response(200, json={"ok": False, "error": "Action tidak dikenal: batch_upsert"})

        attempts["post"] += 1
        if attempts["post"] == 1:
            raise httpx.ReadError("Simulated WinError 10054")
        rows.append(body["row_values"])
        return httpx.Response(200, json={"ok": True, "operation": "INSERT"})

    http_client = httpx.Client(transport=httpx.MockTransport(handler))
    client = SheetsClient(
        "dummy-id",
        Path("missing.json"),
        apps_script_url="https://script.google.com/macros/s/fake/exec",
        apps_script_token="sec-123",
        http_client=http_client,
    )

    count = client.upsert_many(
        [
            ("24601", {"title": "Paper 1", "author": "A", "last_updated": "2026-12-28 08:25"}),
            ("24602", {"title": "Paper 2", "author": "B", "last_updated": "2026-12-28 08:25"}),
        ],
        dry_run=False,
    )
    assert count == 2
    assert attempts["post"] == 3
    assert len(rows) == 3
