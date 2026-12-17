@echo off
setlocal
set "ROOT=%~dp0"
set "PYTHONPATH=%ROOT%src"

echo ============================================================
echo   Xinoobie Photobooth — Admin Dashboard ^& Gallery Server
echo ============================================================
echo   Admin (PC ini) : http://127.0.0.1:8000
echo   Galeri HP WiFi : otomatis aktif di port 8000 (0.0.0.0)
echo   Login Admin    : admin / admin123
echo   Tekan Ctrl+C di jendela ini untuk menghentikan server.
echo ============================================================
echo.

start "" "http://127.0.0.1:8000"
"%ROOT%venv2\Scripts\python.exe" -m uvicorn api.main:app --host 0.0.0.0 --port 8000
endlocal
