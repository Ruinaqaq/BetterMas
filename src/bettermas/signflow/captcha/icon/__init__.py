"""Entry point for the offline Geetest v4 icon captcha solver.

Adapted from wulu-geetest-bypass-icon 0.2.1 (MIT License).
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Literal

from ._common import (
    LocalIconUnavailable,
    UnsupportedModelError,
    UnsupportedQuestionError,
)
from .models import icon_solver_ready
from .solver import IconType, solve_icon

__all__ = [
    "IconType",
    "LocalIconUnavailable",
    "UnsupportedModelError",
    "UnsupportedQuestionError",
    "detect_icon_type",
    "icon_solver_ready",
    "solve_icon",
]


def detect_icon_type(paths: Sequence[str]) -> IconType:
    """Infer icon captcha subtype from ``/load`` ``ques`` resource paths."""

    if any("icon_arrows" in path or "icon_material" in path for path in paths):
        return "direction"
    if any(path.lstrip("/").startswith("static_resources/icon/") for path in paths):
        return "similarity"
    return "direction"
