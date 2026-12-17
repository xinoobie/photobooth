"""Tests for optional Cloudflare Tunnel public QR gallery delivery."""

from __future__ import annotations

import io
import sys
from pathlib import Path

from app_core.boundaries import check_boundaries
from app_core.config import Config
from storage_engine.tunnel import (
    CloudflareTunnelManager,
    clear_public_url,
    extract_public_url,
    public_url_file,
    write_public_url,
)

SRC_ROOT = Path(__file__).resolve().parent.parent / "src"


class _FakeProc:
    def __init__(self, lines: list[str]):
        self.stdout = io.StringIO("\n".join(lines) + "\n")
        self._terminated = False

    def poll(self):
        return 0 if self._terminated else None

    def terminate(self):
        self._terminated = True

    def wait(self, timeout=None):
        return 0


class TestCloudflarePublicTunnel:
    def test_extract_trycloudflare_url_from_log_lines(self):
        sample = (
            "2026-12-18T00:59:00Z INF +---------------------------------------------------+\n"
            "2026-12-18T00:59:00Z INF |  Your quick Tunnel has been created! Visit it at: |\n"
            "2026-12-18T00:59:00Z INF |  https://xinoobie-studio-demo.trycloudflare.com    |\n"
        )
        assert extract_public_url(sample) == "https://xinoobie-studio-demo.trycloudflare.com"
        assert extract_public_url("no url here") is None

    def test_manager_publishes_url_for_config_and_cleans_up_on_stop(
        self, tmp_path: Path, monkeypatch
    ):
        monkeypatch.delenv("DELIVERY_BASE_URL", raising=False)
        monkeypatch.delenv("CLOUDFLARE_TUNNEL_TOKEN", raising=False)
        cfg = Config.instance()
        monkeypatch.setattr(cfg, "_data", {**cfg._data, "data_dir": str(tmp_path)})

        fake_proc = _FakeProc(
            [
                "INF Starting tunnel...",
                "INF https://booth-live-4g.trycloudflare.com",
            ]
        )
        monkeypatch.setattr("storage_engine.tunnel.subprocess.Popen", lambda *a, **kw: fake_proc)

        mgr = CloudflareTunnelManager(
            local_url="http://127.0.0.1:8000",
            data_dir=tmp_path,
            binary="cloudflared.exe",
        )
        assert mgr.start() is True
        url = mgr.wait_for_url(timeout=3.0)
        assert url == "https://booth-live-4g.trycloudflare.com"
        assert public_url_file(tmp_path).read_text(encoding="utf-8") == url
        assert cfg.qr_delivery_base_url == "https://booth-live-4g.trycloudflare.com"

        mgr.stop()
        assert not public_url_file(tmp_path).exists()
        assert mgr.public_url is None

    def test_missing_cloudflared_degrades_gracefully_without_error(
        self, tmp_path: Path, monkeypatch
    ):
        monkeypatch.setattr("storage_engine.tunnel.find_cloudflared", lambda: None)
        mgr = CloudflareTunnelManager(data_dir=tmp_path)
        assert mgr.start() is False
        assert mgr.is_running is False
        assert mgr.public_url is None

    def test_public_url_file_picked_up_by_config_and_boundaries_clean(
        self, tmp_path: Path, monkeypatch
    ):
        monkeypatch.delenv("DELIVERY_BASE_URL", raising=False)
        cfg = Config.instance()
        monkeypatch.setattr(cfg, "_data", {**cfg._data, "data_dir": str(tmp_path)})

        write_public_url("https://demo-event.trycloudflare.com/", tmp_path)
        assert cfg.qr_delivery_base_url == "https://demo-event.trycloudflare.com"

        clear_public_url(tmp_path)
        assert not public_url_file(tmp_path).exists()
        assert check_boundaries(SRC_ROOT) == []
