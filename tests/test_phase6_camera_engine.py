"""Phase 6 tests: UVC discovery/capture, production mock guard, reconnect, capabilities, Sony SDK."""

from __future__ import annotations

import cv2
import numpy as np
import pytest

from camera_engine import (
    Camera,
    CameraBackend,
    CameraCapabilities,
    CameraManager,
    MockBackend,
    MockCamera,
    OpenCVBackend,
    OpenCVCamera,
    SonySDKBackend,
    is_production_environment,
)


class _StubCamera(Camera):
    backend_name = "stub"

    def __init__(
        self,
        device_id: str,
        display_name: str = "Studio UVC",
        *,
        fail_connects: int = 0,
        caps: CameraCapabilities | None = None,
    ) -> None:
        super().__init__(device_id, display_name)
        self.fail_connects = fail_connects
        self.connect_calls = 0
        self.iso_calls: list[int] = []
        self._connected = False
        self._frame_counter = 0
        if caps is not None:
            self.capabilities = caps

    def connect(self) -> bool:
        self.connect_calls += 1
        if self.connect_calls <= self.fail_connects:
            self._connected = False
            return False
        self._connected = True
        return True

    def disconnect(self) -> bool:
        self._connected = False
        self._preview_running = False
        return True

    def is_connected(self) -> bool:
        return self._connected

    def read_frame(self):
        if not self._connected:
            return None
        self._frame_counter += 1
        return np.full((120, 160, 3), 90, np.uint8)

    def frame_id(self) -> int:
        return self._frame_counter

    def set_iso(self, iso: int) -> bool:
        self.iso_calls.append(iso)
        return True


class _StubBackend(CameraBackend):
    name = "stub_uvc"

    def __init__(self, cameras: list[Camera]) -> None:
        self.cameras = list(cameras)

    def discover(self, busy_ids=()):
        busy = set(busy_ids)
        return [c for c in self.cameras if c.device_id not in busy]


class TestProductionMockGuard:
    def test_mock_backend_and_fallback_strictly_blocked_in_production(self, monkeypatch):
        monkeypatch.setenv("APP_ENV", "production")
        assert is_production_environment() is True

        mgr = CameraManager([_StubBackend([]), MockBackend()])
        # MockBackend must not be registered in production
        assert "mock" not in mgr.get_health()["registered_backends"]

        # Even explicit allow_mock=True must fail closed in production
        assert mgr.connect_best(allow_mock=True) is None
        health = mgr.get_health()
        assert health["connected"] is False
        assert health["production_mock_blocked"] is True
        assert health["last_error"] == "mock_fallback_blocked_in_production"

        # Manually registered MockCamera also cannot connect in production
        mock = MockCamera()
        mgr.register(mock)
        assert mgr.connect(mock.device_id) is False
        assert not mock.is_connected()


class TestReconnectionAndDeviceLoss:
    def test_reconnect_retries_with_backoff_and_recovers(self):
        cam = _StubCamera("uvc:0", fail_connects=0)
        mgr = CameraManager([_StubBackend([cam])])
        assert mgr.connect_best() is not None

        # Simulate transient disconnect: first reconnect attempt fails, second succeeds
        cam._connected = False
        cam.connect_calls = 0
        cam.fail_connects = 1
        assert mgr.reconnect_active(max_attempts=3, backoff_seconds=0.0) is True
        assert cam.is_connected() is True
        assert mgr.get_health()["reconnect_attempts"] == 2
        assert mgr.get_health()["last_error"] is None

    def test_reconnect_recovers_via_rediscovery_when_usb_device_reenumerates(self):
        old_cam = _StubCamera("uvc:0", display_name="Sony ZV-E10 UVC")
        backend = _StubBackend([old_cam])
        mgr = CameraManager([backend])
        assert mgr.connect_best() is not None

        # Old handle permanently dead; OS re-enumerated the same camera at uvc:2
        old_cam._connected = False
        old_cam.fail_connects = 99
        new_cam = _StubCamera("uvc:2", display_name="Sony ZV-E10 UVC")
        backend.cameras = [new_cam]

        assert mgr.reconnect_active(max_attempts=1, backoff_seconds=0.0, allow_rediscovery=True) is True
        assert mgr.get_active() is new_cam
        assert new_cam.is_connected() is True

    def test_total_device_loss_returns_false_without_mock_fallback(self, monkeypatch):
        monkeypatch.setenv("APP_ENV", "production")
        cam = _StubCamera("uvc:0")
        backend = _StubBackend([cam])
        mgr = CameraManager([backend])
        assert mgr.connect_best() is not None

        cam._connected = False
        cam.fail_connects = 99
        backend.cameras = []

        assert mgr.reconnect_active(max_attempts=2, backoff_seconds=0.0) is False
        assert mgr.get_health()["connected"] is False
        assert mgr.get_health()["last_error"] == "reconnect_failed:uvc:0"


class TestCapabilitiesAndVendorSDK:
    def test_apply_control_respects_camera_capabilities(self):
        no_iso = _StubCamera("uvc:basic", caps=CameraCapabilities(iso_control=False))
        with_iso = _StubCamera("uvc:pro", caps=CameraCapabilities(iso_control=True))
        mgr = CameraManager([_StubBackend([no_iso, with_iso])])
        mgr.discover()

        assert mgr.connect("uvc:basic") is True
        assert mgr.check_capability("iso_control") is False
        assert mgr.apply_control("iso", 400) is False
        assert no_iso.iso_calls == []

        assert mgr.connect("uvc:pro") is True
        assert mgr.check_capability("iso_control") is True
        assert mgr.apply_control("iso", 400) is True
        assert with_iso.iso_calls == [400]

    def test_sony_sdk_backend_is_isolated_and_optional(self, monkeypatch):
        monkeypatch.delenv("SONY_CAMERA_SDK_ENABLED", raising=False)
        sony = SonySDKBackend()
        assert sony.is_available() is False
        assert sony.discover() == []

        # Even if env flag is set, missing SDK module stays unavailable cleanly
        monkeypatch.setenv("SONY_CAMERA_SDK_ENABLED", "1")
        assert sony.is_available() is False
        assert sony.discover() == []

        # CameraManager stays operational with OpenCV/stub backends when Sony SDK absent
        mgr = CameraManager([_StubBackend([_StubCamera("uvc:0")]), sony])
        assert mgr.get_health()["registered_backends"] == ["stub_uvc"]
        assert mgr.connect_best() is not None


class TestUVCDiscoveryAndCaptureEvidence:
    def test_opencv_uvc_discovery_and_still_capture(self, monkeypatch, tmp_path):
        """Deterministic UVC backend evidence with mocked VideoCapture."""
        import camera_engine.backends.opencv_backend as ocv_mod

        class _FakeCap:
            def __init__(self, idx, *_args):
                self._idx = idx
                self._opened = idx == 0
                self._props = {
                    cv2.CAP_PROP_FRAME_WIDTH: 1280.0,
                    cv2.CAP_PROP_FRAME_HEIGHT: 720.0,
                }

            def isOpened(self):
                return self._opened

            def set(self, prop, val):
                self._props[prop] = float(val)
                return True

            def get(self, prop):
                return self._props.get(prop, 0.0)

            def read(self):
                if not self._opened:
                    return False, None
                w = int(self._props.get(cv2.CAP_PROP_FRAME_WIDTH, 640))
                h = int(self._props.get(cv2.CAP_PROP_FRAME_HEIGHT, 480))
                return True, np.full((h, w, 3), 110, np.uint8)

            def release(self):
                self._opened = False

        monkeypatch.setattr(
            ocv_mod,
            "_open_capture",
            lambda idx: (_FakeCap(idx), cv2.CAP_DSHOW) if idx == 0 else None,
        )
        monkeypatch.setattr(ocv_mod, "_windows_device_names", lambda: ["USB UVC Camera 0"])

        backend = OpenCVBackend(max_devices=2, resolution=(1280, 720))
        mgr = CameraManager([backend])
        discovered = mgr.discover()
        assert len(discovered) == 1
        assert discovered[0].device_id == "opencv:0"
        assert discovered[0].backend == "opencv"

        info = mgr.connect_best()
        assert info is not None
        assert info.device_id == "opencv:0"
        path = mgr.capture(save_dir=tmp_path, prefix="uvc_test")
        assert path is not None
        img = cv2.imdecode(np.fromfile(path, np.uint8), cv2.IMREAD_COLOR)
        assert img is not None and img.shape == (720, 1280, 3)

        mgr.shutdown()
        assert mgr.is_camera_connected() is False
