# JRC Automation Dashboard (OJS ↔ Google Sheets)

Dashboard dan worker otomatisasi 5 agent untuk **Journal of Robotics and Control (JRC)** yang menghubungkan OJS (`journal.umy.ac.id/index.php/jrc`) dengan Google Sheets (`Report JRC` → tab `DB_Tracking`).

## Menjalankan di PC Lokal

1. Salin `.env.example` menjadi `.env` dan isi kredensial OJS serta path Service Account JSON:
   ```powershell
   Copy-Item .env.example .env
   ```
2. Letakkan file Google Service Account JSON di `credentials/service_account.json` (dan pastikan Service Account sudah diberi akses *Editor* ke spreadsheet `Report JRC`).
3. Buat virtual environment & install dependency:
   ```powershell
   python -m venv .venv
   .\.venv\Scripts\Activate.ps1
   pip install -r requirements.txt
   playwright install chromium
   ```
4. Jalankan dashboard:
   ```powershell
   uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
   ```
5. Buka `http://127.0.0.1:8000`, klik **Interactive Login (OJS)** untuk melewati verifikasi *"Are you Bot?"* dan menyimpan `data/storage_state.json`.
6. Biarkan **Mode Dry-Run** aktif saat uji coba awal sebelum beralih ke mode **LIVE**.

## Deploy ke VPS (Docker)

1. Jalankan *Interactive Login* di PC lokal terlebih dahulu, lalu salin `data/storage_state.json`, `credentials/service_account.json`, dan `.env` ke VPS.
2. Jalankan container:
   ```bash
   docker compose up -d --build
   ```

## Menjalankan Unit Tests

```powershell
pytest
```
