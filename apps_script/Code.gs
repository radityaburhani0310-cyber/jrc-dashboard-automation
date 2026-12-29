/**
 * Google Apps Script Web App Bridge untuk Report JRC (Tab: DB_Tracking)
 *
 * Cara pasang / perbarui:
 * 1. Buka Spreadsheet "Report JRC" -> menu Extensions -> Apps Script.
 * 2. Hapus isi default, tempel seluruh kode ini.
 * 3. Pastikan SECRET_TOKEN sama dengan Apps Script Secret Token di Dashboard JRC.
 * 4. Klik Deploy -> Manage deployments -> ikon pensil (Edit) -> Version: New version -> Deploy.
 *    (Jika baru pertama kali: Deploy -> New deployment -> Web app -> Execute as: Me -> Who has access: Anyone)
 */

const ALLOWED_SHEET_NAME = "DB_Tracking";
const FORBIDDEN_SHEET_NAME = "Active_Board";
const SECRET_TOKEN = "GANTI_TOKEN_RAHASIA_DISINI";

const EXPECTED_HEADERS = [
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
  "notes"
];

function _jsonResponse(payload) {
  return ContentService
    .createTextOutput(JSON.stringify(payload))
    .setMimeType(ContentService.MimeType.JSON);
}

function _verifyToken(provided) {
  if (!SECRET_TOKEN || SECRET_TOKEN === "GANTI_TOKEN_RAHASIA_DISINI") {
    throw new Error("SECRET_TOKEN di Apps Script belum diganti.");
  }
  if (provided !== SECRET_TOKEN) {
    throw new Error("Token autentikasi Apps Script tidak valid.");
  }
}

function _getDbTrackingSheet(requestedTab) {
  const tab = requestedTab || ALLOWED_SHEET_NAME;
  if (tab === FORBIDDEN_SHEET_NAME || tab !== ALLOWED_SHEET_NAME) {
    throw new Error("Akses ditolak: hanya tab DB_Tracking yang diizinkan.");
  }
  const ss = SpreadsheetApp.getActiveSpreadsheet();
  const sheet = ss.getSheetByName(ALLOWED_SHEET_NAME);
  if (!sheet) {
    throw new Error("Tab DB_Tracking tidak ditemukan di Spreadsheet ini.");
  }
  return sheet;
}

function _scanArticleIdRows(sheet) {
  const lastRow = sheet.getLastRow();
  const rowById = {};
  const emptyRows = [];

  if (lastRow >= 2) {
    const idColumn = sheet.getRange(2, 1, lastRow - 1, 1).getDisplayValues();
    for (let i = 0; i < idColumn.length; i++) {
      const rowNum = i + 2;
      const existingId = String(idColumn[i][0]).trim();
      if (existingId) {
        rowById[existingId] = rowNum;
      } else {
        emptyRows.push(rowNum);
      }
    }
  }

  return { lastRow: lastRow, rowById: rowById, emptyRows: emptyRows };
}

function _writeRowAt(sheet, rowNum, rowValues) {
  sheet.getRange(rowNum, 1, 1, EXPECTED_HEADERS.length).setValues([rowValues]);
}

function doGet(e) {
  try {
    const params = (e && e.parameter) || {};
    _verifyToken(params.token || "");
    const sheet = _getDbTrackingSheet(params.tab);
    const values = sheet.getDataRange().getDisplayValues();
    return _jsonResponse({ ok: true, values: values });
  } catch (err) {
    return _jsonResponse({ ok: false, error: err.message });
  }
}

function doPost(e) {
  const lock = LockService.getScriptLock();
  lock.waitLock(15000);
  try {
    const raw = (e && e.postData && e.postData.contents) ? e.postData.contents : "{}";
    const body = JSON.parse(raw);
    _verifyToken(body.token || "");

    const sheet = _getDbTrackingSheet(body.tab);
    const action = body.action || "upsert";

    if (action === "read") {
      return _jsonResponse({ ok: true, values: sheet.getDataRange().getDisplayValues() });
    }

    if (action === "batch_upsert") {
      const items = Array.isArray(body.items) ? body.items : [];
      if (items.length === 0) {
        return _jsonResponse({ ok: true, inserted: 0, updated: 0 });
      }

      const scan = _scanArticleIdRows(sheet);
      let nextExtraRow = Math.max(scan.lastRow, 1) + 1;
      let updatedCount = 0;
      let insertedCount = 0;

      // Kumpulkan penulisan agar baris kosong terisi mulai dari baris 2
      const writes = [];
      for (let j = 0; j < items.length; j++) {
        const item = items[j] || {};
        const aid = String(item.article_id || "").trim();
        const vals = item.row_values;
        if (!aid || !Array.isArray(vals) || vals.length !== EXPECTED_HEADERS.length) {
          throw new Error("Item batch_upsert tidak valid pada indeks " + j);
        }

        if (scan.rowById[aid]) {
          writes.push({ row: scan.rowById[aid], vals: vals });
          updatedCount++;
        } else {
          const targetRow = scan.emptyRows.length > 0 ? scan.emptyRows.shift() : nextExtraRow++;
          scan.rowById[aid] = targetRow;
          writes.push({ row: targetRow, vals: vals });
          insertedCount++;
        }
      }

      // Gabungkan baris berurutan menjadi satu setValues agar sangat cepat
      writes.sort(function(a, b) { return a.row - b.row; });
      let idx = 0;
      while (idx < writes.length) {
        const startRow = writes[idx].row;
        const batchVals = [writes[idx].vals];
        while (idx + 1 < writes.length && writes[idx + 1].row === writes[idx].row + 1) {
          idx++;
          batchVals.push(writes[idx].vals);
        }
        sheet.getRange(startRow, 1, batchVals.length, EXPECTED_HEADERS.length).setValues(batchVals);
        idx++;
      }

      return _jsonResponse({ ok: true, inserted: insertedCount, updated: updatedCount });
    }

    if (action !== "upsert") {
      throw new Error("Action tidak dikenal: " + action);
    }

    const articleId = String(body.article_id || "").trim();
    const rowValues = body.row_values;
    if (!articleId) {
      throw new Error("article_id wajib diisi.");
    }
    if (!Array.isArray(rowValues) || rowValues.length !== EXPECTED_HEADERS.length) {
      throw new Error("row_values harus berisi 18 kolom (A-R).");
    }

    const scan = _scanArticleIdRows(sheet);
    if (scan.rowById[articleId]) {
      _writeRowAt(sheet, scan.rowById[articleId], rowValues);
      return _jsonResponse({ ok: true, operation: "UPDATE", row: scan.rowById[articleId] });
    }

    const targetRow = scan.emptyRows.length > 0 ? scan.emptyRows[0] : Math.max(scan.lastRow, 1) + 1;
    _writeRowAt(sheet, targetRow, rowValues);
    return _jsonResponse({ ok: true, operation: "INSERT", row: targetRow });
  } catch (err) {
    return _jsonResponse({ ok: false, error: err.message });
  } finally {
    lock.releaseLock();
  }
}
