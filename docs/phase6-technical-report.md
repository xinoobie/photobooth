# Xinoobie Photobooth — Phase 6 Technical Report

**Phase:** Phase 6 — Camera Engine  
**Date:** 2026-12-17  
**Branch:** `feature/d3-2-phase1-safety-fence`  
**Reference:** `docs/xinoobie-photobooth-master-architecture.md`

---

## 1. Scope

Phase 6 hardens the camera abstraction (`camera_engine`) against production mock fallback, adds bounded retry + USB re-enumeration rediscovery for device-loss recovery, enforces capability-gated camera controls, and introduces an isolated optional vendor SDK adapter boundary (`SonySDKBackend`) so OpenCV/UVC remains fully operational when vendor SDKs are absent.

---

## 2. Architecture Decisions

1. **Fail-closed production mock guard (`is_production_environment()`):** When `APP_ENV=production` (or `XINOOBIE_ENV=production`), `CameraManager` refuses `MockBackend` registration, refuses `MockCamera` connections, and blocks `connect_best(allow_mock=True)` so customer sessions can never receive synthetic photos on camera disconnect.
2. **Bounded reconnect & USB re-enumeration recovery:** `CameraManager.reconnect_active(max_attempts=2, backoff_seconds=0.05, allow_rediscovery=True)` retries direct reconnection first, then rescans backends to match a re-enumerated camera by stable `device_id` or `display_name`, recording `reconnect_attempts` and `last_error` in `get_health()`.
3. **Capability-gated controls:** `CameraManager.check_capability()` and `apply_control()` verify `CameraCapabilities` before issuing `set_auto_focus`, `set_iso`, `set_shutter_speed`, or `set_exposure_compensation`.
4. **Isolated optional Sony SDK boundary:** Added `src/camera_engine/backends/sony_sdk_backend.py` (`SonySDKBackend`) which stays unavailable (`is_available() == False`) unless `SONY_CAMERA_SDK_ENABLED=1` and the vendor SDK package is present, never blocking or coupling `OpenCVBackend`.

---

## 3. Files Created or Modified

### Created
- `docs/phase6-technical-report.md`
- `src/camera_engine/backends/sony_sdk_backend.py`
- `tests/test_phase6_camera_engine.py`

### Modified
- `src/camera_engine/__init__.py`
- `src/camera_engine/backends/__init__.py`
- `src/camera_engine/manager.py`

---

## 4. Automated Tests & Verification Evidence

| Verification Check | Command | Result |
|---|---|---|
| Phase 6 Camera Engine & Boundary Suite | `venv2\Scripts\python.exe -m pytest tests/test_phase6_camera_engine.py tests/test_camera_engine.py tests/test_phase1_foundation.py -v` | **34 passed**, 1 warning |
| Full Python Test Suite | `venv2\Scripts\python.exe -m pytest tests/ -q` | **457 passed**, 1 warning, 0 failed |
| Live Windows UVC Probe | `CameraManager([OpenCVBackend(max_devices=2), SonySDKBackend()]).discover()` | `BACKENDS: ['opencv']`, `sony_sdk` gracefully unavailable, `DISCOVERED: []` (no physical UVC camera attached on dev host during probe; physical booth hardware check remains an on-site sign-off item) |

---

## 5. Phase 6 Acceptance Criteria Sign-off

| Criterion | Status | Evidence |
|---|---|---|
| UVC discovery and capture work in test evidence | **MET** | Deterministic `OpenCVBackend`/`OpenCVCamera` discovery, resolution negotiation, JPEG capture, and clean shutdown verified in `test_phase6_camera_engine.py` & `test_camera_engine.py` |
| Mock adapter is never enabled in production | **MET** | Verified `MockBackend` registration, `connect_best(allow_mock=True)`, and manual `MockCamera` connect all fail closed under `APP_ENV=production` |
| Reconnection and device-loss behavior are verified | **MET** | Verified transient retry recovery, USB re-enumeration rediscovery, and clean total-loss failure without mock fallback |
| Vendor SDK adapters are isolated and optional | **MET** | Verified `SonySDKBackend` stays gracefully unavailable when absent while `OpenCVBackend` operates independently |

---

## 6. Next Phase Readiness

Phase 6 is complete. Ready to proceed to **Phase 7 (Capture Workflow)** upon approval:
- Enforce deterministic capture sequence state machine (`CREATED -> READY -> COUNTDOWN -> CAPTURING -> REVIEW/RETAKE -> COMPLETED/CANCELLED/RECOVERED`) driven by purchased entitlement quotas.
- Add crash/interruption session recovery persistence and deterministic timeout/cancellation handling with comprehensive automated tests.
