# Changelog

## [0.1.0] - 2026-12-17

### Added

- Initial load-aware CAD geometry pre-processor for ANSYS structural and thermal pre-processing.
- Four independent modes: `structural`, `thermal-steady`, `thermal-transient`, `icepak`.
- OCP/OpenCascade STEP read/write, face measurement, feature classification, connected candidate grouping and `BRepAlgoAPI_Defeaturing` execution with validity / solid-count / volume / bbox guards.
- Protected regions by model-space box, sphere and original `inspect` face IDs; whole-solid protection via `protected_solids`.
- Conservative defaults for thermal modes (preserve planar slivers / small holes / small bosses) and structural fallback when no protected regions are supplied.
- CLI `inspect` / `optimize`, example configs, synthetic CAD fixture factory, 56 automated tests and documentation.
- Protected-face survival guard, target-group disappearance verification, skipped-feature reasons, and split-cylinder aggregation so incomplete/merged features are neither misclassified nor over-reported.
- Axial bounds of cylindrical fragments are computed from actual face vertices projected onto the canonical axis; only overlapping/adjacent axial intervals merge, so an axially segmented tall boss is not underestimated and deleted.
- Optional zero-dependency bridge in sibling `ANSYS-SKILL` v0.3.0 (`cae-auto optimize-geometry`).
