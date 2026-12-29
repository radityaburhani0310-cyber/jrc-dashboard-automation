@echo off
title JRC Automation Dashboard
cd /d "%~dp0"

if not exist ".env" (
    if exist ".env.example" (
        copy /Y ".env.example" ".env" >nul
    )
)

echo ==================================================
echo   Menjalankan JRC Automation Dashboard...
echo   URL: http://127.0.0.1:8000
echo   Tutup jendela ini untuk menghentikan dashboard.
echo ==================================================

start "" cmd /c "timeout /t 2 /nobreak >nul && start http://127.0.0.1:8000"
".venv\Scripts\python.exe" -m uvicorn app.main:app --host 127.0.0.1 --port 8000

pause
