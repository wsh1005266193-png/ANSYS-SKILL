"""Mechanical 载荷数据模型（重力 / 节点力 / 压力）。

从 :mod:`cae_auto.ansys.mechanical_static_loads` 抽出，供 ``materials_import``
与载荷/脚本生成模块共用，避免二者在模块加载期循环导入。
旧路径 ``cae_auto.ansys.mechanical_static_loads.{ForceLoad,GravityLoad,PressureLoad}``
继续重导出同一类对象。
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from ._iron_helpers import is_finite_number as _finite_number, validate_face_ids


def _validate_face_ids(face_ids: tuple[int, ...], label: str) -> None:
    validate_face_ids(face_ids, label)


@dataclass(frozen=True)
class GravityLoad:
    """Uniform gravitational acceleration (body force = density * acceleration).

    ``direction`` is the physical pull direction (does not need to be a unit
    vector; it is normalized).  ``acceleration_m_s2`` is the magnitude, e.g.
    9.80665 for standard gravity.
    """

    acceleration_m_s2: float
    direction: tuple[float, float, float] = (0.0, 0.0, -1.0)

    def validate(self) -> None:
        if not _finite_number(self.acceleration_m_s2) or self.acceleration_m_s2 <= 0:
            raise ValueError("gravity.acceleration_m_s2 必须是有限正数")
        if len(self.direction) != 3 or not all(_finite_number(v) for v in self.direction):
            raise ValueError("gravity.direction 必须是 3 个有限数")
        if math.sqrt(sum(float(v) * float(v) for v in self.direction)) <= 0:
            raise ValueError("gravity.direction 不能是零向量")

    def acceleration_vector_m_s2(self) -> tuple[float, float, float]:
        """Physical gravitational acceleration vector (pull direction * magnitude)."""
        self.validate()
        dx, dy, dz = (float(v) for v in self.direction)
        norm = math.sqrt(dx * dx + dy * dy + dz * dz)
        a = float(self.acceleration_m_s2)
        return (a * dx / norm, a * dy / norm, a * dz / norm)


@dataclass(frozen=True)
class ForceLoad:
    """One nodal force object on a set of faces with three global components in N."""

    face_ids: tuple[int, ...]
    vector_N: tuple[float, float, float]

    def validate(self) -> None:
        _validate_face_ids(self.face_ids, "force.face_ids")
        if len(self.vector_N) != 3 or not all(_finite_number(v) for v in self.vector_N):
            raise ValueError("force.vector_N 必须是 3 个有限数")
        if all(float(v) == 0 for v in self.vector_N):
            raise ValueError("force.vector_N 不能是零向量")


@dataclass(frozen=True)
class PressureLoad:
    """One normal pressure load on a set of faces, magnitude in Pa (> 0)."""

    face_ids: tuple[int, ...]
    magnitude_Pa: float

    def validate(self) -> None:
        _validate_face_ids(self.face_ids, "pressure.face_ids")
        if not _finite_number(self.magnitude_Pa) or self.magnitude_Pa <= 0:
            raise ValueError("pressure.magnitude_Pa 必须是有限正数")


__all__ = ["ForceLoad", "GravityLoad", "PressureLoad"]
