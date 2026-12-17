# Xinoobie Photobooth — Phase 9 Technical Report

**Phase:** Phase 9 — Gallery and QR Sharing  
**Date:** 2026-12-17  
**Branch:** `feature/d3-2-phase1-safety-fence`  
**Reference:** `docs/xinoobie-photobooth-master-architecture.md`

---

## 1. Scope

Phase 9 closes the final remaining domain cycle (`qr_engine <-> storage_engine`), adds opaque signed gallery URL generation free of filesystem paths, differentiates original vs preview downloads on the public delivery API, hardens cloud-file path-traversal checking, and verifies Windows non-ASCII path handling and expiry/password enforcement.

---

## 2. Architecture Decisions

1. **Cycle elimination (`qr_engine <-> storage_engine`):** Moved delivery base-URL resolution into `app_core.config.Config.delivery_base_url`, removing `qr_engine -> storage_engine` completely, and locked `("qr_engine", "storage_engine")` inside `FORBIDDEN_PACKAGE_EDGES` in `src/app_core/boundaries.py`.
2. **Opaque signed gallery links:** Added `QRManager.generate_signed_gallery_url(gallery_id, ttl_seconds=3600)` emitting `{base_url}/api/gallery/{gallery_id}/photos?token=<hmac_token>` with zero local directory or drive-letter disclosure.
3. **Original vs Preview delivery differentiation:** Extended `GET /api/gallery/{gallery_id}/photos` to publish `original_url` and `preview_url` alongside backward-compatible `download_url`, and extended `GET /api/gallery/{gallery_id}/download/{index}` with `variant=original|preview`, emitting `X-Delivery-Variant` headers and rendering downscaled previews (`<= 640px` JPEG) in memory without touching original files.
4. **Strict path-containment check:** Replaced prefix string check (`startswith`) in `serve_cloud_file()` with `Path.resolve().is_relative_to(root)` to prevent sibling-directory prefix bypasses.

---

## 3. Files Created or Modified

### Created
- `docs/phase9-technical-report.md`
- `tests/test_phase9_gallery_delivery.py`

### Modified
- `src/api/delivery.py`
- `src/app_core/boundaries.py`
- `src/app_core/config.py`
- `src/qr_engine/manager.py`
- `src/storage_engine/cloud.py`

---

## 4. Automated Tests & Verification Evidence

| Verification Check | Command | Result |
|---|---|---|
| Phase 9 Gallery, Delivery & Boundary Suite | `venv2\Scripts\python.exe -m pytest tests/test_phase9_gallery_delivery.py tests/test_digital_delivery.py tests/test_phase1_foundation.py -v` | **34 passed**, 1 warning |
| Full Python Test Suite | `venv2\Scripts\python.exe -m pytest tests/ -q` | **469 passed**, 0 failed |

---

## 5. Phase 9 Acceptance Criteria Sign-off

| Criterion | Status | Evidence |
|---|---|---|
| Gallery links contain opaque signed access data, not filesystem paths | **MET** | Verified `generate_gallery_url`, `generate_signed_gallery_url`, and `/api/gallery/{id}/photos` leak zero local paths or drive letters |
| Expired or unauthorized access is denied | **MET** | Verified `401` on missing/wrong/cross-gallery tokens and `410` on expired/deactivated galleries |
| Original and preview delivery are differentiated | **MET** | Verified `variant=original` returns full 1600×1200 with `X-Delivery-Variant: original` and `variant=preview` returns downscaled `<= 640px` JPEG with `X-Delivery-Variant: preview` while original remains byte-identical on a Windows non-ASCII path |

---

## 6. Next Phase Readiness

Phase 9 is complete. Ready to proceed to **Phase 10 (Printing Engine)** upon approval:
- Enforce purchased `print_quota` from the session's immutable entitlement before queuing print jobs (rejecting over-quota prints).
- Add durable restart-recovery resume for persisted unfinished print jobs in `PrintManager`/`PrintHistoryStore`, verify bounded retries & non-blocking worker execution, and add Phase 10 acceptance tests.
