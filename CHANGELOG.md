# Changelog

All notable versions of `ANSYS-SKILL` / `cae_auto`.

## [0.5.0] - 2026-12-18

### Added

- Independent mesh-only capability under `cae_auto.meshing`, two separate domain modules (no cross-imports of rules; only `common` and `backends` shared):
  - `mesh-structural`: structural mesh in ANSYS Mechanical (`Static Structural` host; default quadratic; auto/explicit sizing; curvature capture; body/face local sizing) for static, transient, modal, random-vibration/PSD, response-spectrum and topology-optimization pre-processing.
  - `mesh-thermal`: solid-conduction branch only (`kind: thermal`, `medium: solid`; `Steady-State Thermal` host; default linear; thermal-specific relaxed gates). `medium: fluid` (Fluent CFD/conjugate heat transfer) is explicitly rejected as reserved/out of current scope; probe notes in `docs/mesh_fluid_notes.md`.
- `config/mesh_defaults.yaml` with independent `structural` and `thermal.solid` sections; templates `templates/mesh_*.yaml`; benchmark cases under `cases/mesh/`; strict YAML contracts (unknown/duplicate keys, bool-as-number, bad refinements rejected).
- Post-`GenerateMesh` control readback verification: global size, element order before/after, `UseAdaptiveSizing=False`, curvature angle, growth rate, per-refinement kinds/entity IDs/size/behavior/name/type/suppressed/location.
- Automatic mesh preview `mesh_preview.png` via Mechanical `ExtAPI.Graphics.ExportImage` (batch mode verified) and ANSYS-native volume quality warning/error counts in reports.
- **Single-session multi-level studies** (`--all-levels`): one Workbench/Mechanical cold start; per level delete old sizing controls, `ClearGeneratedData()`, re-apply controls, `GenerateMesh()`, read back metrics and export `mesh_preview_<level>.png`. Measured: structural beam 3 levels in 65.9 s wall (Mechanical session 8.0 s) vs three separate cold starts; thermal-solid beam 67.1 s wall (session 7.6 s). Results equal per-level single runs (2110/6313/13376 nodes; 348/1200/2695 elements).
- Final-backend real evidence: structural beam 3-level study `fastS` (succeeded, all gates/controls pass), thermal-solid beam 3-level study `fastT` (succeeded), clean beam `fastB`, `program_controlled`+Hard `fastPH`; Cantilever `fastQ` honestly `quality_failed` (EQ min 0.0947, AR max 16.563; 2 gates fail, manifest failed). Reports refreshed: `reports/mesh_structural.md`, `reports/mesh_thermal_solid.md`, `docs/MESHING.md` §7.
- Real-model reference delivery for the SIM-GEOM-OPT optimized DZ097 part: 1.5 mm quadratic mesh (406,024 nodes / 239,555 elements) with screenshot, openable Workbench project and report in `G:\能力\网格划分结果\`; user accepted the appearance as a reference. That delivered run used an experimental `MeshOptimization=True + TargetQuality=0.30` setting which is **deferred by user request and NOT part of the default backend**.
- 1699 new offline unit tests under `tests/unit/mesh/`; full `tests/unit` suite 2418 passed (2 pre-existing PyVista warnings). Includes 32 study-backend tests (template rendering/IronPython 2.7 compile, read result, multi-level success/quality_failed/missing-level/adaptive-readback-failure paths).

### Fixed (independent audits + real-model findings)

- **Mandatory fix #1 (kept, user-requested)**: v252 default `UseAdaptiveSizing=True` ignored an explicit global `ElementSize` (real DZ097 part: 2.0/1.5/1.0 mm produced identical mesh statistics). Backend now sets `mesh.UseAdaptiveSizing=False`, re-reads it after `GenerateMesh`, and fails controls if the readback is not `False`; final benchmarks confirm global size now changes mesh counts (clean beam 225 vs old 80 elements; thermal beam 400 vs old 336 elements at medium).
- Mechanical mesh-only script sets `ElementSize` last (v252 clears it when `CaptureCurvature` is toggled); every control is re-read after `GenerateMesh`.
- Control verification compares readback location IDs, sizing name/type/suppressed, curvature angle, growth rate and element order after mesh; body refinements compare mapped geo-body IDs correctly.
- Metric identity check is fail-closed when `metric` is missing or mismatched; gate evaluation rejects bool/non-finite values and fails closed on missing metrics.
- `inventory` now writes `model_sha256` (additive field; real run `meshinv01` verified against the model); mesh specs enforce the binding by default, mismatch/missing rejected unless `allow_unverified_inventory: true` explicitly. Refinements preflight rejects out-of-range body indices, unknown face IDs and overlapping controls; input bytes captured before launch for snapshots.
- RunManifest stage status aligns with mesh outcome (`quality_failed`/`failed` never recorded as succeeded); study runs reject empty/duplicate levels and execute coarse→medium→fine (single level reports monotonic observation `null`); quality-failure error stays `null` (not `mech_status.txt: OK`); cleanup errors in multi-level runs fail closed; a later level's fatal error no longer wipes earlier completed levels; study setup timeout scales with level count.
- `raw_length_unit` support (default `mm`); atomic strict JSON; strict defaults loader; report rendering rewritten; `pipeline.py` run-id regex anchored (`\A...\Z`) so trailing newlines are rejected; `SolverBusyError` handled by mesh CLI (exit 2 JSON).

### Known limitations

- No fluid/Fluent mesh branch (out of current scope).
- Mesh-only: no solver launch, no automatic numerical convergence study; meshes are not auto-fed back into `run-case`; host templates fixed to Static Structural / Steady-State Thermal (mesh rules apply to other structural/thermal analyses, not auto-generated inside those systems).
- **Deferred**: `MeshOptimization=True + TargetQuality` (improved DZ097 prototype quality but user asked to defer it) is not enabled in the default backend; DZ097 delivered screenshot/project remains a reference and may differ from the default backend output.
- No automatic heat-source/interface/contact detection; no shells/beams; no explicit Meshing method control (Sweep/MultiZone/etc.); quality gates use min/max/average/std of native volume metrics (v252 has no volume OrthogonalQuality); thresholds are engineering starting points, not product acceptance standards.
- Single-level runs still pay one Workbench+Mechanical cold start (~45–65 s here); no persistent service/session reuse across CLI calls. `--all-levels` avoids the extra cold starts. Single-session studies fail fast on a fatal script error in a later level (earlier completed levels are preserved in the outcome).
- This machine's ANSYS is a third-party integrated install whose licensing remains run-by-run evidence.

## [0.4.1] - 2026-12-17

### Fixed

- Documentation follow-up after embedding `subskills/sim-geom-opt`: root README/SKILL now state ANSYS-SKILL is the single source-maintenance repository and MAVIS only holds a release-reference submodule pointer; added clean-clone root `.venv` creation/install steps.
- Subskill README/SKILL/USER_GUIDE now use repo-relative paths, correct bridge invocation (ANSYS-SKILL root `PYTHONPATH` + root `.venv`), and correct example count (5 STEP fixtures).
- CLI help and bridge docstring no longer call SIM-GEOM-OPT a sibling repository; docs/USER_INPUT_GUIDE commands now use current repo root instead of legacy `G:\杂活儿\CAE-AUTO`.
- Tests unchanged at 719 passed (root) / 61 passed (subskill).

## [0.4.0] - 2026-12-17

### Changed

- Moved `SIM-GEOM-OPT` from an independent `MAVIS` submodule into `ANSYS-SKILL` as an ordinary subskill at `subskills/sim-geom-opt/` (history preserved via git subtree).  `MAVIS/SIM-GEOM-OPT` submodule is retired/archived; ANSYS-SKILL is the single maintenance repository.
- `cae_auto.geometry_optimization` now resolves `subskills/sim-geom-opt` relative to the ANSYS-SKILL repository; env overrides `SIM_GEOM_OPT_HOME`/`SIM_GEOM_OPT_PYTHON` remain.  CLI `optimize-geometry` unchanged.
- Isolated subskill `.venv` lives at `subskills/sim-geom-opt/.venv` and is not committed; root ANSYS-SKILL environment remains untouched.
- Docs updated for subskill layout; default resolver regression test added.  Unit tests: 719 passed (2 existing PyVista warnings).

## [0.3.0] - 2026-12-17

### Added

- Optional `cae-auto optimize-geometry` command and
  `cae_auto.geometry_optimization.optimize_geometry_file` bridge for the
  sibling `SIM-GEOM-OPT` submodule: load-aware CAD cleanup for `structural`,
  `thermal-steady`, `thermal-transient` and `icepak` pre-processing.
- Geometry optimization runs in an isolated subprocess with its own sibling
  `.venv`; the existing ANSYS `.venv`, imports, solver routes and RunManifest
  flow receive no new hard dependency.
- `docs/GEOMETRY_OPTIMIZATION.md` and unit tests for command building, lazy CLI
  dispatch, failure surfacing and help/backward compatibility.

### Unchanged

- `plan`, `inventory` and `run-case` keep their existing behavior and arguments.
- The optimizer is intentionally a separate pre-processing command, because
  removing faces changes body/face IDs used by existing selection rules; after
  optimizing a model, refresh `inventory` and re-bind selectors before `run-case`.

## [0.2.0] - 2026-12-17

### Added

- Unified `python -m cae_auto.cli` with `plan`, `inventory` and `run-case`.
- Strict Pydantic input contract with unit/range checks and deterministic selector resolution from real Workbench geometry inventory.
- Six directly runnable ANSYS Workbench/Mechanical routes validated against real solver results:
  - `static_loads`: gravity, multiple forces, pressure;
  - `static_multimaterial`: MatML material import and independent per-body assignment;
  - `steady_thermal`: body heat generation or face heat flow, model-default or explicit `k/cp` override;
  - `random_vibration`: base PSD, 6-mode modal basis, default 1% damping, linearity scaling check;
  - `response_spectrum_srs`: SRS input, CQC/SRSS, default 2% damping;
  - `thermal_structural_one_way`: face heat flow -> imported temperature -> static thermal expansion.
- `RunManifest` JSON with environment metadata, input/evidence SHA-256, stage transitions and tamper/missing-file detection.
- Input template and guide: `templates/user_case_full_template.yaml`, `docs/USER_INPUT_GUIDE.md`.
- Controlled benchmark fixtures, offline unit tests (711 passed; 2 PyVista deprecation warnings) and Markdown validation reports.

### Changed

- Updated `SKILL.md` and README to describe actual validated routes, default assumptions and explicit rejection boundaries.
- Updated dependencies with `pydantic`, `pytest`, `ansys-workbench-core`, and dev-only geometry fixture generator `gmsh`.

### Known limitations

- Full combined multi-physics DAG is not yet one-shot dispatchable (thermal+mechanical loads, prestressed modal, coupled PSD/SRS).
- Bolt position -> hole/contact-face mapping is still manual/face-ID prototype only.
- Thermal-property override is integrated only in steady thermal route; coupled route currently model-default material only.
- Time-history/PSD shock, fatigue/plasticity, and final acceptance on the user's real CAD are not implemented.

## [0.1.0] - 2026-12-17

- Initial imported Stage B environment baseline: AWP_ROOT252/license probing, hardened Mechanical/MAPDL smoke tests, geometry check, units self-test, solver lock, and Fluent visualization subskill.
