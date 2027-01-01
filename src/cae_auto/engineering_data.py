"""Workbench Engineering Data 命名材料库同步（v0.11.1 / Engineering Data 集成）。

- 从 ``config/material_library.yaml`` 生成 ANSYS Workbench / Mechanical 可导入的
  Engineering Data MatML XML（含 E/nu/rho + 可选 k/cp/屈服/抗拉）；
- 输出固定位置 ``materials/engineering_data/ANSYS-SKILL-Materials.xml``，作为
  Workbench "Engineering Data Sources" 用户库目录的源文件；
- 为 Mechanical 求解模板提供 ``material_xml_for_override(...)``：把当前 case 的
  命名材料编译成单材料 MatML XML，供生成脚本优先按 Engineering Data 命名材料赋材。

本模块只做离线 XML 生成与文件同步，不启动 ANSYS；仅依赖标准库 + materials.py。
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass
from html import escape
import json
import math
import os
from pathlib import Path
import re
import tempfile
import threading
import time
from typing import Any, Sequence, Iterator
import uuid
import xml.etree.ElementTree as ET

from cae_auto._utils import (
    fsync_directory as _fsync_directory,
    sha256_file as _sha256_file,
)
from cae_auto.materials import (
    ENV_LIBRARY_PATH as ENV_MATERIAL_LIBRARY_PATH,
    DEFAULT_LIBRARY_PATH,
    LibraryMaterial,
    MaterialLibrary,
    MaterialLibraryError,
    default_material_library,
    load_material_library,
    reset_material_library_cache,
)

DEFAULT_ENGINEERING_DATA_DIR = (
    Path(__file__).resolve().parents[2] / "materials" / "engineering_data"
)
DEFAULT_ENGINEERING_DATA_XML = (
    DEFAULT_ENGINEERING_DATA_DIR / "ANSYS-SKILL-Materials.xml"
)
ENV_LIBRARY_XML_PATH = "CAE_AUTO_ENGINEERING_DATA_XML"

# MatML document header verified against ANSYS 2025 R2 (v252) user-library
# import; keep version/date stable unless a new target release is validated.
_MATML_VERSION = "25.2.0.233"
_MATML_VERSION_DATE = "2025/6/12 11:41:00"
_DEFAULT_MATERIAL_CLASS = "Alloy"
# Mirror ansys/materials_import.py name constraints so both MatML generators
# accept/reject the same Engineering Data material names.  Keeping the
# patterns explicit here avoids importing the Mechanical script generator.
_MATERIAL_NAME_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_. -]{0,63}$")
_RESERVED_MATERIAL_NAMES = frozenset({"structural steel"})
_LIBRARY_SHA256_MARKER = "cae_auto.library_sha256"
_LIBRARY_SHA256_RE = re.compile(
    rf"{re.escape(_LIBRARY_SHA256_MARKER)}\s*[:=]\s*([0-9a-fA-F]{{64}})"
)

# NOTE: this metadata intentionally uses the compact ``<Units name="..."/>``
# form verified on v252 instead of the explicit ``<Unit><Name>Pa</Name></Unit>``
# tree in ansys/materials_import.py; keep the two generators aligned when
# touching unit declarations (P2-1).

_MATML_METADATA = """      <Metadata>
        <ParameterDetails id="pa0">
          <Name>Options Variable</Name>
          <Unitless />
        </ParameterDetails>
        <ParameterDetails id="pa1">
          <Name>Density</Name>
          <Units name="Density" />
        </ParameterDetails>
        <ParameterDetails id="pa2">
          <Name>Temperature</Name>
          <Units name="Temperature" />
        </ParameterDetails>
        <ParameterDetails id="pa3">
          <Name>Young's Modulus</Name>
          <Units name="Stress" />
        </ParameterDetails>
        <ParameterDetails id="pa4">
          <Name>Poisson's Ratio</Name>
          <Unitless />
        </ParameterDetails>
        <ParameterDetails id="pa5">
          <Name>Bulk Modulus</Name>
          <Units name="Stress" />
        </ParameterDetails>
        <ParameterDetails id="pa6">
          <Name>Shear Modulus</Name>
          <Units name="Stress" />
        </ParameterDetails>
        <ParameterDetails id="pa7">
          <Name>Thermal Conductivity</Name>
          <Units name="Thermal Conductivity" />
        </ParameterDetails>
        <ParameterDetails id="pa8">
          <Name>Specific Heat</Name>
          <Units name="Specific Heat Capacity" />
        </ParameterDetails>
        <ParameterDetails id="pa9">
          <Name>Tensile Yield Strength</Name>
          <Units name="Stress" />
        </ParameterDetails>
        <ParameterDetails id="pa10">
          <Name>Tensile Ultimate Strength</Name>
          <Units name="Stress" />
        </ParameterDetails>
        <PropertyDetails id="pr0">
          <Unitless />
          <Name>Density</Name>
        </PropertyDetails>
        <PropertyDetails id="pr1">
          <Unitless />
          <Name>Elasticity</Name>
        </PropertyDetails>
        <PropertyDetails id="pr2">
          <Unitless />
          <Name>Material Unique Id</Name>
        </PropertyDetails>
        <PropertyDetails id="pr3">
          <Unitless />
          <Name>Thermal Conductivity</Name>
        </PropertyDetails>
        <PropertyDetails id="pr4">
          <Unitless />
          <Name>Specific Heat</Name>
        </PropertyDetails>
        <PropertyDetails id="pr5">
          <Unitless />
          <Name>Tensile Yield Strength</Name>
        </PropertyDetails>
        <PropertyDetails id="pr6">
          <Unitless />
          <Name>Tensile Ultimate Strength</Name>
        </PropertyDetails>
      </Metadata>"""

_INTERPOLATION_PARAMETER = """            <ParameterValue parameter="pa0" format="string">
              <Data>Interpolation Options</Data>
              <Qualifier name="AlgorithmType">Linear Multivariate</Qualifier>
              <Qualifier name="Normalized">True</Qualifier>
              <Qualifier name="Cached">True</Qualifier>
            </ParameterValue>"""

_TEMPERATURE_PARAMETER = """            <ParameterValue parameter="pa2" format="float">
              <Data>7.88860905221012e-31</Data>
              <Qualifier name="Variable Type">Independent</Qualifier>
              <Qualifier name="Field Variable">Temperature</Qualifier>
              <Qualifier name="Default Data">22</Qualifier>
              <Qualifier name="Field Units">C</Qualifier>
              <Qualifier name="Upper Limit">Program Controlled</Qualifier>
              <Qualifier name="Lower Limit">Program Controlled</Qualifier>
            </ParameterValue>"""


@dataclass(frozen=True)
class EngineeringDataMaterial:
    """One named Engineering Data material card."""

    name: str
    description: str
    youngs_modulus_Pa: float
    poisson_ratio: float
    density_kg_m3: float
    thermal_conductivity_W_mK: float | None = None
    specific_heat_J_kgK: float | None = None
    yield_strength_Pa: float | None = None
    ultimate_strength_Pa: float | None = None
    material_class: str = _DEFAULT_MATERIAL_CLASS


def _num(value: float) -> str:
    value = float(value)
    if not math.isfinite(value):
        raise MaterialLibraryError(f"Engineering Data 物性值必须有限: {value!r}")
    return repr(value)


def _require_xml_safe_text(value: str, *, field: str) -> str:
    """Reject characters that are illegal in XML 1.0 text (control chars/surrogates)."""
    if not isinstance(value, str):
        raise MaterialLibraryError(f"Engineering Data {field} 必须为字符串，实际为 {type(value).__name__}")
    for char in value:
        code = ord(char)
        if code in (0x09, 0x0A, 0x0D):
            continue
        if code < 0x20 or code == 0x7F or 0xD800 <= code <= 0xDFFF or code in (0xFFFE, 0xFFFF):
            raise MaterialLibraryError(
                f"Engineering Data {field} 含非法 XML 控制字符 U+{code:04X}: {value!r}"
            )
    return value


def _validate_matml_xml(xml: str) -> None:
    """Verify generated MatML is well-formed and free of illegal control characters."""
    for char in xml:
        code = ord(char)
        if code < 0x20 and char not in "\t\n\r":
            raise MaterialLibraryError(
                f"生成的 Engineering Data XML 含非法控制字符 U+{code:04X}"
            )
        if code == 0x7F:
            raise MaterialLibraryError("生成的 Engineering Data XML 含非法控制字符 U+007F")
    try:
        ET.fromstring(xml)
    except ET.ParseError as exc:
        raise MaterialLibraryError(f"生成的 Engineering Data XML 非法（非 well-formed）: {exc}") from exc


def _positive_finite(value: Any, *, field: str, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise MaterialLibraryError(
            f"材料 {name!r} 的 {field} 必须为数值，实际为 {value!r}"
        )
    number = float(value)
    if not math.isfinite(number) or number <= 0.0:
        raise MaterialLibraryError(f"材料 {name!r} 的 {field} 必须为正有限数")
    return number


def _validate_material(material: EngineeringDataMaterial) -> None:
    name = material.name
    if not isinstance(name, str):
        raise MaterialLibraryError(
            f"Engineering Data 材料名必须为字符串，实际为 {type(name).__name__}"
        )
    # Check XML-illegal chars before pattern checks so the failure names the
    # root cause (and stays stable for existing diagnostics).
    _require_xml_safe_text(name, field="材料名")
    if not name or not name.isascii() or len(name) > 64:
        raise MaterialLibraryError(
            f"Engineering Data 材料名必须为 1-64 字符 ASCII: {name!r}"
        )
    if not _MATERIAL_NAME_PATTERN.fullmatch(name):
        raise MaterialLibraryError(
            "Engineering Data 材料名必须以字母数字开头，后续仅允许字母数字/下划线/点/空格/连字符: "
            f"{name!r}"
        )
    if name != name.strip():
        raise MaterialLibraryError(
            f"Engineering Data 材料名不能包含首尾空白: {name!r}"
        )
    if name.casefold() in _RESERVED_MATERIAL_NAMES:
        raise MaterialLibraryError(
            f"Engineering Data 材料名不能使用模板自带保留名称: {name!r}"
        )
    _require_xml_safe_text(material.description or "", field="description")
    material_class = material.material_class
    if (
        not isinstance(material_class, str)
        or not material_class.strip()
        or len(material_class) > 64
        or not material_class.isascii()
    ):
        raise MaterialLibraryError(
            f"材料 {name!r} 的 material_class 必须为 1-64 字符 ASCII: {material_class!r}"
        )
    _require_xml_safe_text(material_class, field="material_class")

    _positive_finite(material.youngs_modulus_Pa, field="youngs_modulus_Pa", name=name)
    if isinstance(material.poisson_ratio, bool) or not isinstance(
        material.poisson_ratio, (int, float)
    ):
        raise MaterialLibraryError(
            f"材料 {name!r} 的 poisson_ratio 必须为数值，实际为 {material.poisson_ratio!r}"
        )
    nu = float(material.poisson_ratio)
    if not math.isfinite(nu) or not (-1.0 < nu < 0.5):
        raise MaterialLibraryError(f"材料 {name!r} 的 nu 必须在 (-1, 0.5)")
    _positive_finite(material.density_kg_m3, field="density_kg_m3", name=name)

    optional_values: dict[str, float | None] = {}
    for field in (
        "thermal_conductivity_W_mK",
        "specific_heat_J_kgK",
        "yield_strength_Pa",
        "ultimate_strength_Pa",
    ):
        value = getattr(material, field)
        optional_values[field] = (
            None if value is None else _positive_finite(value, field=field, name=name)
        )
    yield_strength = optional_values["yield_strength_Pa"]
    ultimate_strength = optional_values["ultimate_strength_Pa"]
    if (
        yield_strength is not None
        and ultimate_strength is not None
        and ultimate_strength < yield_strength
    ):
        # Aligned with contract.models.StructuralProperties.validate_strengths.
        raise MaterialLibraryError(
            f"材料 {name!r} 的 ultimate_strength_Pa 不能小于 yield_strength_Pa"
        )


def _render_temperature_property(
    property_id: str, parameter_id: str, value: float, unit: str
) -> str:
    return f"""          <PropertyData property="{property_id}">
            <Data format="string">-</Data>
            <Qualifier name="Field Variable Compatible">Temperature</Qualifier>
{_INTERPOLATION_PARAMETER}
            <ParameterValue parameter="{parameter_id}" format="float">
              <Data>{_num(value)}</Data>
              <Qualifier name="Variable Type">Dependent</Qualifier>
              <Qualifier name="Offset">0 [{unit}]</Qualifier>
              <Qualifier name="Scale">1</Qualifier>
              <Qualifier name="Units">{unit}</Qualifier>
            </ParameterValue>
{_TEMPERATURE_PARAMETER}
          </PropertyData>"""


def _render_material_block(material: EngineeringDataMaterial) -> str:
    _validate_material(material)
    name = escape(material.name)
    description = escape(material.description or "CAE-AUTO Engineering Data material")
    material_class = escape(material.material_class)
    guid = str(uuid.uuid5(uuid.NAMESPACE_URL, "cae-auto-material/" + material.name))
    e_value = float(material.youngs_modulus_Pa)
    nu_value = float(material.poisson_ratio)
    bulk = e_value / (3.0 * (1.0 - 2.0 * nu_value))
    shear = e_value / (2.0 * (1.0 + nu_value))
    if not (
        math.isfinite(bulk)
        and math.isfinite(shear)
        and bulk > 0.0
        and shear > 0.0
    ):
        raise MaterialLibraryError(
            f"材料 {material.name!r} 推导的 K/G 非物理: K={bulk!r}, G={shear!r}"
        )
    blocks = [
        f"""      <Material>
        <BulkDetails>
          <Name>{name}</Name>
          <Description>{description}</Description>
          <Class>
            <Name>{material_class}</Name>
          </Class>
          <PropertyData property="pr0">
            <Data format="string">-</Data>
            <Qualifier name="Field Variable Compatible">Temperature</Qualifier>
{_INTERPOLATION_PARAMETER}
            <ParameterValue parameter="pa1" format="float">
              <Data>{_num(material.density_kg_m3)}</Data>
              <Qualifier name="Variable Type">Dependent</Qualifier>
            </ParameterValue>
{_TEMPERATURE_PARAMETER}
          </PropertyData>
          <PropertyData property="pr1">
            <Data format="string">-</Data>
            <Qualifier name="Behavior">Isotropic</Qualifier>
            <Qualifier name="Derive from">Young's Modulus and Poisson's Ratio</Qualifier>
            <Qualifier name="Field Variable Compatible">Temperature</Qualifier>
{_INTERPOLATION_PARAMETER}
            <ParameterValue parameter="pa3" format="float">
              <Data>{_num(e_value)}</Data>
              <Qualifier name="Variable Type">Dependent</Qualifier>
            </ParameterValue>
            <ParameterValue parameter="pa4" format="float">
              <Data>{_num(nu_value)}</Data>
              <Qualifier name="Variable Type">Dependent</Qualifier>
            </ParameterValue>
            <ParameterValue parameter="pa5" format="float">
              <Data>{_num(bulk)}</Data>
              <Qualifier name="Variable Type">Dependent</Qualifier>
            </ParameterValue>
            <ParameterValue parameter="pa6" format="float">
              <Data>{_num(shear)}</Data>
              <Qualifier name="Variable Type">Dependent</Qualifier>
            </ParameterValue>
{_TEMPERATURE_PARAMETER}
          </PropertyData>
          <PropertyData property="pr2">
            <Data format="string">-</Data>
            <Qualifier name="guid">{guid}</Qualifier>
            <Qualifier name="Display">False</Qualifier>
          </PropertyData>"""
    ]
    if material.thermal_conductivity_W_mK is not None:
        blocks.append(
            f"""          <PropertyData property="pr3">
            <Data format="string">-</Data>
            <Qualifier name="Behavior">Isotropic</Qualifier>
            <Qualifier name="Field Variable Compatible">Temperature</Qualifier>
{_INTERPOLATION_PARAMETER}
            <ParameterValue parameter="pa7" format="float">
              <Data>{_num(material.thermal_conductivity_W_mK)}</Data>
              <Qualifier name="Variable Type">Dependent</Qualifier>
              <Qualifier name="Offset">0 [W m^-1 C^-1]</Qualifier>
              <Qualifier name="Scale">1</Qualifier>
              <Qualifier name="Units">W m^-1 C^-1</Qualifier>
            </ParameterValue>
{_TEMPERATURE_PARAMETER}
          </PropertyData>"""
        )
    if material.specific_heat_J_kgK is not None:
        blocks.append(
            f"""          <PropertyData property="pr4">
            <Data format="string">-</Data>
            <Qualifier name="Definition">Constant Pressure</Qualifier>
            <Qualifier name="Field Variable Compatible">Temperature</Qualifier>
{_INTERPOLATION_PARAMETER}
            <ParameterValue parameter="pa8" format="float">
              <Data>{_num(material.specific_heat_J_kgK)}</Data>
              <Qualifier name="Variable Type">Dependent</Qualifier>
              <Qualifier name="Offset">0 [J kg^-1 C^-1]</Qualifier>
              <Qualifier name="Scale">1</Qualifier>
              <Qualifier name="Units">J kg^-1 C^-1</Qualifier>
            </ParameterValue>
{_TEMPERATURE_PARAMETER}
          </PropertyData>"""
        )
    if material.yield_strength_Pa is not None:
        blocks.append(
            f"""          <PropertyData property="pr5">
            <Data format="string">-</Data>
            <ParameterValue parameter="pa9" format="float">
              <Data>{_num(material.yield_strength_Pa)}</Data>
              <Qualifier name="Variable Type">Dependent</Qualifier>
              <Qualifier name="Offset">0 [Pa]</Qualifier>
              <Qualifier name="Scale">1</Qualifier>
              <Qualifier name="Units">Pa</Qualifier>
            </ParameterValue>
          </PropertyData>"""
        )
    if material.ultimate_strength_Pa is not None:
        blocks.append(
            f"""          <PropertyData property="pr6">
            <Data format="string">-</Data>
            <ParameterValue parameter="pa10" format="float">
              <Data>{_num(material.ultimate_strength_Pa)}</Data>
              <Qualifier name="Variable Type">Dependent</Qualifier>
              <Qualifier name="Offset">0 [Pa]</Qualifier>
              <Qualifier name="Scale">1</Qualifier>
              <Qualifier name="Units">Pa</Qualifier>
            </ParameterValue>
          </PropertyData>"""
        )
    blocks.append("        </BulkDetails>\n      </Material>")
    return "\n".join(blocks)


def build_materials_xml(
    materials: Sequence[EngineeringDataMaterial], *, library_sha256: str | None = None
) -> str:
    """Build one Engineering Data MatML XML document for the given materials."""
    if not materials:
        raise MaterialLibraryError("至少需要一个材料才能生成 Engineering Data XML")
    names: set[str] = set()
    for material in materials:
        if not isinstance(material.name, str):
            raise MaterialLibraryError(
                "Engineering Data 材料名必须为字符串，实际为 "
                f"{type(material.name).__name__}"
            )
        key = material.name.casefold()
        if key in names:
            raise MaterialLibraryError(
                f"Engineering Data 材料名重复（不区分大小写）: {material.name!r}"
            )
        names.add(key)
    blocks = "\n".join(_render_material_block(m) for m in materials)
    notes_hash = ""
    if library_sha256 is not None:
        digest = library_sha256.strip().lower() if isinstance(library_sha256, str) else ""
        if not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise MaterialLibraryError(
                f"library_sha256 必须为 64 位十六进制 SHA-256: {library_sha256!r}"
            )
        notes_hash = f"\n    <!-- {_LIBRARY_SHA256_MARKER}: {digest} -->"
    xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<EngineeringData version="{_MATML_VERSION}" versiondate="{_MATML_VERSION_DATE}">
  <Notes>{notes_hash}
  </Notes>
  <Materials>
    <MatML_Doc>
{blocks}
{_MATML_METADATA}
    </MatML_Doc>
  </Materials>
</EngineeringData>
"""
    _validate_matml_xml(xml)
    return xml


def material_from_library_entry(entry: LibraryMaterial) -> EngineeringDataMaterial:
    props = entry.properties
    return EngineeringDataMaterial(
        name=entry.grade,
        description=entry.source or f"CAE-AUTO material library entry {entry.grade}",
        youngs_modulus_Pa=float(props.youngs_modulus_Pa),
        poisson_ratio=float(props.poisson_ratio),
        density_kg_m3=float(props.density_kg_m3),
        thermal_conductivity_W_mK=(
            None
            if props.thermal_conductivity_W_mK is None
            else float(props.thermal_conductivity_W_mK)
        ),
        specific_heat_J_kgK=(
            None if props.specific_heat_J_kgK is None else float(props.specific_heat_J_kgK)
        ),
        yield_strength_Pa=(
            None if props.yield_strength_Pa is None else float(props.yield_strength_Pa)
        ),
        ultimate_strength_Pa=(
            None
            if props.ultimate_strength_Pa is None
            else float(props.ultimate_strength_Pa)
        ),
    )


def _library_source_sha256(library: MaterialLibrary) -> str:
    source_path = Path(library.source_path)
    if not source_path.is_file():
        raise MaterialLibraryError(
            f"材质库源文件不存在，无法计算 SHA-256: {source_path}"
        )
    try:
        return _sha256_file(source_path)
    except OSError as exc:
        raise MaterialLibraryError(
            f"材质库源文件无法读取，无法计算 SHA-256: {source_path}: {exc}"
        ) from exc


def _recorded_library_sha256(xml_path: Path) -> str | None:
    try:
        text = xml_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    match = _LIBRARY_SHA256_RE.search(text)
    if match is None:
        return None
    return match.group(1).lower()


def build_library_xml(library: MaterialLibrary | None = None) -> str:
    active = library if library is not None else default_material_library()
    return build_materials_xml(
        [material_from_library_entry(e) for e in active.entries],
        library_sha256=_library_source_sha256(active),
    )


def engineering_data_xml_path() -> Path:
    override = os.environ.get(ENV_LIBRARY_XML_PATH)
    if override:
        return Path(override).expanduser().resolve()
    return DEFAULT_ENGINEERING_DATA_XML


def sync_engineering_data_library(
    *, library: MaterialLibrary | None = None, output_path: str | Path | None = None
) -> Path:
    """从材质牌号库重建 Engineering Data 用户库 XML（原子写入）。"""
    active = library if library is not None else default_material_library()
    target = (
        Path(output_path).expanduser().resolve()
        if output_path is not None
        else engineering_data_xml_path()
    )
    target.parent.mkdir(parents=True, exist_ok=True)
    xml = build_library_xml(active)
    fd, temp_name = tempfile.mkstemp(
        prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent)
    )
    temp_path = Path(temp_name)
    try:
        if os.name != "nt":
            # mkstemp defaults to 0600; the shared Engineering Data library must
            # remain readable by other Workbench accounts.
            os.chmod(temp_path, 0o644)
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(xml)
            handle.flush()
            os.fsync(handle.fileno())
        # 再从磁盘回读校验一次（以实际落盘的 UTF-8 字节为准）；任何失败都
        # 在 os.replace 之前抛出，原用户库文件保持不变。
        _validate_matml_xml(temp_path.read_text(encoding="utf-8"))
        os.replace(temp_path, target)
        _fsync_directory(target.parent)
    except BaseException:
        temp_path.unlink(missing_ok=True)
        raise
    return target


def _override_float(
    material: Any, field: str, *, required: bool
) -> float | None:
    """Read a finite numeric override field with a clear library-level error."""
    if not hasattr(material, field):
        if required:
            raise MaterialLibraryError(
                f"材料 override 缺少必填字段 {field}: {type(material).__name__}"
            )
        return None
    raw = getattr(material, field)
    if raw is None:
        if required:
            raise MaterialLibraryError(
                f"材料 override 的必填字段 {field} 不能为 None: {type(material).__name__}"
            )
        return None
    if isinstance(raw, bool):
        raise MaterialLibraryError(
            f"材料 override 的 {field} 必须为有限数值，实际为 {raw!r}"
        )
    try:
        value = float(raw)
    except (TypeError, ValueError) as exc:
        raise MaterialLibraryError(
            f"材料 override 的 {field} 必须为有限数值，实际为 {raw!r}"
        ) from exc
    if not math.isfinite(value):
        raise MaterialLibraryError(
            f"材料 override 的 {field} 必须为有限数值，实际为 {raw!r}"
        )
    return value


def material_xml_for_override(material: Any) -> str:
    """为求解模板的单个材料 override 生成命名材料 Engineering Data XML（空材料返回空串）。

    ``material`` 可为 ``SingleMaterialOverride`` / ``UnifiedMaterialOverride``（至少有
    label / youngs_modulus_Pa / poisson_ratio / density_kg_m3）；若该 label 命中材质库且
    E/nu/rho 与库值一致，则对调用方未提供的 k/cp/屈服/抗拉字段逐个回填库值，调用方
    显式给出的字段（含强度覆盖）不会被库值静默覆盖。
    """
    if material is None:
        return ""
    raw_label = getattr(material, "label", "")
    if raw_label is None:
        raw_label = ""
    if not isinstance(raw_label, str):
        raise MaterialLibraryError(
            f"材料 override 的 label 必须为字符串，实际为 {type(raw_label).__name__}"
        )
    label = raw_label
    if not label:
        return ""
    e_value = _override_float(material, "youngs_modulus_Pa", required=True)
    nu_value = _override_float(material, "poisson_ratio", required=True)
    rho_value = _override_float(material, "density_kg_m3", required=True)
    if e_value is None or nu_value is None or rho_value is None:  # pragma: no cover
        raise MaterialLibraryError("材料 override 缺少 E/nu/rho 必填字段")
    k_value = _override_float(material, "thermal_conductivity_W_mK", required=False)
    cp_value = _override_float(material, "specific_heat_J_kgK", required=False)
    yield_value = _override_float(material, "yield_strength_Pa", required=False)
    uts_value = _override_float(material, "ultimate_strength_Pa", required=False)
    try:
        entry = default_material_library().get(label)
    except MaterialLibraryError:
        entry = None
    if entry is not None:
        lib_props = entry.properties
        if (
            abs(float(lib_props.youngs_modulus_Pa) - e_value)
            <= 1e-9 * max(1.0, abs(e_value))
            and abs(float(lib_props.poisson_ratio) - nu_value) <= 1e-9
            and abs(float(lib_props.density_kg_m3) - rho_value)
            <= 1e-9 * max(1.0, abs(rho_value))
        ):
            # Fill only fields the caller left unspecified; explicit overrides
            # (including strength fields) always win.
            if k_value is None:
                k_value = lib_props.thermal_conductivity_W_mK
            if cp_value is None:
                cp_value = lib_props.specific_heat_J_kgK
            if yield_value is None:
                yield_value = lib_props.yield_strength_Pa
            if uts_value is None:
                uts_value = lib_props.ultimate_strength_Pa
    material_entry = EngineeringDataMaterial(
        name=label,
        description=f"CAE-AUTO material override {label} (from case material resolution)",
        youngs_modulus_Pa=e_value,
        poisson_ratio=nu_value,
        density_kg_m3=rho_value,
        thermal_conductivity_W_mK=k_value,
        specific_heat_J_kgK=cp_value,
        yield_strength_Pa=yield_value,
        ultimate_strength_Pa=uts_value,
    )
    return build_materials_xml([material_entry])


def ensure_engineering_data_synced(
    *, force: bool = False, library: MaterialLibrary | None = None
) -> Path:
    """确保 XML 与材质库 YAML 内容一致；XML 内嵌 ``library_sha256`` 优先，旧 XML 按 mtime 降级。"""
    target = engineering_data_xml_path()
    if library is not None:
        source_path = Path(library.source_path)
    else:
        source_path = Path(
            os.environ.get(ENV_MATERIAL_LIBRARY_PATH, DEFAULT_LIBRARY_PATH)
        ).expanduser().resolve()
    if not source_path.is_file():
        raise MaterialLibraryError(f"材质库源文件不存在: {source_path}")
    if library is not None:
        source_sha256 = _library_source_sha256(library)
    else:
        try:
            source_sha256 = _sha256_file(source_path)
        except OSError as exc:
            raise MaterialLibraryError(
                f"材质库源文件无法读取，无法计算 SHA-256: {source_path}: {exc}"
            ) from exc
    if not force and target.is_file():
        recorded = _recorded_library_sha256(target)
        if recorded is not None:
            if recorded == source_sha256:
                return target
        else:
            # Legacy XML generated before content hashes were embedded: fall
            # back to the previous mtime rule (safe degrade; next sync embeds hash).
            try:
                if target.stat().st_mtime >= source_path.stat().st_mtime:
                    return target
            except OSError:
                pass
    return sync_engineering_data_library(library=library, output_path=target)


def _format_yaml_float(value: Any, *, field: str) -> str:
    """Format a finite float as a YAML 1.1 float scalar (always with a dot).

    PyYAML parses bare ``1e-05`` as a *string* because YAML 1.1 requires a
    decimal point before the exponent; non-finite values are rejected so
    ``inf``/``nan`` never leak into the library text.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise MaterialLibraryError(f"材质属性 {field} 必须为数值，实际为 {value!r}")
    number = float(value)
    if not math.isfinite(number):
        raise MaterialLibraryError(f"材质属性 {field} 必须为有限数，拒绝写入: {value!r}")
    text = repr(number)
    lower = text.lower()
    if "e" in lower:
        mantissa, exponent = lower.split("e", 1)
        if "." not in mantissa:
            mantissa += ".0"
        text = f"{mantissa}e{exponent}"
    elif "." not in text:
        text += ".0"
    return text


def format_library_entry_yaml(entry: dict[str, Any]) -> str:
    """把一个材质条目格式化为可追加到 material_library.yaml 的 YAML 片段。"""
    grade = str(entry["grade"])
    lines = [f"  - grade: {json.dumps(grade, ensure_ascii=False)}"]
    aliases = [str(a) for a in entry.get("aliases") or []]
    if aliases:
        lines.append(
            "    aliases: [" + ", ".join(json.dumps(a, ensure_ascii=False) for a in aliases) + "]"
        )
    source = str(entry.get("source") or "")
    if source:
        lines.append(f"    source: {json.dumps(source, ensure_ascii=False)}")
    lines.append("    properties:")
    props = entry.get("properties") or {}
    for key in (
        "youngs_modulus_Pa",
        "poisson_ratio",
        "density_kg_m3",
        "thermal_conductivity_W_mK",
        "specific_heat_J_kgK",
        "yield_strength_Pa",
        "ultimate_strength_Pa",
    ):
        if key in props and props[key] is not None:
            lines.append(
                f"      {key}: {_format_yaml_float(props[key], field=key)}"
            )
    return "\n".join(lines) + "\n"


def material_library_file_path() -> Path:
    raw = os.environ.get(ENV_MATERIAL_LIBRARY_PATH)
    if raw:
        return Path(raw).expanduser().resolve()
    return DEFAULT_LIBRARY_PATH


_APPEND_THREAD_LOCK = threading.RLock()
_LIBRARY_LOCK_TIMEOUT_S = 30.0


def _write_temp_bytes(target: Path, data: bytes) -> Path:
    """Write *data* to a same-directory temp file, fsync it, and return its path."""
    fd, temp_name = tempfile.mkstemp(
        prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent)
    )
    temp_path = Path(temp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
    except BaseException:
        temp_path.unlink(missing_ok=True)
        raise
    return temp_path


def _atomic_replace_bytes(target: Path, data: bytes) -> None:
    """Atomically replace *target* with *data* via temp file + os.replace."""
    temp_path = _write_temp_bytes(target, data)
    try:
        os.replace(temp_path, target)
        _fsync_directory(target.parent)
    except BaseException:
        temp_path.unlink(missing_ok=True)
        raise


def _ensure_lock_file_nonempty(handle) -> None:
    """Write the ``b"\\0"`` sentinel byte, but only while holding the lock.

    On Windows, ``LockFile`` regions are exclusive: an append-write issued
    before locking can land on offset 0 (EOF is still 0 for a fresh lock
    file) *inside a region another process just locked*, and fails with
    ``PermissionError``. Performing this write after acquiring the lock is
    always safe because a lock holder may write its own locked region.
    """
    handle.seek(0, os.SEEK_END)
    if handle.tell() == 0:
        handle.write(b"\0")
        handle.flush()


def _open_lock_file(
    lock_path: Path, *, deadline: float, timeout_s: float
) -> Any:
    """Open (creating if needed) the lock file with bounded retries.

    On Windows, two processes concurrently ``open``-ing the same freshly
    created lock file can each observe a transient ``PermissionError``
    ([Errno 13]) from ``CreateFileW`` while the other process's create/open
    is still in flight (external handle holders such as antivirus scanners
    trigger the same error). Retrying until the deadline turns that
    acquisition race into an ordinary wait instead of a hard failure.
    """
    while True:
        try:
            return open(lock_path, "a+b")
        except OSError as exc:
            if time.monotonic() >= deadline:
                raise MaterialLibraryError(
                    f"等待材质库写锁超时（{timeout_s}s）: {lock_path}"
                ) from exc
            time.sleep(0.05)


@contextmanager
def _library_append_lock(
    library_path: Path, *, timeout_s: float = _LIBRARY_LOCK_TIMEOUT_S
) -> Iterator[None]:
    """Serialize library read-modify-write across threads and processes.

    A separate ``.<name>.lock`` file is locked (not the YAML itself, because
    ``os.replace`` swaps the inode on POSIX and Windows refuses to replace a
    file that is currently open/locked).

    Both ``open`` and the offset-0 byte-region lock are retried under one
    deadline; the sentinel byte is written only after the lock is held --
    never before (see :func:`_ensure_lock_file_nonempty`).
    """
    lock_path = library_path.with_name(f".{library_path.name}.lock")
    with _APPEND_THREAD_LOCK:
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        deadline = time.monotonic() + timeout_s
        handle = _open_lock_file(lock_path, deadline=deadline, timeout_s=timeout_s)
        with handle:
            if os.name == "nt":
                import msvcrt

                handle.seek(0)
                while True:
                    try:
                        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                        break
                    except OSError as exc:
                        if time.monotonic() >= deadline:
                            raise MaterialLibraryError(
                                f"等待材质库写锁超时（{timeout_s}s）: {lock_path}"
                            ) from exc
                        time.sleep(0.05)
                try:
                    _ensure_lock_file_nonempty(handle)
                    yield
                finally:
                    try:
                        handle.seek(0)
                        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                    except OSError:
                        pass
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
                try:
                    _ensure_lock_file_nonempty(handle)
                    yield
                finally:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def append_material_entry_to_library(entry: dict[str, Any]) -> Path:
    """把新牌号追加到 material_library.yaml（保留原文件文本/注释），并校验可加载。

    写入流程：锁内读取原文件 → 写候选临时文件 → 用 ``load_material_library``
    校验临时文件 → 校验通过才原子 ``os.replace`` 覆盖库文件 → 重读校验；替换后
    校验失败则用临时文件 + ``os.replace`` 原子回滚到原始字节。
    """
    library_path = material_library_file_path()
    if not library_path.is_file():
        raise MaterialLibraryError(f"材质库文件不存在: {library_path}")
    with _library_append_lock(library_path):
        existing = load_material_library(library_path)
        grade = str(entry.get("grade") or "")
        if not grade.strip():
            raise MaterialLibraryError("新材质必须提供非空 grade")
        if existing.get(grade) is not None:
            raise MaterialLibraryError(
                f"材质库已存在牌号/别名 {grade!r}；如需修改请直接编辑 {library_path}"
            )
        original = library_path.read_bytes()
        try:
            text = original.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise MaterialLibraryError(f"材质库不是有效 UTF-8 文本: {library_path}: {exc}") from exc
        if not text.endswith("\n"):
            text += "\n"
        if not text.endswith("\n\n"):
            text += "\n"
        new_text = text + format_library_entry_yaml(entry)
        temp_path = _write_temp_bytes(library_path, new_text.encode("utf-8"))
        try:
            try:
                candidate = load_material_library(temp_path)
            except Exception as exc:
                raise MaterialLibraryError(
                    f"追加内容校验失败，材质库未修改: {exc}"
                ) from exc
            if candidate.get(grade) is None:
                raise MaterialLibraryError(
                    f"追加后未能加载新牌号 {grade!r}，材质库未修改"
                )
            os.replace(temp_path, library_path)
        finally:
            temp_path.unlink(missing_ok=True)
        reset_material_library_cache()
        try:
            updated = load_material_library(library_path)
            if updated.get(grade) is None:
                raise MaterialLibraryError(f"追加后未能加载新牌号 {grade!r}")
        except Exception as exc:
            _atomic_replace_bytes(library_path, original)
            reset_material_library_cache()
            if isinstance(exc, MaterialLibraryError) and "追加后未能加载新牌号" in str(exc):
                raise MaterialLibraryError(
                    f"{exc}，已原子回滚材质库"
                ) from exc
            raise MaterialLibraryError(
                f"追加后校验失败，已原子回滚材质库: {exc}"
            ) from exc
    return library_path


def material_library_yaml_entry(
    *,
    grade: str,
    youngs_modulus_Pa: float,
    poisson_ratio: float,
    density_kg_m3: float,
    thermal_conductivity_W_mK: float | None = None,
    specific_heat_J_kgK: float | None = None,
    yield_strength_Pa: float | None = None,
    ultimate_strength_Pa: float | None = None,
    aliases: Sequence[str] = (),
    source: str = "",
) -> dict[str, Any]:
    props: dict[str, float] = {
        "youngs_modulus_Pa": float(youngs_modulus_Pa),
        "poisson_ratio": float(poisson_ratio),
        "density_kg_m3": float(density_kg_m3),
    }
    for key, value in (
        ("thermal_conductivity_W_mK", thermal_conductivity_W_mK),
        ("specific_heat_J_kgK", specific_heat_J_kgK),
        ("yield_strength_Pa", yield_strength_Pa),
        ("ultimate_strength_Pa", ultimate_strength_Pa),
    ):
        if value is not None:
            props[key] = float(value)
    return {
        "grade": grade,
        "aliases": list(aliases),
        "source": source,
        "properties": props,
    }


__all__ = [
    "DEFAULT_ENGINEERING_DATA_DIR",
    "DEFAULT_ENGINEERING_DATA_XML",
    "ENV_LIBRARY_XML_PATH",
    "EngineeringDataMaterial",
    "append_material_entry_to_library",
    "build_library_xml",
    "build_materials_xml",
    "engineering_data_xml_path",
    "ensure_engineering_data_synced",
    "format_library_entry_yaml",
    "material_from_library_entry",
    "material_library_file_path",
    "material_library_yaml_entry",
    "material_xml_for_override",
    "sync_engineering_data_library",
]
