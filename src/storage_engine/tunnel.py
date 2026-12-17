"""Optional Cloudflare Tunnel manager for public 4G/5G QR gallery delivery.

Allows customers on cellular data (4G/5G) at malls, weddings, or events to scan
the booth QR code and download photos without joining the booth Wi-Fi.

Modes:
  1. Quick Tunnel (zero account needed): runs
     ``cloudflared tunnel --url http://127.0.0.1:8000 --no-autoupdate``
     and captures the generated ``https://<slug>.trycloudflare.com`` URL.
  2. Named Tunnel (custom domain): when ``CLOUDFLARE_TUNNEL_TOKEN`` is set,
     runs ``cloudflared tunnel run --token <token>``.

Offline-safe: if ``cloudflared`` is not installed or there is no internet,
``start()`` returns False cleanly without blocking or crashing the kiosk.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import threading
from pathlib import Path
from typing import Optional

from app_core.config import BASE_DIR, Config
from app_core.logging_config import get_logger
from app_core.utils import atomic_save

logger = get_logger("xinoobie.storage_engine.tunnel")

_TRYCLOUDFLARE_RE = re.compile(r"https://[a-zA-Z0-9-]+\.trycloudflare\.com")
PUBLIC_URL_FILENAME = "public_url.txt"


def extract_public_url(text: str) -> Optional[str]:
    """Extract a ``https://*.trycloudflare.com`` URL from cloudflared log output."""
    match = _TRYCLOUDFLARE_RE.search(text or "")
    return match.group(0).rstrip("/") if match else None


def find_cloudflared() -> Optional[str]:
    """Locate ``cloudflared`` binary across env override, bundled bin/, PATH, or Program Files."""
    env_bin = (os.environ.get("CLOUDFLARED_BIN") or "").strip()
    if env_bin and Path(env_bin).is_file():
        return env_bin

    candidates = [
        BASE_DIR / "bin" / "cloudflared.exe",
        BASE_DIR / "cloudflared.exe",
        Path(r"C:\Program Files (x86)\cloudflared\cloudflared.exe"),
        Path(r"C:\Program Files\cloudflared\cloudflared.exe"),
    ]
    for path in candidates:
        if path.is_file():
            return str(path)

    found = shutil.which("cloudflared")
    return found


def public_url_file(data_dir: Optional[Path] = None) -> Path:
    base = Path(data_dir) if data_dir is not None else Config.instance().data_dir
    return base / PUBLIC_URL_FILENAME


def write_public_url(url: str, data_dir: Optional[Path] = None) -> Path:
    target = public_url_file(data_dir)
    return atomic_save(target, url.strip().rstrip("/").encode("utf-8"))


def clear_public_url(data_dir: Optional[Path] = None) -> None:
    try:
        public_url_file(data_dir).unlink(missing_ok=True)
    except OSError:
        pass


class CloudflareTunnelManager:
    """Lifecycle wrapper for a background ``cloudflared`` subprocess."""

    def __init__(
        self,
        *,
        local_url: str = "http://127.0.0.1:8000",
        data_dir: Optional[Path] = None,
        binary: Optional[str] = None,
    ) -> None:
        self.local_url = local_url.rstrip("/")
        self.data_dir = Path(data_dir) if data_dir is not None else Config.instance().data_dir
        self._binary = binary
        self._proc: Optional[subprocess.Popen] = None
        self._public_url: Optional[str] = None
        self._ready = threading.Event()
        self._lock = threading.Lock()

    @property
    def public_url(self) -> Optional[str]:
        with self._lock:
            return self._public_url

    @property
    def is_running(self) -> bool:
        return self._proc is not None and self._proc.poll() is None

    def _build_command(self, binary: str) -> list[str]:
        token = (os.environ.get("CLOUDFLARE_TUNNEL_TOKEN") or "").strip()
        if token:
            return [binary, "tunnel", "--no-autoupdate", "run", "--token", token]
        return [
            binary,
            "tunnel",
            "--no-autoupdate",
            "--url",
            self.local_url,
        ]

    def start(self) -> bool:
        """Start cloudflared in the background. Returns False if binary is unavailable."""
        if self.is_running:
            return True
        binary = self._binary or find_cloudflared()
        if not binary:
            logger.info(
                "cloudflared not found; QR gallery will use local Wi-Fi LAN IP "
                "(install with: winget install Cloudflare.cloudflared)"
            )
            return False

        cmd = self._build_command(binary)
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        try:
            self._proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=creationflags,
            )
        except OSError as exc:
            logger.warning("Failed to launch cloudflared: %s", exc)
            self._proc = None
            return False

        self._ready.clear()
        explicit = (os.environ.get("DELIVERY_BASE_URL") or "").strip().rstrip("/")
        if (os.environ.get("CLOUDFLARE_TUNNEL_TOKEN") or "").strip() and explicit.startswith("https://"):
            self._publish_url(explicit)

        threading.Thread(
            target=self._watch_output,
            name="xinoobie-cloudflared-watcher",
            daemon=True,
        ).start()
        logger.info("Started Cloudflare Tunnel for %s", self.local_url)
        return True

    def _publish_url(self, url: str) -> None:
        with self._lock:
            self._public_url = url
        write_public_url(url, self.data_dir)
        os.environ["DELIVERY_BASE_URL"] = url
        self._ready.set()
        logger.info("Public QR gallery tunnel active: %s", url)

    def _watch_output(self) -> None:
        proc = self._proc
        if proc is None or proc.stdout is None:
            return
        try:
            for line in proc.stdout:
                url = extract_public_url(line)
                if url and self.public_url != url:
                    self._publish_url(url)
        except Exception as exc:
            logger.debug("cloudflared output reader ended: %s", exc)

    def wait_for_url(self, timeout: float = 15.0) -> Optional[str]:
        self._ready.wait(timeout=timeout)
        return self.public_url

    def stop(self) -> None:
        proc = self._proc
        self._proc = None
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=5)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        clear_public_url(self.data_dir)
        with self._lock:
            old = self._public_url
            self._public_url = None
        if old and os.environ.get("DELIVERY_BASE_URL", "").rstrip("/") == old:
            os.environ.pop("DELIVERY_BASE_URL", None)
        logger.info("Cloudflare Tunnel stopped")


__all__ = [
    "CloudflareTunnelManager",
    "PUBLIC_URL_FILENAME",
    "clear_public_url",
    "extract_public_url",
    "find_cloudflared",
    "public_url_file",
    "write_public_url",
]
