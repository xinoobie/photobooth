"""Main application entry point for Xinoobie Photobooth."""

from __future__ import annotations

import argparse
import json
import sys

from PySide6.QtWidgets import QApplication

from app_core.config import Config
from app_core.logging_config import setup_logging, get_logger
from customer_interface.main_window import MainApplicationWindow

config = Config.instance()

# Setup
setup_logging(config)
logger = get_logger("xinoobie.main")


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--version", action="store_true", help="Print app version and exit.")
    parser.add_argument(
        "--smoke-test",
        action="store_true",
        help="Initialize Qt window and screens, print status JSON, and exit 0.",
    )
    parser.add_argument(
        "--smoke-test-out",
        default="",
        help="Optional file path to write smoke-test JSON (useful for --windowed builds).",
    )
    args, _unknown = parser.parse_known_args(argv if argv is not None else sys.argv[1:])
    return args


def _start_embedded_api_server(host: str = "0.0.0.0", port: int = 8000) -> None:
    """Start the local FastAPI gallery & admin server in a daemon thread if port is free."""
    import socket
    import threading

    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.settimeout(0.3)
            if probe.connect_ex(("127.0.0.1", port)) == 0:
                logger.info("Local API server already listening on port %d", port)
                return
    except OSError:
        pass

    def _serve():
        try:
            import uvicorn
            from api.main import app as fastapi_app

            uv_cfg = uvicorn.Config(
                fastapi_app,
                host=host,
                port=port,
                log_level="warning",
                access_log=False,
            )
            server = uvicorn.Server(uv_cfg)
            server.install_signal_handlers = lambda: None  # safe in worker thread
            server.run()
        except Exception as exc:
            logger.warning("Embedded API server could not start: %s", exc)

    threading.Thread(target=_serve, name="xinoobie-api-server", daemon=True).start()
    logger.info(
        "Embedded API & QR gallery server started on http://%s:%d (LAN: %s)",
        host,
        port,
        config.qr_delivery_base_url,
    )


def main(argv: list[str] | None = None) -> int:
    """Application entry point."""
    cli = _parse_args(argv)
    if cli.version:
        print(f"{config.app_name} {config.app_version}")
        return 0

    if not cli.smoke_test:
        _start_embedded_api_server()
        try:
            import atexit
            import os
            from storage_engine.tunnel import CloudflareTunnelManager

            if (
                os.environ.get("DISABLE_PUBLIC_TUNNEL", "") != "1"
                and config.delivery_settings.get("public_tunnel", True)
            ):
                tunnel = CloudflareTunnelManager(local_url="http://127.0.0.1:8000")
                if tunnel.start():
                    atexit.register(tunnel.stop)
        except Exception as exc:
            logger.warning("Optional public tunnel skipped: %s", exc)

    # Auto-update: check/stage a newer build if a manifest URL is configured.
    # Inert (instant) when no URL is set; never blocks or raises offline.
    try:
        from app_core.updater import AutoUpdater
        if config.update_settings.get("auto_check", True):
            staged = AutoUpdater().run()
            if staged:
                logger.info("Update staged for next launch: %s", staged)
    except Exception as exc:  # updates must never stop the booth
        logger.warning("Auto-update check skipped: %s", exc)

    # Create Qt application
    app = QApplication(sys.argv)
    app.setApplicationName(config.app_name)
    app.setApplicationVersion(config.app_version)

    # Create and show main window
    window = MainApplicationWindow()

    if cli.smoke_test:
        screens_loaded = len(getattr(window, "screens", {}))
        summary = {
            "status": "ok",
            "app_name": config.app_name,
            "app_version": config.app_version,
            "frozen": bool(getattr(sys, "frozen", False)),
            "screens_loaded": screens_loaded,
        }
        payload_text = json.dumps(summary)
        if cli.smoke_test_out:
            from pathlib import Path

            out_path = Path(cli.smoke_test_out)
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(payload_text, encoding="utf-8")
        try:
            print(payload_text, flush=True)
        except Exception:
            pass
        logger.info("Smoke test passed: %s", summary)
        window.close()
        app.quit()
        return 0

    window.show()

    # Set up exception handling
    sys.excepthook = config.exception_handler

    logger.info("Starting %s %s", config.app_name, config.app_version)
    logger.info("Theme: %s", config.theme)
    logger.info("Screen: %dx%d @%d", config.window_width, config.window_height, config.dpi)

    # Run the application
    exit_code = app.exec()
    logger.info("Application exited with code %d", exit_code)
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
