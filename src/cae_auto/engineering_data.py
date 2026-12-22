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

from dataclasses import dataclass
from html import escape
import json
import math
import os
from pathlib import Path
import tempfile
from typing import Any, Sequence
import uuid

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

ENGINEERING_DATA_SCHEMA_VERSION = "1.0"
DEFAULT_ENGINEERING_DATA_DIR = (
    Path(__file__).resolve().parents[2] / "materials" / "engineering_data"
)
DEFAULT_ENGINEERING_DATA_XML = (
    DEFAULT_ENGINEERING_DATA_DIR / "ANSYS-SKILL-Materials.xml"
)
ENV_LIBRARY_XML_PATH = "CAE_AUTO_ENGINEERING_DATA_XML"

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


def _num(value: float) -> str:
    value = float(value)
    if not math.isfinite(value):
        raise MaterialLibraryError(f"Engineering Data 物性值必须有限: {value!r}")
    return repr(value)


def _validate_material(material: EngineeringDataMaterial) -> None:
    name = material.name
    if not name or not name.isascii() or len(name) > 64:
        raise MaterialLibraryError(
            f"Engineering Data 材料名必须为 1-64 字符 ASCII: {name!r}"
        )
    if not math.isfinite(material.youngs_modulus_Pa) or material.youngs_modulus_Pa <= 0:
        raise MaterialLibraryError(f"材料 {name!r} 的 E 必须为正有限数")
    if not (-1.0 < material.poisson_ratio < 0.5):
        raise MaterialLibraryError(f"材料 {name!r} 的 nu 必须在 (-1, 0.5)")
    if not math.isfinite(material.density_kg_m3) or material.density_kg_m3 <= 0:
        raise MaterialLibraryError(f"材料 {name!r} 的 rho 必须为正有限数")
    for field in (
        "thermal_conductivity_W_mK",
        "specific_heat_J_kgK",
        "yield_strength_Pa",
        "ultimate_strength_Pa",
    ):
        value = getattr(material, field)
        if value is not None and (not math.isfinite(value) or value <= 0):
            raise MaterialLibraryError(f"材料 {name!r} 的 {field} 必须为正有限数")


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
    guid = str(uuid.uuid5(uuid.NAMESPACE_URL, "cae-auto-material/" + material.name))
    e_value = float(material.youngs_modulus_Pa)
    nu_value = float(material.poisson_ratio)
    bulk = e_value / (3.0 * (1.0 - 2.0 * nu_value))
    shear = e_value / (2.0 * (1.0 + nu_value))
    blocks = [
        f"""      <Material>
        <BulkDetails>
          <Name>{name}</Name>
          <Description>{description}</Description>
          <Class>
            <Name>Alloy</Name>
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


def build_materials_xml(materials: Sequence[EngineeringDataMaterial]) -> str:
    """Build one Engineering Data MatML XML document for the given materials."""
    if not materials:
        raise MaterialLibraryError("至少需要一个材料才能生成 Engineering Data XML")
    names: set[str] = set()
    for material in materials:
        key = material.name.casefold()
        if key in names:
            raise MaterialLibraryError(
                f"Engineering Data 材料名重复（不区分大小写）: {material.name!r}"
            )
        names.add(key)
    blocks = "\n".join(_render_material_block(m) for m in materials)
    xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<EngineeringData version="25.2.0.233" versiondate="2025/6/12 11:41:00">
  <Notes>
  </Notes>
  <Materials>
    <MatML_Doc>
{blocks}
{_MATML_METADATA}
    </MatML_Doc>
  </Materials>
</EngineeringData>
"""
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


def build_library_xml(library: MaterialLibrary | None = None) -> str:
    active = library if library is not None else default_material_library()
    return build_materials_xml([material_from_library_entry(e) for e in active.entries])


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
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(xml)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, target)
    except BaseException:
        temp_path.unlink(missing_ok=True)
        raise
    return target


def material_xml_for_override(material: Any) -> str:
    """为求解模板的单个材料 override 生成命名材料 Engineering Data XML（空材料返回空串）。

    ``material`` 可为 ``SingleMaterialOverride`` / ``UnifiedMaterialOverride``（至少有
    label / youngs_modulus_Pa / poisson_ratio / density_kg_m3）；若该 label 命中材质库且
    E/nu/rho 与库值一致，则附带库里的 k/cp/屈服/抗拉字段。
    """
    if material is None:
        return ""
    label = str(getattr(material, "label", "") or "")
    if not label:
        return ""
    e_value = float(getattr(material, "youngs_modulus_Pa"))
    nu_value = float(getattr(material, "poisson_ratio"))
    rho_value = float(getattr(material, "density_kg_m3"))
    k_value = getattr(material, "thermal_conductivity_W_mK", None)
    cp_value = getattr(material, "specific_heat_J_kgK", None)
    yield_value = getattr(material, "yield_strength_Pa", None)
    uts_value = getattr(material, "ultimate_strength_Pa", None)
    try:
        entry = default_material_library().get(label)
    except MaterialLibraryError:
        entry = None
    if entry is not None and k_value is None and cp_value is None:
        lib_props = entry.properties
        if (
            abs(float(lib_props.youngs_modulus_Pa) - e_value)
            <= 1e-9 * max(1.0, abs(e_value))
            and abs(float(lib_props.poisson_ratio) - nu_value) <= 1e-9
            and abs(float(lib_props.density_kg_m3) - rho_value)
            <= 1e-9 * max(1.0, abs(rho_value))
        ):
            k_value = lib_props.thermal_conductivity_W_mK
            cp_value = lib_props.specific_heat_J_kgK
            yield_value = lib_props.yield_strength_Pa
            uts_value = lib_props.ultimate_strength_Pa
    material_entry = EngineeringDataMaterial(
        name=label,
        description=f"CAE-AUTO material override {label} (from case material resolution)",
        youngs_modulus_Pa=e_value,
        poisson_ratio=nu_value,
        density_kg_m3=rho_value,
        thermal_conductivity_W_mK=None if k_value is None else float(k_value),
        specific_heat_J_kgK=None if cp_value is None else float(cp_value),
        yield_strength_Pa=None if yield_value is None else float(yield_value),
        ultimate_strength_Pa=None if uts_value is None else float(uts_value),
    )
    return build_materials_xml([material_entry])


def ensure_engineering_data_synced(
    *, force: bool = False, library: MaterialLibrary | None = None
) -> Path:
    """若 XML 不存在或比材质库 YAML 旧则重建；否则直接返回已有 XML 路径。"""
    target = engineering_data_xml_path()
    if not force and target.is_file():
        if library is not None:
            source_mtime = library.source_path.stat().st_mtime
        else:
            raw_path = Path(
                os.environ.get(ENV_MATERIAL_LIBRARY_PATH, DEFAULT_LIBRARY_PATH)
            ).expanduser().resolve()
            source_mtime = raw_path.stat().st_mtime if raw_path.is_file() else 0.0
        if target.stat().st_mtime >= source_mtime:
            return target
    return sync_engineering_data_library(library=library, output_path=target)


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
            lines.append(f"      {key}: {repr(float(props[key]))}")
    return "\n".join(lines) + "\n"


def material_library_file_path() -> Path:
    raw = os.environ.get(ENV_MATERIAL_LIBRARY_PATH)
    if raw:
        return Path(raw).expanduser().resolve()
    return DEFAULT_LIBRARY_PATH


def append_material_entry_to_library(entry: dict[str, Any]) -> Path:
    """把新牌号追加到 material_library.yaml（保留原文件文本/注释），并校验可加载。"""
    library_path = material_library_file_path()
    if not library_path.is_file():
        raise MaterialLibraryError(f"材质库文件不存在: {library_path}")
    existing = load_material_library(library_path)
    grade = str(entry.get("grade") or "")
    if not grade.strip():
        raise MaterialLibraryError("新材质必须提供非空 grade")
    if existing.get(grade) is not None:
        raise MaterialLibraryError(
            f"材质库已存在牌号/别名 {grade!r}；如需修改请直接编辑 {library_path}"
        )
    original = library_path.read_bytes()
    text = original.decode("utf-8")
    if not text.endswith("\n"):
        text += "\n"
    if not text.endswith("\n\n"):
        text += "\n"
    new_text = text + format_library_entry_yaml(entry)
    fd, temp_name = tempfile.mkstemp(
        prefix=f".{library_path.name}.", suffix=".tmp", dir=str(library_path.parent)
    )
    temp_path = Path(temp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(new_text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, library_path)
        reset_material_library_cache()
        try:
            updated = load_material_library(library_path)
        except Exception:
            library_path.write_bytes(original)
            reset_material_library_cache()
            raise
        if updated.get(grade) is None:
            library_path.write_bytes(original)
            reset_material_library_cache()
            raise MaterialLibraryError(f"追加后未能加载新牌号 {grade!r}，已回滚材质库")
    finally:
        temp_path.unlink(missing_ok=True)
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
