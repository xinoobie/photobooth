"""Explicit package boundary specification for the Xinoobie Photobooth monolith.

Defines the architectural layers, permitted inter-package dependencies, and the
explicitly tracked legacy exceptions scheduled for closure in later phases.

Any newly added import that violates these boundaries fails the Phase 1
architecture boundary test suite (`tests/test_phase1_foundation.py`).
"""

from __future__ import annotations

import ast
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Iterable


class Layer(str, Enum):
    FOUNDATION = "foundation"
    PERSISTENCE = "persistence"
    DOMAIN = "domain"
    API = "api"
    DESKTOP_UI = "desktop_ui"
    TEST_HARNESS = "test_harness"


# Every top-level Python package under src/ must belong to an explicit layer.
PACKAGE_LAYERS: dict[str, Layer] = {
    "app_core": Layer.FOUNDATION,
    "log_utils": Layer.FOUNDATION,
    "database": Layer.PERSISTENCE,
    "camera_engine": Layer.DOMAIN,
    "frame_engine": Layer.DOMAIN,
    "hardware_abstraction": Layer.DOMAIN,
    "image_processing_engine": Layer.DOMAIN,
    "layout_engine": Layer.DOMAIN,
    "payment_engine": Layer.DOMAIN,
    "photo_session_engine": Layer.DOMAIN,
    "printing_engine": Layer.DOMAIN,
    "qr_engine": Layer.DOMAIN,
    "storage_engine": Layer.DOMAIN,
    "api": Layer.API,
    "customer_interface": Layer.DESKTOP_UI,
    "testing": Layer.TEST_HARNESS,
}

# Permitted internal package dependencies per layer.
# Foundation -> Foundation (with explicit acyclic rule: app_core must not import log_utils)
# Persistence -> Foundation
# Domain -> Foundation, Persistence (payment_engine only), or peer Domain (acyclic)
# API -> Foundation, Persistence, Domain
# Desktop UI -> Foundation, Domain (never Persistence directly, never API internals)
# Test Harness -> Foundation, Persistence, Domain
ALLOWED_LAYER_DEPENDENCIES: dict[Layer, frozenset[Layer]] = {
    Layer.FOUNDATION: frozenset({Layer.FOUNDATION}),
    Layer.PERSISTENCE: frozenset({Layer.FOUNDATION, Layer.PERSISTENCE}),
    Layer.DOMAIN: frozenset({Layer.FOUNDATION, Layer.PERSISTENCE, Layer.DOMAIN}),
    Layer.API: frozenset({Layer.FOUNDATION, Layer.PERSISTENCE, Layer.DOMAIN, Layer.API}),
    Layer.DESKTOP_UI: frozenset({Layer.FOUNDATION, Layer.DOMAIN, Layer.DESKTOP_UI}),
    Layer.TEST_HARNESS: frozenset(
        {Layer.FOUNDATION, Layer.PERSISTENCE, Layer.DOMAIN, Layer.TEST_HARNESS}
    ),
}

# Frameworks forbidden inside non-UI / non-API layers.
FORBIDDEN_EXTERNAL_IMPORTS: dict[Layer, frozenset[str]] = {
    Layer.FOUNDATION: frozenset({"PySide6", "fastapi", "uvicorn", "sqlalchemy"}),
    Layer.PERSISTENCE: frozenset({"PySide6", "fastapi", "uvicorn"}),
    Layer.DOMAIN: frozenset({"PySide6", "fastapi", "uvicorn"}),
    Layer.API: frozenset({"PySide6"}),
    Layer.DESKTOP_UI: frozenset({"fastapi", "uvicorn"}),
    Layer.TEST_HARNESS: frozenset({"PySide6"}),
}

# Explicit, grandfathered module-level exceptions tracked in
# docs/phase1-traceability-matrix.md. Format: (relative_module_path, target_pkg).
# These must shrink to empty as Phases 4, 5, 9, and 11 close out.
TRACKED_LEGACY_EXCEPTIONS: frozenset[tuple[str, str]] = frozenset(
    {
        # Phase 5: extract reconciliation audit sink out of api.* into payment_engine
        ("payment_engine/reconciliation_claim.py", "api"),
        ("payment_engine/reconciliation_service.py", "api"),
        # Phase 4 / 11: move package loading out of Qt screen into service/API client
        ("customer_interface/screens/package_screen.py", "database"),
    }
)

# Forbidden specific package edges (prevents regressions of resolved cycles).
FORBIDDEN_PACKAGE_EDGES: frozenset[tuple[str, str]] = frozenset(
    {
        ("app_core", "log_utils"),
    }
)


@dataclass(frozen=True)
class BoundaryViolation:
    source_file: str
    source_package: str
    target: str
    line: int
    reason: str


def _iter_imported_roots(tree: ast.AST) -> Iterable[tuple[str, int]]:
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield alias.name.split(".", 1)[0], node.lineno
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0 and node.module:
                yield node.module.split(".", 1)[0], node.lineno


def check_boundaries(src_root: Path) -> list[BoundaryViolation]:
    """Inspect all Python files under ``src_root`` and return boundary violations."""
    violations: list[BoundaryViolation] = []
    known_packages = set(PACKAGE_LAYERS.keys())

    for py_file in sorted(src_root.rglob("*.py")):
        rel_parts = py_file.relative_to(src_root).parts
        if "__pycache__" in rel_parts or "admin_dashboard" in rel_parts:
            continue
        if len(rel_parts) < 2:
            # Top-level entrypoints (e.g. src/main.py, src/__init__.py) are
            # composition roots and may wire Desktop UI + Foundation.
            continue

        src_pkg = rel_parts[0]
        rel_posix = "/".join(rel_parts)

        if src_pkg not in PACKAGE_LAYERS:
            violations.append(
                BoundaryViolation(
                    source_file=rel_posix,
                    source_package=src_pkg,
                    target=src_pkg,
                    line=1,
                    reason=f"Unregistered package '{src_pkg}' not listed in PACKAGE_LAYERS",
                )
            )
            continue

        src_layer = PACKAGE_LAYERS[src_pkg]
        allowed_layers = ALLOWED_LAYER_DEPENDENCIES[src_layer]
        forbidden_ext = FORBIDDEN_EXTERNAL_IMPORTS[src_layer]

        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for root_name, lineno in _iter_imported_roots(tree):
            if root_name == src_pkg:
                continue

            if root_name in forbidden_ext:
                violations.append(
                    BoundaryViolation(
                        source_file=rel_posix,
                        source_package=src_pkg,
                        target=root_name,
                        line=lineno,
                        reason=(
                            f"Layer '{src_layer.value}' must not import "
                            f"external framework '{root_name}'"
                        ),
                    )
                )
                continue

            if root_name not in known_packages:
                continue

            if (src_pkg, root_name) in FORBIDDEN_PACKAGE_EDGES:
                violations.append(
                    BoundaryViolation(
                        source_file=rel_posix,
                        source_package=src_pkg,
                        target=root_name,
                        line=lineno,
                        reason=f"Forbidden package edge '{src_pkg}' -> '{root_name}'",
                    )
                )
                continue

            target_layer = PACKAGE_LAYERS[root_name]
            if target_layer not in allowed_layers:
                if (rel_posix, root_name) in TRACKED_LEGACY_EXCEPTIONS:
                    continue
                violations.append(
                    BoundaryViolation(
                        source_file=rel_posix,
                        source_package=src_pkg,
                        target=root_name,
                        line=lineno,
                        reason=(
                            f"Layer '{src_layer.value}' ({src_pkg}) must not "
                            f"depend on layer '{target_layer.value}' ({root_name})"
                        ),
                    )
                )

    return violations


__all__ = [
    "Layer",
    "PACKAGE_LAYERS",
    "ALLOWED_LAYER_DEPENDENCIES",
    "FORBIDDEN_EXTERNAL_IMPORTS",
    "FORBIDDEN_PACKAGE_EDGES",
    "TRACKED_LEGACY_EXCEPTIONS",
    "BoundaryViolation",
    "check_boundaries",
]
