"""Camera Engine: universal camera layer.

Phase 1 names (Camera, CameraInfo, CameraManager, MockCamera, CameraProfile,
CameraProfileManager) are still exported for backward compatibility.
"""

from .base import (
    Camera, CameraBackend, CameraCapabilities, CameraError, CameraInfo,
    save_frame_jpeg, wait_for_fresh_frame,
)
from .backends import (
    MockBackend,
    MockCamera,
    OpenCVBackend,
    OpenCVCamera,
    SonySDKBackend,
)
from .manager import CameraManager, get_camera_manager, is_production_environment
from .profiles import CameraProfile, CameraProfileManager

__all__ = [
    "Camera", "CameraBackend", "CameraCapabilities", "CameraError", "CameraInfo",
    "CameraManager", "CameraProfile", "CameraProfileManager",
    "MockBackend", "MockCamera", "OpenCVBackend", "OpenCVCamera", "SonySDKBackend",
    "get_camera_manager", "is_production_environment",
    "save_frame_jpeg", "wait_for_fresh_frame",
]
