"""Offline regression checks for the ANSYS adapter gate hardening (audit fixes)."""

from __future__ import annotations

import json

import pytest

from cae_auto.ansys import (
    fatigue_static,
    harmonic_response,
    inventory,
    material_thermal_props,
    materials_import,
    mechanical_bolts,
    mechanical_static,
    mechanical_static_loads,
    mechanical_thermal,
    modal_random,
    modal_shock,
    prestressed_modal_random,
    static_readback,
    thermal_static_chain,
    thermal_structural,
    topology_static,
    transient_structural,
    workbench_batch,
)


def test_zero_arg_readback_scripts_compile_ascii_and_validate_states() -> None:
    renderers = (
        static_readback.render_mechanical_static_readback,
        mechanical_thermal.render_mechanical_thermal_readback,
        material_thermal_props.render_thermal_material_readback,
        materials_import.render_multi_material_readback,
        modal_random.render_modal_random_readback,
        prestressed_modal_random.render_prestressed_modal_random_readback,
        modal_shock.render_modal_shock_readback,
        mechanical_bolts.render_mechanical_bolts_readback,
        thermal_structural.render_thermal_structural_readback,
        topology_static.render_topology_static_readback,
        harmonic_response.render_harmonic_response_readback,
        transient_structural.render_transient_structural_readback,
    )
    for renderer in renderers:
        script = renderer()
        assert script.isascii(), renderer.__name__
        compile(script, renderer.__name__ + ".py", "exec")
        assert 'OUT["readback_status"] = "OK"' in script, renderer.__name__
        assert 'OUT["readback_status"] = "FAIL"' in script, renderer.__name__


def test_static_and_thermal_setup_solve_gates_and_status_keys() -> None:
    static = mechanical_static._TEMPLATE
    assert 'require_solved(analysis, "Static analysis")' in static
    assert 'require_solved(analysis.Solution, "Static Solution")' in static
    assert 'require_metric(deformation, "Maximum", "TotalDeformation")' in static
    assert '"setup_complete": "1"' in static
    assert '"readback_status": "OK"' in static
    loads = mechanical_static_loads._TEMPLATE
    assert 'require_solved(analysis, "Static analysis")' in loads
    assert '"setup_complete": "1"' in loads
    assert '"readback_status": "OK"' in loads
    imported = materials_import._SETUP_TEMPLATE
    assert 'require_solved(analysis, "Static analysis")' in imported
    assert '"setup_complete": "1"' in imported
    bolts = mechanical_bolts._SETUP_TEMPLATE
    assert 'require_solved(analysis, "Static analysis")' in bolts
    assert '"setup_complete": "1"' in bolts
    thermal = mechanical_thermal._SETUP_TEMPLATE
    assert '"PhysicsType"' in thermal
    assert 'physics == "thermal"' in thermal
    assert 'require_solved(analysis, "Thermal analysis")' in thermal
    assert 'require_solved(analysis.Solution, "Thermal Solution")' in thermal
    assert 'require_metric(temperature_result, "Maximum", "TemperatureResult")' in thermal
    assert "probe_result_error" not in thermal
    assert '"setup_complete": "1"' in thermal


def test_readback_state_and_validation_markers() -> None:
    static = static_readback.render_mechanical_static_readback()
    assert 'out["solution_state"] = clean(getattr(solution, "ObjectState", "Unknown"))' in static
    assert 'if out["analysis_state"] != "Solved":' in static
    assert 'if out["solution_state"] != "Solved":' in static
    assert 'if not out["results"]:' in static
    assert 'required result %s missing after update' in static

    thermal = mechanical_thermal.render_mechanical_thermal_readback()
    assert 'OUT["analysis_state"]' in thermal
    assert 'OUT["solution_state"]' in thermal
    assert "TemperatureResult missing after update" in thermal
    assert "no thermal result objects after update" in thermal

    mat_thermal = material_thermal_props.render_thermal_material_readback()
    assert 'OUT["analysis_state"]' in mat_thermal
    assert 'OUT["solution_state"]' in mat_thermal
    assert "no thermal result objects after update" in mat_thermal
    assert "TemperatureResult missing after update" in mat_thermal

    modal_rv = modal_random.render_modal_random_readback()
    assert "expected one Modal analysis after update" in modal_rv
    assert "expected one Random Vibration analysis after update" in modal_rv
    assert "no random vibration result objects after update" in modal_rv

    prestressed = prestressed_modal_random.render_prestressed_modal_random_readback()
    assert "expected one Static analysis after update" in prestressed
    assert "expected one Modal analysis after update" in prestressed
    assert "no random vibration result objects after update" in prestressed
    assert 'if len(rv_analyses) > 1:' in prestressed

    shock = modal_shock.render_modal_shock_readback()
    assert "expected one Modal analysis after update" in shock
    assert "expected one Response Spectrum analysis after update" in shock
    assert "no response spectrum result objects after update" in shock

    bolts = mechanical_bolts.render_mechanical_bolts_readback()
    assert "allow_nan=False" in bolts
    assert "JSON encoding failed" in bolts
    assert "required result %s missing after update" in bolts

    harmonic = harmonic_response.render_harmonic_response_readback()
    assert "requested_outputs" in harmonic
    assert "refusing to treat Maximum as amplitude" in harmonic
    assert "if output_name not in requested_outputs:" in harmonic

    transient = transient_structural.render_transient_structural_readback()
    assert 'clean(getattr(a, "AnalysisType", "")).lower() == "modal"' in transient
    assert "expected exactly one Modal analysis in readback" in transient


def test_harmonic_amplitude_failure_is_fatal_and_saved_objects_used() -> None:
    template = harmonic_response._SETUP_TEMPLATE
    assert "cannot set TotalDeformation Amplitude=True" in template
    assert "cannot set EquivalentStress Amplitude=True" in template
    assert "Amplitude after solve is" in template
    assert 'obj = DATA.get(key)' in template
    assert "DATA.get(key)" in template
    assert 'RES["readback_status"] = "OK"' in template


def test_saved_objects_used_in_dynamic_read_results() -> None:
    for template in (
        modal_random._SETUP_TEMPLATE,
        prestressed_modal_random._SETUP_TEMPLATE,
        modal_shock._SETUP_TEMPLATE,
    ):
        assert 'DATA.get("directional_deformation")' in template
        assert 'DATA.get("equivalent_stress")' in template
        assert 'result_of(solution, "DirectionalDeformation")' not in template
        assert 'result_of(solution, "EquivalentStressPSD")' not in template
        assert 'result_of(solution, "EquivalentStressRS")' not in template


def test_thermal_structural_global_and_probe_result_prefixes() -> None:
    rb = thermal_structural.render_thermal_structural_readback()
    assert 'prefix + "_probe_result_" + k' in rb
    assert 'tag = prefix + "_result_" + k' in rb
    assert "required global result %s missing in %s after update" in rb
    assert "duplicate analysis prefix %r after update" in rb
    setup = thermal_structural._SETUP_TEMPLATE
    assert "expected one thermal analysis, got %d" in setup
    assert "expected one structural analysis, got %d" in setup


def test_topology_strict_gates_and_logs() -> None:
    setup = topology_static._TOPOLOGY_SETUP_TEMPLATE
    assert "ObjectiveType readback mismatch" in setup
    assert "integer fallback %d would change the requested value" in setup
    assert "constraint.DefineBy readback mismatch" in setup
    assert "constraint.PercentageToRetain readback mismatch" in setup
    assert "if evaluate_error is not None:" in setup
    assert 'WARN:" + message' not in setup
    assert 'copy_solver_log(static, "solve_out_static.txt")' in setup
    assert 'copy_solver_log(topo, "solve_out_topology.txt")' in setup
    assert '"topology_requested_max_iterations": MAX_ITERATIONS' in setup
    rb = topology_static.render_topology_static_readback()
    assert "topology PercentageToRetain mismatch" in rb
    assert "topology constraint DefineBy mismatch" in rb
    assert "topology ObjectiveType mismatch" in rb
    assert "topology max_iterations requested" in rb
    assert "setup results.json missing for topology request verification" in rb
    assert "TopologyDensity state after reopen is" in rb


def test_fatigue_log_active_material_and_status() -> None:
    setup = fatigue_static._SETUP_MAIN_TEMPLATE
    assert 'copy_solver_log(analysis, "solve_out_fatigue.txt")' in setup
    assert '"setup_complete": "1"' in setup
    assert '"readback_status": "OK"' in setup
    rb = fatigue_static._READBACK_TEMPLATE
    assert "active_material_names" in rb
    assert "material_name == active_name" in rb
    assert "has no S-N Curve table" in rb


def test_modal_shock_rs_load_state_must_be_fully_defined() -> None:
    template = modal_shock._SETUP_TEMPLATE
    assert "RSAcceleration state after configuration is" in template
    assert 'raise Exception(RES["rs_load_state_error"])' in template
    assert 'RES["rs_load_state_warning"]' not in template


def test_thermal_static_chain_rejects_multipoint_tables() -> None:
    template = thermal_static_chain._SETUP_TEMPLATE
    assert "variable.GetAsDouble(1)" in template
    assert "refusing to overwrite only data point 0 of a multi-point table" in template
    rb = thermal_static_chain._READBACK_TEMPLATE
    assert 'checks["material_k_single_point"]' in rb
    assert 'checks["material_cp_single_point"]' in rb


def test_modal_random_frequency_table_stops_at_blank_line() -> None:
    text = (
        "*** FREQUENCIES FROM MODAL SOLVE ***\n"
        "    MODE   FREQUENCY\n"
        "       1     10.0\n"
        "\n"
        "       2     20.0\n"
    )
    assert modal_random.extract_modal_frequencies(text) == (10.0,)


def test_workbench_journal_checks_readback_status_before_done(tmp_path) -> None:
    geom = tmp_path / "model.stp"
    geom.write_text("dummy", encoding="ascii")
    journal = workbench_batch.render_workbench_journal(
        tmp_path / "round", template="Static Structural", geometry_file=geom
    )
    assert journal.isascii()
    compile(journal, "journal.wbjn", "exec")
    assert "import json" in journal
    assert 'readback_data.get("readback_status") != "OK"' in journal
    assert 'for flag in ("error", "analysis_error", "materials_error"):' in journal
    assert journal.index("readback_status") < journal.index('write_text(os.path.join(ROUND_DIR, "DONE"), "ok")')


def test_inventory_read_rejects_empty_or_inconsistent_bodies(tmp_path) -> None:
    (tmp_path / "inventory.json").write_text(
        json.dumps({"schema_version": "1.0", "body_count": 0, "bodies": []}), encoding="utf-8"
    )
    with pytest.raises(ValueError, match="bodies 为空"):
        inventory.read_inventory(tmp_path)
    (tmp_path / "inventory.json").write_text(
        json.dumps({"schema_version": "1.0", "body_count": 2, "bodies": [{"index": 0}]}), encoding="utf-8"
    )
    with pytest.raises(ValueError, match="不一致"):
        inventory.read_inventory(tmp_path)
    (tmp_path / "inventory.json").write_text(
        json.dumps({"schema_version": "1.0", "body_count": 1, "bodies": [{"index": 0}]}), encoding="utf-8"
    )
    assert inventory.read_inventory(tmp_path)["body_count"] == 1
    assert "no bodies in imported Mechanical model" in inventory.mechanical_inventory_script()
