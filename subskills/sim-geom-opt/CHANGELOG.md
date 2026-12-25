# Changelog

## [0.1.5] - 2026-12-25

### Fixed（评审剩余 P2）

- 拒绝覆盖已存在的输出 STEP；`optimize` 导出回读逐 solid 体积/包围盒对账；`inspect --output` 仅允许 `.json`；CLI 顶层异常与 argparse 错误统一输出 rejected JSON（partial 仍 rc=3）；启动/写前清理合法命名的陈旧 `.simgeom_*` 临时文件。
- 全圈间隙阈值收紧为 0.06 rad；`_unify_same_domain` 使用 `ConcatBSplines=False` 并在合并后复核保护面/包围盒/体积；healing 辅助小平面遵守 `planar_slivers`/`sliver_faces` 且 `chamfers=false` 不删倒角类；被拒组几何变化后最多重试 1 次；摘要增加 `face_ids`。
- 显式设置/校验 STEP 单位 MM；统计并告警输入中非 solid 拓扑；清理配置死分支/未使用符号，拒绝空 YAML，校验 region name 与 `--part` 边界，热模式 `protected_solids` 全覆盖不再误报；文档与实现对齐（DESIGN/USER_GUIDE/SKILL/README 130 条测试）。
- Regression tests: `tests/test_p2_regressions.py` + updated audit/healing/p1 tests; dev suite now 130 passed.

## [0.1.4] - 2026-12-25

### Fixed

- P0 feature-retention hardening: convex-only torus/sphere/partial-cylinder fillet classification (concave O-ring grooves and spherical sockets retained; fixed torus centerline formula that mis-evaluated concave torus normal), and whole-circle small holes now require `axial_extent <= max(small_hole_depth, 8*radius)` with `small_hole_depth` auto `0.03*solid_diagonal`.
- P1-1: auto thresholds, center tolerance and bbox tolerance are derived per solid from that solid's bbox diagonal/surface area; explicit YAML tolerances stay absolute. Summary adds `solid_tolerances`.
- P1-2: hole/boss planar caps additionally require plane normal parallel to the cylinder axis (`|dot| >= 0.999`) and boundary radial envelope `<= 1.2*r`, preventing washer/pad top faces from being mislabeled `hole_cap`/`boss_cap`.
- P1-3: `status="partial"` semantics documented and exposed: `completed=false`, `partial_reasons`, `diagnostics` (per-solid iteration limit / analysis error / unprocessed count / solid tolerances); CLI returns exit code 3 for partial; analysis errors no longer misreported as iteration-cap exhaustion.
- P1-4: `rules.chamfers` is an independent gate for geometry-recognized chamfer strips/cones (and chamfer corner scraps); `chamfers=false` never falls back to tiny/sliver deletion; non-chamfer planar slivers remain gated by `planar_slivers` + `sliver_faces`; docs/rule matrix updated.
- P1-5: every defeaturing attempt snapshots all non-candidate, non-protected faces and requires one-to-one survival of their analytic surface/identity after OCC rebuild (only seam-split full cylinders may reconstitute); moves to `skipped_features` with reason when violated.
- Regression tests for P0/P1 items; test suite now 103 passed.

## [0.1.3] - 2026-12-22

### Added

- `assemble` 子命令 / `assemble_files`：按 `--part ID=PATH` 声明顺序把多个单实体 STEP 复合为一个多实体装配 STEP（`combine_solids`，不布尔融合、输入只读、输出拒绝覆盖），回读校验输出实体数 = 声明数、各实体体积与输入一致；JSON 摘要输出每件 `solid_index`、`volume_raw`、`bbox_raw`、`face_count`、`vertex_count` 供上层 body↔role 指纹映射。新增 `tests/test_assemble.py`（3 条）。

## [0.1.2] - 2026-12-17

### Fixed

- Broken-fillet-fragment healing: residual convex arc fragments are removed together with their matched tiny vertical side facets (same axial span, perpendicular to axis, unprotected), restoring the sharp corner. Real DZ097 cavity: all 16 residual r2.5 arcs removed (0 remaining), final faces structural 467→192 / thermal 467→197.
- Envelope guard now compares each attempt against the current solid bbox; only boss removals may shrink the envelope by up to small_boss_height. Prevents trim groups from lowering the DZ097 top rail from z=20 to z=18.5 while preserving valid small-boss cleanup.
- Added healing-plan regression tests; tests now 61 passed.

## [0.1.1] - 2026-12-17

### Fixed

- Candidate grouping now only unions adjacent candidate faces of the same feature kind.  On the real DZ097 cavity model, touching holes/fillets/chamfers/planar trims previously merged into giant mixed groups, causing premature volume-guard rejection and inconsistent structural vs. thermal cleanup.
- Planar `chamfer`/`sliver` classification now requires a strip-like aspect ratio (`area / perimeter² <= 0.035`).  Compact small pocket-bottom/pad faces (e.g. area 43.5 mm² near φ2.05 holes) are no longer misclassified as planar chamfers and removed with their adjacent holes.
- Regression tests added for kind-separated grouping and compact planar faces; real-model validation on DZ097 cavity (467 faces, 1 solid) now preserves all 33 small holes by default while removing small fillets and chamfer faces.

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
