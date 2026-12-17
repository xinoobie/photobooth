"""Hardware abstraction interfaces for Xinoobie Photobooth."""

from .manager import (
    CameraInterface,
    HardwareManager,
    PrinterInterface,
    TouchscreenInterface,
)

__all__ = [
    "CameraInterface",
    "HardwareManager",
    "PrinterInterface",
    "TouchscreenInterface",
]
