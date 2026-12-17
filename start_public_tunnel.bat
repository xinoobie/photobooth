@echo off
setlocal
set "ROOT=%~dp0"
set "PYTHONPATH=%ROOT%src"

echo ====================================================================
echo   Xinoobie Photobooth — Cloudflare Public QR Tunnel (4G/5G Access)
echo ====================================================================
echo   Menghubungkan galeri lokal http://127.0.0.1:8000 ke internet publik
echo   agar pelanggan bisa scan QR dari HP pakai 4G/5G tanpa satu Wi-Fi.
echo ====================================================================
echo.

"%ROOT%venv2\Scripts\python.exe" -c "import sys, time, signal; sys.path.insert(0, r'%ROOT%src'); from storage_engine.tunnel import CloudflareTunnelManager, find_cloudflared; b = find_cloudflared(); print('cloudflared:', b or 'NOT INSTALLED'); sys.exit(2) if not b else None; m = CloudflareTunnelManager(); m.start(); url = m.wait_for_url(25); print('\n  PUBLIC URL AKTIF:', url or '(menunggu...)'); print('  QR di XinoobiePhotobooth.exe otomatis memakai URL ini!'); print('  Tekan Ctrl+C untuk menghentikan tunnel.\n'); signal.signal(signal.SIGINT, lambda *_: (m.stop(), sys.exit(0))); [time.sleep(1) for _ in iter(int, 1)]"

if errorlevel 2 (
    echo.
    echo [INFO] cloudflared belum terinstal di Windows ini.
    echo        Jalankan perintah ini sekali saja di PowerShell/CMD:
    echo.
    echo            winget install --id Cloudflare.cloudflared
    echo.
    echo        Setelah selesai instal, tutup lalu buka lagi XinoobiePhotobooth.exe
    echo        (tunnel publik akan otomatis aktif sendiri!).
    echo.
    pause
)
endlocal
