# ANSYS-SKILL ROADMAP

> 长期任务与路线图；未完成项不得在 SKILL/VERIFIED_MATRIX 中宣称已通过。
> 从 v1.3.1 起，每个小版本推进一小块；全流程独立仿真 UI 在 v1.3.1 完成后开始细化并写入本文件。

## 1. v1.3.1 交付范围（链选择与共享模型）— 已实现并完成 v252 真机验证

- 链目录 `cae-auto chains`、`analysis_chain` 字段、`plan`/`run-case` 链选择门与 `chain_audit`。
- 链接类型判断：`result_coupled` / `shared_model` / `single`；状态区分 `supported` / `implemented_unverified` / `feasible_not_implemented(planned)` / `infeasible`。
- 新增分析类型 `transient_thermal` 及链：
  - `steady_thermal → transient_thermal`
  - `static_structural → transient_structural`
  - `static_structural → modal → response_spectrum_srs`
  - `static_structural → modal → harmonic_response`
  - `static_structural → modal → transient_structural`
- 热应力相关链保留目录结构与 `planned` 状态（后续版本实现）：
  - `transient_thermal → static_structural`
  - `transient_thermal → transient_structural`
  - `steady_thermal → static_structural → modal`
- `shared_model` 共享模型多分析组执行器（v1.3.1 支持基础独立分析类型任选 2 种及以上：`static_structural`、`steady_thermal`、`transient_thermal`、`modal`），共享 Geometry / Engineering Data / Model(Mesh)，无结果传递，独立求解与分块汇总。
- `docs/ADDING_CHAIN.md` 接链工作流、`GLOSSARY.md`、`docs/adr/`、`VERIFIED_MATRIX` 更新。
- 状态（2026-12-24）：上述链目录/链门、5 条新增结果传递链、单分析 `transient_thermal` 与 `shared_model` 已完成代码、离线测试与 v252 真机验证；证据见 `docs/VERIFIED_MATRIX.md`。热应力 3 条保留 `planned`，不执行。

## 2. 后续小任务（每个小版本推进）

### 2.1 共享模型组扩展（shared_model）

- 同类型多载荷工况/多边界条件共享模型（待设计 case 契约与分析块命名）。
- 复杂动态分析加入共享组：`random_vibration`、`response_spectrum_srs`、`harmonic_response`、`transient_structural`、`fatigue`、`topology_optimization`（各自模板/链接语义需 v252 探针确认）。
- 共享组结果汇总增强（每分析块独立 review/adoption、与 study 索引联动）。
- 共享模型组与结果耦合链混合的图编排（目前先保持线性结果链与并列共享组分离）。

### 2.2 新分析链扩展

- 热应力相关（当前 `planned`）：`transient_thermal → static_structural`、`transient_thermal → transient_structural`、`steady_thermal → static_structural → modal`。
- 其它可行性待核实链：动态结果上游（harmonic/transient/SRS/random vibration）→ `fatigue`（先核实 v252 疲劳工具支持范围）；温度预应力下游动力学链（需探针确认）。
- 任何新链按 `docs/ADDING_CHAIN.md` 接入；离线测试 + v252 真机证据齐全后才能从 `implemented_unverified`/`planned` 升为 `supported`。

### 2.3 全流程独立仿真 UI（长期目标）

目标：用户从独立界面完成**模型输入到仿真结果**全流程，不依赖 Agent 对话；内核仍调用 ANSYS-SKILL。

- 阶段 A（v1.3.1 打基础）：链目录/JSON契约、`plan` 输出结构化、manifest/证据接口稳定，供未来 UI 复用。
- 阶段 B（v1.3.1 完成后开始细化）：本地服务/API 与交互壳（链选择菜单、输入表单、校验报告）。
- 阶段 C：图形界面壳（几何/盘点 → 链选择 → 网格门 → 求解/监控 → 复核/采用）。
- 阶段 D：打包、安装、升级与恢复演练。
- 每个小版本至少推进一个可验证块，并在本文件登记状态。

## 3. 非目标（当前不做）

- 不在 v1.3.1 实现 GUI/TUI 界面（`cae-auto choose-chain` 交互程序等 UI 工作按上述阶段推进）。
- 不把 `static→modal→transient→topology` 作为合法链（用户举例，已从目录删除；拓扑优化不作为瞬态后续）。
