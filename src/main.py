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


def main(argv: list[str] | None = None) -> int:
    """Application entry point."""
    cli = _parse_args(argv)
    if cli.version:
        print(f"{config.app_name} {config.app_version}")
        return 0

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
