@echo off
setlocal
set "ROOT=%~dp0"
set "PYTHONPATH=%ROOT%src"

echo ============================================================
echo   Xinoobie Photobooth — Admin Dashboard ^& API Server
echo ============================================================
echo   URL   : http://127.0.0.1:8000
echo   Login : admin / admin123
echo   Tekan Ctrl+C di jendela ini untuk menghentikan server.
echo ============================================================
echo.

start "" "http://127.0.0.1:8000"
"%ROOT%venv2\Scripts\python.exe" -m uvicorn api.main:app --host 127.0.0.1 --port 8000
endlocal
