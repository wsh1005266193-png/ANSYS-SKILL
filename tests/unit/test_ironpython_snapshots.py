"""IronPython 模板抽离试点的渲染快照硬门槛（WP9）。

记录模板片段抽取前 ``harmonic_response`` 各代表性输入的渲染 SHA-256；
任何后续模板/片段修改都必须保持字节级一致（或单独证明语义等价）。
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from cae_auto.ansys.harmonic_response import (
    render_harmonic_response_readback,
    render_harmonic_response_setup,
)
from cae_auto.ansys.mesh_script import MeshOptions
from cae_auto.contract import load_case_file
from cae_auto.contract.models import (
    BodyExtremeCentroidRule,
    HarmonicResponseSpec,
)
from cae_auto.planning.harmonic_resolver import build_harmonic_response_setup_from_case

ROOT = Path(__file__).resolve().parents[2]
FIXTURE_DIR = ROOT / "cases" / "_benchmarks" / "rv_case"

# 抽取 snippets 之前记录的字节级快照（sha256 of UTF-8 script）。
EXPECTED_SHA256 = {
    "force_default": "5bbb3b99ee226d77e779c8e50ff3773484f484c4accd0849c1fd05507c624d4b",
    "pressure": "07eececd796b54ce0057a1d23313da63fa0a40c43c1bde71589ec3e9a865cdb5",
    "overrides": "c2e10bd9824c474a56d53cd69f1c5f60c123a6b23af87043b0c654dc32dbeb7a",
    "readback": "8eb4ae9487b1d4a426b7f8c22168d99a57570d813b433377cbfe88e91ffc3cb7",
    "force_with_mesh": "8548f8bc37d30a8ce71a474801a35c8754464df48f35499f2495ff82617e58f1",
}


@pytest.fixture(scope="module")
def base_case():
    return load_case_file(FIXTURE_DIR / "case.yaml").case


@pytest.fixture(scope="module")
def inventory() -> dict:
    return json.loads((FIXTURE_DIR / "observed_inventory.json").read_text(encoding="utf-8"))


def harmonic_spec(**updates) -> HarmonicResponseSpec:
    data = {
        "method": "msup",
        "excitation": {
            "type": "force",
            "target": "face:F_load",
            "amplitude": 100.0,
            "phase_deg": 0.0,
        },
        "frequency_range": {"start_Hz": 20.0, "end_Hz": 2000.0, "points": 20},
        "damping_ratio": 0.02,
    }
    data.update(updates)
    return HarmonicResponseSpec(**data)


def make_case(base_case, **updates):
    rules = {
        **base_case.selection_rules,
        "face:F_load": BodyExtremeCentroidRule(
            mode="body_extreme_centroid",
            bodies=[1],
            axis="X",
            side="max",
            tolerance_raw=1.0e-6,
            min_area_raw=100.0,
        ),
    }
    payload = {
        "random_vibration": None,
        "harmonic_response": harmonic_spec(),
        "selection_rules": rules,
    }
    payload.update(updates)
    return base_case.model_copy(update=payload)


def build(case, inventory, **kwargs):
    kwargs.setdefault("element_size_mm", 2.0)
    return build_harmonic_response_setup_from_case(case, inventory, **kwargs)


def test_rendered_scripts_match_pre_extraction_snapshots(
    base_case, inventory: dict
) -> None:
    default_setup = build(make_case(base_case), inventory).setup

    pressure_spec = harmonic_spec(
        excitation={
            "type": "pressure",
            "target": "face:F_load",
            "amplitude": 1000.0,
            "phase_deg": 0.0,
        }
    )
    pressure_setup = build(
        make_case(base_case, harmonic_response=pressure_spec), inventory
    ).setup
    overrides_setup = build(
        make_case(base_case),
        inventory,
        element_size_mm=1.5,
        maximum_modes=10,
        outputs=("total_deformation",),
        result_prefix="custom_prefix",
        force_direction_axis="X",
    ).setup

    rendered = {
        "force_default": render_harmonic_response_setup(default_setup),
        "pressure": render_harmonic_response_setup(pressure_setup),
        "overrides": render_harmonic_response_setup(overrides_setup),
        "readback": render_harmonic_response_readback(),
        "force_with_mesh": render_harmonic_response_setup(
            default_setup,
            mesh_options=MeshOptions(element_order="linear", growth_rate=1.3),
        ),
    }
    assert set(rendered) == set(EXPECTED_SHA256)
    for name, script in rendered.items():
        assert script.isascii(), name
        compile(script, f"harmonic_snapshot_{name}.py", "exec")
        digest = hashlib.sha256(script.encode("utf-8")).hexdigest()
        assert digest == EXPECTED_SHA256[name], (
            f"{name} 渲染输出发生字节变化: {digest} != {EXPECTED_SHA256[name]}"
        )


def _discover_ironpython_ipy() -> Path | None:
    candidates: list[Path] = []
    root_value = os.environ.get("AWP_ROOT252")
    if root_value:
        root = Path(root_value)
        candidates.extend(
            (
                root / "commonfiles" / "IronPython" / "ipy.exe",
                root.parent / "commonfiles" / "IronPython" / "ipy.exe",
            )
        )
    which = shutil.which("ipy.exe")
    if which:
        candidates.append(Path(which))
    candidates.append(
        Path(r"G:\Program Files\ANSYS Inc\v252\commonfiles\IronPython\ipy.exe")
    )
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def test_rendered_scripts_compile_under_ironpython_27(
    tmp_path: Path, base_case, inventory: dict
) -> None:
    ipy = _discover_ironpython_ipy()
    if ipy is None:
        pytest.skip("未找到 IronPython 2.7 ipy.exe（设置 AWP_ROOT252 可启用）")
    setup_script = render_harmonic_response_setup(
        build(make_case(base_case), inventory).setup,
        mesh_options=MeshOptions(element_order="linear", growth_rate=1.3),
    )
    readback_script = render_harmonic_response_readback()
    names = {"setup.py": setup_script, "readback.py": readback_script}
    commands: list[str] = []
    for name, text in names.items():
        path = tmp_path / name
        path.write_text(text, encoding="ascii")
        commands.append("compile(open(%r).read(), %r, 'exec')" % (str(path), name))
    proc = subprocess.run(
        [str(ipy), "-c", "; ".join(commands)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
        env=dict(os.environ, PYTHONUTF8="1"),
    )
    assert proc.returncode == 0, (
        f"IronPython 2.7 compile failed rc={proc.returncode}\n"
        f"stdout={proc.stdout}\nstderr={proc.stderr}"
    )
