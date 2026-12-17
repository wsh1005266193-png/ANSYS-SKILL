# Changelog

All notable versions of `ANSYS-SKILL` / `cae_auto`.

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
