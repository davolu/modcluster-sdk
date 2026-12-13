"""Runtime backends. Each maps a registry "backend" name to a loader class."""
from __future__ import annotations

from typing import Dict, Type

from .base import Backend, CallableBackend
from .cr4_backend import Cr4Backend
from .lightgbm_backend import LightGBMBackend
from .numpy_backend import NumpyBackend
from .onnx_backend import OnnxBackend

BACKENDS: Dict[str, Type[Backend]] = {
    "onnx": OnnxBackend,
    "cr4": Cr4Backend,
    "numpy": NumpyBackend,
    "lightgbm": LightGBMBackend,
}


def register_backend(name: str, cls: Type[Backend]) -> None:
    """Plug in an extra backend (for example a new runtime) under a registry backend name."""
    BACKENDS[name] = cls


__all__ = ["Backend", "CallableBackend", "BACKENDS", "register_backend", "OnnxBackend", "Cr4Backend", "NumpyBackend", "LightGBMBackend"]
