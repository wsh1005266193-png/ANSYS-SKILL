# v252 真机待确认探针清单（M-10 / M-16 / PSD Direction）

- 创建日期：2026-12-26（架构治理阶段 3 前置）
- 状态（2026-12-27 更新）：**M-10 已完成**（离线探针 → 修复 → v252 真机复测通过，见 §1 与 §4）；**M-16、PSD Direction 待 v252 真机窗口执行**（需要 ANSYS v252 许可与时间）。
- 约束：本轮只记录现状与探针步骤，**不改物理求解语义/API 调用顺序**；必须先在真实模型上记录当前行为与回读证据，再决定是否改代码。任何改动需保留原回归测试，并在 `docs/VERIFIED_MATRIX.md` 登记真机证据。

## 0. 公共前提与证据规范

- 环境：`AWP_ROOT252='G:\Program Files\ANSYS Inc\v252'`；使用仓库 `ANSYS_cae_wish\Scripts\python.exe`；真实求解必须经 `run_workbench_mechanical_batch` / 既有 `SolverLease`，不得绕过许可或并发占锁。
- 每次探针使用全新 ASCII `run_id` 与独立临时 `run_root`（建议 `G:/AI/01_git/MAVIS/ANSYS-SKILL/evidence/probes/...`），不写入正式 study/runs 目录；不要修改原始 STEP/RST。
- 证据落 `G:/AI/01_git/MAVIS/ANSYS-SKILL/evidence/<probe批次目录>\`：探针脚本、`results.json`、`results_after_update.json`、`pipeline_result.json`、`run_manifest.json`、回读日志摘要；全流程 run 的整体输出留在工作区外 `G:/AI/01_git/MAVIS/ANSYS-SKILL/evidence/...`，04_tests 只留轻量证据。
- 每项记录：日期、git commit / 工作树状态、模型与 case、执行命令、退出码、原始回读字段（字符串/单位原样）、结论（确认/否定/仍不确定）与后续动作。

## 1. M-10：`workbench_batch.py` 目录创建与 `SolverLease` 顺序

**现状（已核实）**

- `src/cae_auto/ansys/workbench_batch.py` 的 `run_workbench_mechanical_batch`：
  - `input_prepared=False`（standalone 路径）：`run_dir.mkdir(parents=True)` 与 `input_dir.mkdir()` 位于 `SolverLease(...)`（约 line 386）之前（约 line 348-350）；随后复制几何、写脚本、再获取租约。
  - `input_prepared=True`（`pipeline` 主路径）：要求 `run_dir/input` 已存在，不进入该 mkdir 分支（`pipeline` staging 负责目录与清理）。
- 已知风险：standalone 调用在等待/获取租约失败或期间被取消时，可能遗留空 `run_dir/input` 脚手架，并占用该 `run_id`（再次同 `run_dir` 会 `FileExistsError`）。runner 侧已有 `discard_partial_run_dir` 删除无证据临时目录的兜底（仅覆盖 runner 捕获到的失败路径）。

**待确认问题**

1. 在真实调用中，`input_prepared=False` 路径等待租约超时/取消/忙时，`run_dir` 是否确实已创建并残留？残留内容是什么？
2. 该残留是否会被 runner 的清理逻辑回收；重新以相同 `run_id` 重试是否失败？
3. 将 mkdir/copy 移到 `SolverLease` 成功之后是否影响 `input_prepared=True` 路径、错误文案、证据布局或既有测试？

**探针步骤（离线可先模拟，真机窗口复核）**

1. 离线：用 `SolverLease` 占据锁（另一进程/线程持锁），调用 `run_workbench_mechanical_batch(..., input_prepared=False, round_dir=<新目录>)`，令 `timeout_s` 短于持锁时间；记录抛出的异常类型/文案与 `round_dir` 残留目录树。
2. 释放锁后以同一 `round_dir` 重试，记录是否 `FileExistsError`；再以 `input_prepared=True` 走 `pipeline` staging 路径确认不触发该分支。
3. 真机窗口：选一个现有 flow（如 `static_cantilever`）验证正常路径 `run_dir`/`input` 布局、manifest 证据与 `release_check` 结果未改变；执行相同租约冲突场景并记录。

**判定与处置**

- 若确认残留占用 `run_id` 且无自动清理：单独提交将 mkdir/copy 移入 `SolverLease` 之后的改动（同步调整失败清理/测试/错误信息），不得与模板抽离或路由迁移同批；若 `input_prepared=True` 共享逻辑受影响，先补特征化测试再动。
- 若 runner 清理兜底已覆盖且无实际影响：保持现状并在此文件记录证据与理由。

**2026-12-26 离线探针结果（已确认并修复）**

- 修复前：持锁（独立临时 `CAE_AUTO_LOCK_FILE`）→ standalone 调用 `SolverBusyError` 后 `round_dir` 仍残留 `input/`、`journal.wbjn`、`mech_setup.py`、`unit_sync.py`；同 `round_dir` 重试 `FileExistsError`；`input_prepared=True` 缺目录 `FileNotFoundError` 且不创建目录。
- 修复：`workbench_batch.py` 记录 `run_dir_created` / `workbench_started`，显式 `lease.acquire()` + `try/except/finally (lease.release())`，未启动 Workbench 前失败且为本次新建时调用 `discard_partial_run_dir(run_dir)` 清理 scaffold；不改 `input_prepared=True` 与正常顺序。
- 修复后：同一探针 `round_dir_exists_after_failure=false`、`input_prepared_dir_created=false`；新增 `tests/unit/test_workbench_batch_lease_cleanup.py`（5 条）；修复后 v252 真机 harmonic 复测（`hr_wp9_02` 与最终 with 结构代码 `hr_wp9_03`）`succeeded` 且指标与修复前一致。证据：`G:/AI/01_git/MAVIS/ANSYS-SKILL/evidence/v252_wp10_probes_20261226/m10_probe.json` 与 `SUMMARY.md`、`G:/AI/01_git/MAVIS/ANSYS-SKILL/evidence/v252_wp9_harmonic_20261226/run_result_final.json`。
- 剩余：真实求解任务占用租约时的端到端行为可在 v252 窗口复核；不影响本次已落地的清理语义。

## 2. M-16：`body.Volume` 回读 / EDA 材料变量单位语义

**现状（已核实）**

- `src/cae_auto/ansys/inventory.py:156` 读取 `geo.Volume` 写入 `observed_inventory.json` 的 `volume_raw`（`as_float(...)`，未做单位换算，不保留原始单位字符串）。
- `planning/thermal_resolver.py` 使用 `inventory.volume_raw` 与 `model.units` 换算 `body_volume_m3`（体热源功率密度说明）；对显式 `body_volume_m3` 未与真机 `body.Volume` 回读做比对。
- 材料 EDA 变量 `Unit` 的实际字符串/单位制换算未做语义校验（`AUDIT_REMEDIATION_2026-12-19.md` M-16 记录为待真机）。

**待确认问题**

1. v252 真机 `Body.Volume` 的真实返回类型与量纲：是 `Quantity`（带单位字符串）还是数值？`model.units` 为 `mm`/`m` 时 `geo.Volume` 分别是 `mm^3` 还是 `m^3`？`as_float` 是否丢弃了单位？
2. Engineering Data 变量 `Unit` 的真实字符串（如 `m^3`、`mm^3`、`unitless`）以及 Quantity 换算方式。
3. 现有 `volume_raw` → `body_volume_m3` 换算在真机上是否与 `body.Volume` 回读一致；是否可安全加入 fail-closed 比对而不误伤合法输入（例如不同单位制）。

**探针步骤**

1. 选已知尺寸的简单块体/基准模型（如 `cases/_benchmarks/cantilever_static` 或新建已知 L×W×H 块体），在 `model.units=mm` 与 `model.units=m` 下分别执行 `inventory`，记录 `observed_inventory.json` 的 `volume_raw`、`active_units` 与原始 `Body.Volume` 字符串（可临时在探针脚本里打印 `clean(body.Volume)` 与 `type(body.Volume)`，不改仓库模板）。
2. 用几何理论体积（按模型单位换算）对比 `volume_raw`，确认 `volume_raw` 的量纲；检查 `thermal_resolver` 换算得到的 `body_volume_m3` 是否与之一致。
3. 在 Mechanical 探针中打印 Engineering Data `Isotropic Elasticity` 等变量的 `Unit` 基础字段与 `Quantity` 回读文本，记录单位字符串；对照候选库 `config/material_library.yaml` 与 MatML 导入输出。

**判定与处置**

- 单位语义确认后，再决定是否在 `inventory`/`thermal_resolver` 增加 `body.Volume` 与 `body_volume_m3` 的 fail-closed 比对及 EDA 变量单位校验；在此之前不猜 API、不修改现有换算。
- 相关证据与结论追加到本文件与 `docs/VERIFIED_MATRIX.md`（仅当真机通过）。

## 3. PSD Direction 写入顺序（`modal_random.py` / `prestressed_modal_random.py`）

**现状（已核实）**

- `src/cae_auto/ansys/modal_random.py::configure_psd` 顺序：
  1. `set_psd_direction(psd)`（设置 `psd.Direction = NormalOrientationType.<AXIS>Axis` 并立即回读校验）；
  2. `set_psd_table(1.0)`（写入 `DATA["psd"].LoadData` 的 DiscreteValues）；
  3. `psd.BoundaryCondition = DATA["fixed"]`；
  4. 校验 `state_of(psd) == "FullyDefined"`。
- `src/cae_auto/ansys/prestressed_modal_random.py::configure_psd` 为相同顺序（Direction → PSD 表 → BoundaryCondition）。
- 待确认：v252 在写入 `LoadData`/`BoundaryCondition` 后是否会清除或重置 `psd.Direction`（静态审查无法证明）。

**探针步骤**

1. 离线：查看既有 RV / 预应力 RV 真机 run 的 `results.json`（若存在）中 `psd_direction`、`psd_load_data` 与 readback 的 `*_psd_direction`、`*_psd_load_data` 字段是否一致且非空。
2. 真机探针（不修改仓库模板，独立 probe 脚本经 `run_workbench_mechanical_batch` 或等价 Mechanical 会话执行）：
   - 新建 `PSDGAcceleration`，按当前顺序执行：设置 `Direction` → 写入 `LoadData` 离散值 → 设置 `BoundaryCondition`；
   - 每一步后读取并记录 `clean(psd.Direction)`、`clean(psd.LoadData)` 与 `state_of(psd)`（以及设置 `BoundaryCondition` 前后的 Direction 对比）；
   - 随后跑一个现有 `modal_random` 或预应力 RV 链 flow（如 `release_check` 对应 flow），核对 setup 阶段 `psd_direction` 校验未失败且最终 `results.json`/`results_after_update.json` 中方向字段一致。
3. 可选对照：在探针中把 `Direction` 改为最后写入，比较最终状态是否与当前顺序一致（仅记录，不据此直接改仓库）。

**判定与处置**

- 若确认后续写入清除了 `Direction`：单独提交将 `set_psd_direction(psd)` 移到 `BoundaryCondition` 之后并保留/增加回读校验（fail-closed），同时在 v252 真机复跑 RV 链与 `release_check` 并登记证据；不得与模板抽离/路由迁移同批。
- 若当前顺序在 v252 下保持有效（回读一致）：不改代码，在本文件记录证据与结论。

## 4. 执行记录模板（每次探针追加）

| 日期 | 项 | git 状态 | 模型/case | 命令 | 退出码 | 关键回读证据 | 结论 |
|---|---|---|---|---|---|---|---|
| 2026-12-26 | M-10 | v1.3.8 工作树（基于 `eb4d9fb` + 阶段 1/2/3 本地改动；后以 `fddaf61` 发布） | 离线：standalone `input_prepared=False` + 独立临时 `CAE_AUTO_LOCK_FILE` 持锁探针；真机复测：`harmonic_probe_20261226` 的 `hr_wp9_02`（修复后）与 `hr_wp9_03`（最终代码） | 离线：`run_workbench_mechanical_batch(..., input_prepared=False, round_dir=<新目录>)` 且 `timeout_s` 短于持锁时间；真机：`run-case --run-id hr_wp9_02` / `hr_wp9_03` | 离线：修复前抛 `SolverBusyError`；真机：两次均 `succeeded` | 修复前 `round_dir` 残留 `input/`、`journal.wbjn`、`mech_setup.py`、`unit_sync.py`，同目录重试 `FileExistsError`；修复后 `round_dir_exists_after_failure=false`、`input_prepared_dir_created=false`；真机指标与修复前 `hr_wp9_01` 一致 | 确认残留问题并已修复（`workbench_batch.py` 清理无证据 scaffold，新增 `tests/unit/test_workbench_batch_lease_cleanup.py` 5 条）；证据 `G:/AI/01_git/MAVIS/ANSYS-SKILL/evidence/v252_wp10_probes_20261226/m10_probe.json`、`SUMMARY.md`、`G:/AI/01_git/MAVIS/ANSYS-SKILL/evidence/v252_wp9_harmonic_20261226/run_result_after_m10_fix.json`、`run_result_final.json` |
| 待填 | M-16 |  |  |  |  |  |  |
| 待填 | PSD Direction |  |  |  |  |  |  |
