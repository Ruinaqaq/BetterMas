"""Bundled ONNX model resolution for the offline icon solver."""

from __future__ import annotations

import os
from pathlib import Path

from ._common import LocalIconUnavailable

MODEL_NAMES = ("direction.onnx", "locate.onnx", "siamese.onnx")


def model_dir() -> Path:
    """Directory holding the bundled ONNX models (override with BETTERMAS_ICON_MODEL_DIR)."""

    override = os.environ.get("BETTERMAS_ICON_MODEL_DIR", "").strip()
    if override:
        return Path(override)
    return Path(__file__).resolve().parent / "models"


def get_model_path(name: str) -> Path:
    path = model_dir() / name
    if not path.is_file():
        raise LocalIconUnavailable(f"本地图标识别模型缺失：{name}")
    return path


def icon_solver_ready() -> bool:
    """Whether local inference dependencies and all bundled models are present."""

    try:
        import cv2  # noqa: F401
        import numpy  # noqa: F401
        import onnxruntime  # noqa: F401
    except Exception:  # noqa: BLE001 - optional runtime dependency
        return False
    base = model_dir()
    return all((base / name).is_file() for name in MODEL_NAMES)
