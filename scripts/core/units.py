"""SI ↔ MAPDL 一致单位制（N-mm-tonne-s-K）换算（方案 §4 单位制决策）。

所有 YAML 中材料/边界以 SI 输入，脚本内调用本模块换算；换算表带自测（python units.py）。
防单位错是 ANSYS 脚本最高频事故源，报告须标注换算值。

换算逻辑（推导）：
- 长度 m→mm：×1e3；力 N 不变；应力/模量 Pa→MPa：×1e-6
- 密度 kg/m³ → tonne/mm³：×1e-12
- 导热 W/(m·K) → mW/(mm·K)：×1
- 比热 J/(kg·K) → mJ/(tonne·K)：×1e6
- 对流系数 W/(m²·K) → mW/(mm²·K)：×1e-3
- 热流密度 W/m² → mW/mm²：×1e-3
- 体积热源 W/m³ → mW/mm³：×1e-6
- 温度：K/°C 增量相同，绝对温度原样传入
"""
from __future__ import annotations

import math
import numbers


def _conv(value: float, factor: float, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, numbers.Real):
        raise ValueError(
            f"units: {name} 输入必须为有限数值（不接受 bool/字符串/非数值）: {value!r}"
        )
    v = float(value)
    if not math.isfinite(v):
        raise ValueError(f"units: {name} 输入必须为有限数值: {value!r}")
    result = v * factor
    if not math.isfinite(result):
        raise ValueError(f"units: {name} 换算结果非有限值: {value!r} * {factor!r} = {result!r}")
    return result


def modulus_pa_to_mpa(v): return _conv(v, 1e-6, "modulus")
def stress_pa_to_mpa(v): return _conv(v, 1e-6, "stress")
def density_kg_m3_to_t_mm3(v): return _conv(v, 1e-12, "density")
def conductivity_w_mk(v): return _conv(v, 1.0, "conductivity")
def specific_heat_j_kgk(v): return _conv(v, 1e6, "specific_heat")
def convection_w_m2k(v): return _conv(v, 1e-3, "convection_h")
def heat_flux_w_m2(v): return _conv(v, 1e-3, "heat_flux")
def heat_gen_w_m3(v): return _conv(v, 1e-6, "heat_gen")
def length_m_to_mm(v): return _conv(v, 1e3, "length")


def self_test() -> list[bool]:
    """对照已知物性（钢/铝）验证换算表；返回断言结果列表。"""
    cases = [
        # (描述, 实际值, 期望值)
        ("密度 钢 7850 kg/m³ → 7.85e-9 t/mm³", density_kg_m3_to_t_mm3(7850), 7.85e-9),
        ("比热 钢 460 J/kgK → 4.6e8", specific_heat_j_kgk(460), 4.6e8),
        ("导热 钢 50 W/mK → 50", conductivity_w_mk(50), 50.0),
        ("对流 10 W/m²K → 0.01", convection_w_m2k(10), 1e-2),
        ("热流 1e5 W/m² → 100", heat_flux_w_m2(1e5), 100.0),
        ("体积热源 1e6 W/m³ → 1", heat_gen_w_m3(1e6), 1.0),
        ("模量 2.1e11 Pa → 2.1e5 MPa", modulus_pa_to_mpa(2.1e11), 2.1e5),
        ("长度 0.1 m → 100 mm", length_m_to_mm(0.1), 100.0),
    ]
    results = []
    for desc, actual, expected in cases:
        ok = abs(actual - expected) <= abs(expected) * 1e-9 + 1e-30
        results.append(ok)
        print(f"{'PASS' if ok else 'FAIL'}  {desc}  实际={actual:g} 期望={expected:g}")
    return results


if __name__ == "__main__":
    import sys
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, OSError):
        pass
    sys.exit(0 if all(self_test()) else 1)
