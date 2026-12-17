"""Phase 1 foundation, package boundary, and hygiene verification tests."""

from __future__ import annotations

import importlib
import json
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app_core.boundaries import (
    PACKAGE_LAYERS,
    TRACKED_LEGACY_EXCEPTIONS,
    check_boundaries,
)
from app_core.utils import atomic_save

REPO_ROOT = Path(__file__).resolve().parent.parent
SRC_ROOT = REPO_ROOT / "src"

_PEP508_LINE = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9._-]*(\[[A-Za-z0-9,._-]+\])?"
    r"(\s*([<>=!~]=?|===)\s*[^;,\s]+(\s*,\s*([<>=!~]=?|===)\s*[^;,\s]+)*)?"
    r"(\s*;\s*.+)?$"
)


class TestPackageStructureAndBoundaries:
    def test_all_src_python_packages_are_explicit_and_registered(self):
        python_dirs = sorted(
            d.name
            for d in SRC_ROOT.iterdir()
            if d.is_dir() and d.name not in {"__pycache__", "admin_dashboard"}
        )
        assert set(python_dirs) == set(PACKAGE_LAYERS.keys()), (
            f"Unregistered or missing src packages: "
            f"disk={python_dirs}, registered={sorted(PACKAGE_LAYERS.keys())}"
        )
        for pkg_name in python_dirs:
            init_file = SRC_ROOT / pkg_name / "__init__.py"
            assert init_file.exists(), (
                f"Package 'src/{pkg_name}' is an implicit namespace package; "
                f"add __init__.py"
            )

    def test_no_unapproved_boundary_violations(self):
        violations = check_boundaries(SRC_ROOT)
        formatted = "\n".join(
            f"  {v.source_file}:{v.line} ({v.source_package} -> {v.target}): {v.reason}"
            for v in violations
        )
        assert not violations, f"Architecture boundary violations detected:\n{formatted}"

    def test_tracked_legacy_exceptions_refer_to_existing_files(self):
        for rel_path, _target in TRACKED_LEGACY_EXCEPTIONS:
            assert (SRC_ROOT / rel_path).exists(), (
                f"Stale legacy boundary exception: src/{rel_path} no longer exists"
            )


class TestCleanWorkstationBuildFiles:
    def test_requirements_txt_is_valid_pip_specification(self):
        req_path = REPO_ROOT / "requirements.txt"
        assert req_path.exists()
        specs: list[str] = []
        for lineno, raw in enumerate(req_path.read_text(encoding="utf-8").splitlines(), 1):
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            assert not line.startswith("```"), f"Markdown fence in requirements.txt:{lineno}"
            assert not line.startswith("|"), f"Markdown table in requirements.txt:{lineno}"
            assert _PEP508_LINE.match(line), (
                f"Invalid requirement syntax in requirements.txt:{lineno}: {line!r}"
            )
            specs.append(line.split(";")[0].split(">=")[0].split("==")[0].strip().lower())

        for required in ("pyside6", "fastapi", "uvicorn", "sqlalchemy", "aiosqlite", "pytest"):
            assert required in specs, f"Core dependency '{required}' missing from requirements.txt"

    def test_admin_dashboard_package_json_valid(self):
        pkg_json = SRC_ROOT / "admin_dashboard" / "package.json"
        assert pkg_json.exists()
        data = json.loads(pkg_json.read_text(encoding="utf-8"))
        assert "build" in data.get("scripts", {})

    def test_gitignore_protects_secrets_databases_and_generated_artifacts(self):
        gitignore = (REPO_ROOT / ".gitignore").read_text(encoding="utf-8")
        lines = {ln.strip() for ln in gitignore.splitlines() if ln.strip()}
        for pattern in (
            ".env",
            "*.db",
            "*.db-wal",
            "*.db-shm",
            "venv/",
            "venv2/",
            ".venv/",
            "dist/",
            "build/",
            "node_modules/",
            "*.log",
        ):
            assert pattern in lines, f"Missing .gitignore rule: {pattern}"

    def test_example_configs_contain_no_live_secrets(self):
        cfg = json.loads((REPO_ROOT / "config" / "config.example.json").read_text(encoding="utf-8"))
        payment = cfg.get("payment", {})
        assert payment.get("acquirer_merchant_id", "") == ""
        assert payment.get("acquirer_client_key", "") == ""
        assert payment.get("sandbox") is True

        env_example = (REPO_ROOT / ".env.example").read_text(encoding="utf-8")
        for line in env_example.splitlines():
            stripped = line.strip()
            if stripped.startswith(("MIDTRANS_SERVER_KEY=", "XENDIT_API_KEY=", "AWS_SECRET_ACCESS_KEY=")):
                key, _, val = stripped.partition("=")
                assert val.strip() == "", f"Non-empty secret placeholder for {key} in .env.example"


class TestEntryPointsAndFoundationUtilities:
    def test_desktop_entrypoint_imports_cleanly(self):
        main_mod = importlib.import_module("main")
        assert callable(getattr(main_mod, "main", None))

    def test_api_entrypoint_imports_and_health_responds(self):
        api_main = importlib.import_module("api.main")
        assert getattr(api_main, "app", None) is not None
        client = TestClient(api_main.app)
        resp = client.get("/api/health")
        assert resp.status_code == 200
        body = resp.json()
        assert body.get("status") == "ok"

    def test_atomic_save_persists_bytes_without_leaving_temp_files(self, tmp_path: Path):
        target = tmp_path / "nested" / "sample.bin"
        payload = b"xinoobie-atomic-save-payload"
        saved = atomic_save(target, payload)
        assert saved == target
        assert target.read_bytes() == payload
        assert not (target.with_suffix(target.suffix + ".tmp")).exists()

        # Overwrite atomically
        updated = b"updated-payload"
        atomic_save(target, updated)
        assert target.read_bytes() == updated
