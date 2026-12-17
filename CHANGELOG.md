# Changelog

All notable versions of `ANSYS-SKILL` / `cae_auto`.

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
