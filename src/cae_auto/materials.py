"""材质牌号库与统一材料物性解析（v0.10.1 / P0-1）。

- ``config/material_library.yaml`` 保存牌号 → 物性（E/nu/rho/k/cp/屈服/抗拉）与来源注释；
- case 的 ``materials[].properties`` 省略时按 ``grade``（含 aliases）解析；
- 显式 ``properties`` 永远优先，且保持各 resolver 的「未应用字段显式拒绝」语义不变；
- 本模块只做离线查表与校验，不启动 ANSYS。
"""

from __future__ import annotations

from dataclasses import dataclass
import math
import os
from pathlib import Path
import re
import threading
from typing import Any, Literal, Sequence

from cae_auto.contract.loader import load_yaml_strict
from cae_auto.contract.models import MaterialSpec, StructuralProperties

SCHEMA_VERSION = "1.0"
ENV_LIBRARY_PATH = "CAE_AUTO_MATERIAL_LIBRARY"
DEFAULT_LIBRARY_PATH = (
    Path(__file__).resolve().parents[2] / "config" / "material_library.yaml"
)
# Library grades feed Engineering Data material names (1-64 ASCII chars); reject
# overlong/non-ASCII grades at load time instead of failing later at XML sync.
MAX_GRADE_CHARS = 64
STRUCTURAL_APPLIED_FIELDS: tuple[str, ...] = (
    "youngs_modulus_Pa",
    "poisson_ratio",
    "density_kg_m3",
)
_OPTIONAL_FIELDS = (
    "thermal_conductivity_W_mK",
    "specific_heat_J_kgK",
    "yield_strength_Pa",
    "ultimate_strength_Pa",
)
_ALL_FIELDS = STRUCTURAL_APPLIED_FIELDS + _OPTIONAL_FIELDS


class MaterialLibraryError(ValueError):
    """材质库加载失败或无法从库解析出所需物性。"""


class MaterialNotFoundError(MaterialLibraryError):
    """grade 既无显式 properties，也不在材质库中。"""


class MaterialIncompleteError(MaterialLibraryError):
    """材质库条目缺少当前路由需要的物性字段。"""


class UnknownMaterialGradeError(MaterialLibraryError):
    """材料牌号既不在材质库、也没有显式物性：不能静默回退到模型默认材料。"""


MODEL_DEFAULT_GRADE = "MODEL_DEFAULT"


def is_model_default_grade(grade: object) -> bool:
    """Special grade label that explicitly requests the imported model default material."""
    if not isinstance(grade, str):
        return False
    text = grade.strip().upper().replace("-", "_").replace(" ", "_")
    return text == MODEL_DEFAULT_GRADE or text.startswith(MODEL_DEFAULT_GRADE + "_")


def classify_material_input(material: MaterialSpec, *, has_grade=None) -> str:
    """Classify material input as explicit / library / model_default / unknown.

    Explicit properties always win (grade is only a label).  Without explicit
    properties, the grade must either be the MODEL_DEFAULT sentinel or exist in
    the material library; anything else is an unknown grade and must be fixed
    as input instead of silently using the model default material.
    """
    if material.properties is not None:
        return "explicit"
    grade = material.grade
    if is_model_default_grade(grade):
        return "model_default"
    lookup = has_grade or material_library_has_grade
    if lookup(grade):
        return "library"
    return "unknown"


def unknown_grade_message(grade: object, *, target: str = "材料") -> str:
    return (
        f"unknown_material_grade: {target} grade={grade!r} 不在材质库且未给显式 properties；"
        "不会回退到模型默认材料。请修正拼写/登记牌号，"
        "或显式把 grade 写成 MODEL_DEFAULT 表示允许使用导入模型默认材料"
    )


@dataclass(frozen=True)
class LibraryMaterial:
    grade: str
    aliases: tuple[str, ...]
    properties: StructuralProperties
    source: str


@dataclass(frozen=True)
class ResolvedStructuralMaterial:
    properties: StructuralProperties
    source: Literal["explicit", "library"]
    grade: str | None
    library_source: str | None


def _normalize_key(text: str) -> str:
    return re.sub(r"[\s_\-]+", "", text).casefold()


def _number(value: Any, *, field: str, grade: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise MaterialLibraryError(
            f"材质库条目 {grade!r} 的 {field} 必须为数值，实际为 {value!r}"
        )
    number = float(value)
    if not math.isfinite(number):
        raise MaterialLibraryError(
            f"材质库条目 {grade!r} 的 {field} 必须为有限数，实际为 {value!r}"
        )
    return number


def _grade_text(value: Any, *, field: str, index: int) -> str:
    """Validate a grade/alias label used for library lookup."""
    if not isinstance(value, str) or not value.strip():
        raise MaterialLibraryError(
            f"材质库 materials[{index}].{field} 必须为非空字符串"
        )
    if len(value) > MAX_GRADE_CHARS:
        raise MaterialLibraryError(
            f"材质库 materials[{index}].{field} 超过 {MAX_GRADE_CHARS} 字符: {value!r}"
        )
    if not value.isascii():
        raise MaterialLibraryError(
            f"材质库 materials[{index}].{field} 必须为 ASCII 牌号: {value!r}"
        )
    if any(ord(char) < 0x20 or ord(char) == 0x7F for char in value):
        raise MaterialLibraryError(
            f"材质库 materials[{index}].{field} 含控制字符: {value!r}"
        )
    return value


class MaterialLibrary:
    def __init__(self, entries: Sequence[LibraryMaterial], source_path: Path):
        self.source_path = source_path
        self._entries = tuple(entries)
        self._by_key: dict[str, LibraryMaterial] = {}
        for entry in self._entries:
            keys = [entry.grade, *entry.aliases]
            for key in keys:
                normalized = _normalize_key(key)
                if not normalized:
                    raise MaterialLibraryError(
                        f"材质库条目 {entry.grade!r} 含空牌号/别名"
                    )
                existing = self._by_key.get(normalized)
                if existing is not None and existing.grade != entry.grade:
                    raise MaterialLibraryError(
                        f"材质库牌号/别名冲突: {key!r} 同时匹配 {existing.grade!r} 与 {entry.grade!r}"
                    )
                self._by_key[normalized] = entry

    @property
    def entries(self) -> tuple[LibraryMaterial, ...]:
        return self._entries

    def get(self, grade: str) -> LibraryMaterial | None:
        if not isinstance(grade, str) or not grade.strip():
            return None
        return self._by_key.get(_normalize_key(grade))

    def __contains__(self, grade: str) -> bool:
        return self.get(grade) is not None


def _parse_properties(raw: Any, *, grade: str) -> StructuralProperties:
    if not isinstance(raw, dict):
        raise MaterialLibraryError(f"材质库条目 {grade!r} 的 properties 必须为 mapping")
    unknown = sorted(set(raw) - set(_ALL_FIELDS))
    if unknown:
        raise MaterialLibraryError(
            f"材质库条目 {grade!r} 的 properties 含未知字段: {', '.join(unknown)}"
        )
    values: dict[str, float] = {}
    for field in _ALL_FIELDS:
        if field in raw and raw[field] is not None:
            values[field] = _number(raw[field], field=field, grade=grade)
    missing = [field for field in STRUCTURAL_APPLIED_FIELDS if field not in values]
    if missing:
        raise MaterialLibraryError(
            f"材质库条目 {grade!r} 缺少必填结构物性: {', '.join(missing)}"
        )
    try:
        return StructuralProperties(**values)
    except ValueError as exc:
        raise MaterialLibraryError(
            f"材质库条目 {grade!r} 物性非法: {exc}"
        ) from exc


def load_material_library(path: str | Path | None = None) -> MaterialLibrary:
    library_path = (
        Path(path).expanduser().resolve()
        if path is not None
        else Path(os.environ.get(ENV_LIBRARY_PATH, DEFAULT_LIBRARY_PATH))
        .expanduser()
        .resolve()
    )
    if not library_path.is_file():
        raise MaterialLibraryError(f"材质库文件不存在: {library_path}")
    raw = load_yaml_strict(library_path, label="材质库")
    if not isinstance(raw, dict):
        raise MaterialLibraryError(f"材质库顶层必须是 mapping: {library_path}")
    if raw.get("schema_version") != SCHEMA_VERSION:
        raise MaterialLibraryError(
            f"材质库 schema_version 必须为 {SCHEMA_VERSION!r}，收到 {raw.get('schema_version')!r}"
        )
    raw_entries = raw.get("materials")
    if not isinstance(raw_entries, list) or not raw_entries:
        raise MaterialLibraryError("材质库 materials 必须为非空列表")
    entries: list[LibraryMaterial] = []
    seen_grades: set[str] = set()
    for index, item in enumerate(raw_entries):
        if not isinstance(item, dict):
            raise MaterialLibraryError(f"材质库 materials[{index}] 必须为 mapping")
        unknown = sorted(set(item) - {"grade", "aliases", "properties", "source"})
        if unknown:
            raise MaterialLibraryError(
                f"材质库 materials[{index}] 含未知字段: {', '.join(unknown)}"
            )
        grade = item.get("grade")
        if not isinstance(grade, str) or not grade.strip():
            raise MaterialLibraryError(f"材质库 materials[{index}].grade 必须为非空字符串")
        grade = _grade_text(grade, field="grade", index=index)
        normalized_grade = _normalize_key(grade)
        if normalized_grade in seen_grades:
            raise MaterialLibraryError(f"材质库存在重复牌号: {grade!r}")
        seen_grades.add(normalized_grade)
        aliases_raw = item.get("aliases", [])
        if not isinstance(aliases_raw, list) or any(
            not isinstance(alias, str) or not alias.strip() for alias in aliases_raw
        ):
            raise MaterialLibraryError(f"材质库条目 {grade!r} 的 aliases 必须为非空字符串列表")
        aliases = [
            _grade_text(alias, field="aliases[]", index=index) for alias in aliases_raw
        ]
        source = item.get("source", "")
        if not isinstance(source, str):
            raise MaterialLibraryError(f"材质库条目 {grade!r} 的 source 必须为字符串")
        entries.append(
            LibraryMaterial(
                grade=grade,
                aliases=tuple(aliases),
                properties=_parse_properties(item.get("properties"), grade=grade),
                source=source.strip(),
            )
        )
    return MaterialLibrary(entries, library_path)


_DEFAULT_LIBRARY_CACHE: tuple[tuple[str, int, int], MaterialLibrary] | None = None
_DEFAULT_LIBRARY_LOCK = threading.RLock()


def _default_library_path() -> Path:
    return (
        Path(os.environ.get(ENV_LIBRARY_PATH, DEFAULT_LIBRARY_PATH))
        .expanduser()
        .resolve()
    )


def _default_library_cache_key() -> tuple[str, int, int]:
    """Cache key includes path + mtime/size so env/file changes invalidate it."""
    path = _default_library_path()
    try:
        stat = path.stat()
    except OSError:
        return (str(path), -1, -1)
    return (str(path), stat.st_mtime_ns, stat.st_size)


def default_material_library() -> MaterialLibrary:
    global _DEFAULT_LIBRARY_CACHE
    with _DEFAULT_LIBRARY_LOCK:
        key = _default_library_cache_key()
        cached = _DEFAULT_LIBRARY_CACHE
        if cached is not None and cached[0] == key:
            return cached[1]
        library = load_material_library()
        # Store the pre-load key so an external modification racing the load
        # forces a reload on the next call instead of blessing stale entries.
        _DEFAULT_LIBRARY_CACHE = (key, library)
        return library


def reset_material_library_cache() -> None:
    """清空默认库缓存（测试或运行中更新材质库后使用）。"""
    global _DEFAULT_LIBRARY_CACHE
    with _DEFAULT_LIBRARY_LOCK:
        _DEFAULT_LIBRARY_CACHE = None


def _filtered_library_properties(
    entry: LibraryMaterial,
    *,
    applied_fields: Sequence[str],
    target: str,
) -> StructuralProperties:
    fields = tuple(applied_fields)
    unknown = [field for field in fields if field not in _ALL_FIELDS]
    if unknown:
        raise MaterialLibraryError(f"applied_fields 含未知物性字段: {', '.join(unknown)}")
    missing = [field for field in STRUCTURAL_APPLIED_FIELDS if field not in fields]
    if missing:
        raise MaterialLibraryError(
            "applied_fields 必须包含 youngs_modulus_Pa/poisson_ratio/density_kg_m3；缺少 "
            + ", ".join(missing)
        )
    values: dict[str, float] = {}
    incomplete: list[str] = []
    for field in fields:
        value = getattr(entry.properties, field)
        if value is None:
            incomplete.append(field)
        else:
            values[field] = float(value)
    if incomplete:
        raise MaterialIncompleteError(
            f"材质库条目 {entry.grade!r} 缺少材料 {target!r} 所需物性: "
            + ", ".join(incomplete)
        )
    return StructuralProperties(**values)


def resolve_structural_material(
    material: MaterialSpec,
    *,
    applied_fields: Sequence[str] = STRUCTURAL_APPLIED_FIELDS,
    library: MaterialLibrary | None = None,
) -> ResolvedStructuralMaterial:
    """解析一个 MaterialSpec 的结构物性：显式 properties 优先，否则查牌号库。"""
    if material.properties is not None:
        return ResolvedStructuralMaterial(
            properties=material.properties,
            source="explicit",
            grade=material.grade,
            library_source=None,
        )
    if not isinstance(material.grade, str) or not material.grade.strip():
        raise MaterialNotFoundError(
            f"材料 {material.target!r} 缺少显式 material.properties(E/nu/rho) 且未给 grade"
        )
    active_library = library if library is not None else default_material_library()
    entry = active_library.get(material.grade)
    if entry is None:
        raise MaterialNotFoundError(
            f"材料 {material.target!r} 缺少显式 material.properties(E/nu/rho)，"
            f"且 grade={material.grade!r} 不在材质库中（{active_library.source_path}）；"
            "请在 case 中显式提供 properties，或在 config/material_library.yaml 添加该牌号"
        )
    return ResolvedStructuralMaterial(
        properties=_filtered_library_properties(
            entry, applied_fields=applied_fields, target=material.target
        ),
        source="library",
        grade=entry.grade,
        library_source=entry.source or None,
    )


def material_library_has_grade(grade: str | None, *, library: MaterialLibrary | None = None) -> bool:
    if not isinstance(grade, str) or not grade.strip():
        return False
    active_library = library if library is not None else default_material_library()
    return active_library.get(grade) is not None


__all__ = [
    "DEFAULT_LIBRARY_PATH",
    "ENV_LIBRARY_PATH",
    "LibraryMaterial",
    "MAX_GRADE_CHARS",
    "MaterialIncompleteError",
    "MODEL_DEFAULT_GRADE",
    "UnknownMaterialGradeError",
    "classify_material_input",
    "is_model_default_grade",
    "unknown_grade_message",
    "MaterialLibrary",
    "MaterialLibraryError",
    "MaterialNotFoundError",
    "ResolvedStructuralMaterial",
    "STRUCTURAL_APPLIED_FIELDS",
    "default_material_library",
    "load_material_library",
    "material_library_has_grade",
    "reset_material_library_cache",
    "resolve_structural_material",
]
