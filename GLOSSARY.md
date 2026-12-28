# ANSYS-SKILL 术语表

本技能用于描述 ANSYS Mechanical 分析链、结果衔接与共享模型多分析执行；以下为链选择门相关术语。

## 链与门控

**分析链（analysis chain）**：
用户在链选择门中选定的一组分析步骤，可以是单分析、结果传递链或**共享模型组**。
_Avoid_: 流程模板、任务链、workflow（仅指旧字段）

**链选择门（chain gate）**：
在 `plan`/`run-case` 前要求显式 `analysis_chain`，并报告链状态、链接类型与可行性检查结果的门控。
_Avoid_: 路由选择、自动选链

**链接类型（link type）**：
分析链相邻步骤之间的关系类型，取值 `result_coupled`、`shared_model` 或 `single`。
_Avoid_: 连接方式、耦合模式

**结果传递（result_coupled）**：
上游分析的结果作为下游分析的输入（如预应力、模态基、温度场），在 Workbench 中对应专属数据传递链接。
_Avoid_: 耦合链、数据共享

**共享模型组（shared_model）**：
多个彼此**无法传递结果**的分析在同一 Mechanical Model 内共享几何、材料、网格/模型的组合；各分析独立求解。
_Avoid_: 共享结果、并行链、仅共享（缺少模型语义）

**共享资源（shared resources）**：
共享模型组中由全部分析共用的 Geometry、Engineering Data/材料与 Model（含 Mesh）。

**可成链未实现（feasible_not_implemented）**：
ANSYS/Workbench 语义上可以形成结果传递链，但本技能当前尚未实现或未通过真机验证的链。
_Avoid_: 不支持链

**非法链（infeasible）**：
物理上或 ANSYS/Workbench 语义上不能成立的链，链门拒绝并回到选择入口。

**链审计（chain audit）**：
`plan` 输出中的结构化检查结果，列出所选链的步骤、每条边的链接类型、传递内容、实现/验证状态与共享资源。

**单分析链（single-step chain）**：
只包含一个分析步骤的链（如 `steady_thermal`、`transient_thermal`），链目录中同样需要显式选择。

## 独立仿真 UI

**独立仿真 UI（standalone simulation UI）**：
用户不经 Agent 对话、直接在本机桌面窗口完成模型输入到结果复核的界面；内核仍调用 ANSYS-SKILL（`cae_auto` CLI 与证据链）。
_Avoid_: 聊天界面、ZCode 插件

**执行器（executor）**：
独立仿真 UI 执行仿真任务的执行后端，分为**直连执行器**与**Agent 执行器**，可切换，默认直连执行器。
_Avoid_: 引擎、内核（内核专指 ANSYS-SKILL）

**直连执行器（direct CLI executor）**：
UI 以子进程直接调用 `cae_auto.cli` 并解析其 JSON 输出的执行器。
_Avoid_: 本地服务、HTTP 后端

**Agent 执行器（agent executor）**：
把 UI 收集的结构化任务按通用命令模板交给外部 Agent CLI（如 `zcode.cmd -p`）执行的执行器；UI 只展示日志并轮询产物。
_Avoid_: 对话模式、聊天执行

**任务级交接（task-level handoff）**：
UI 把 study 路径、case 路径与链 id 拼成任务提示交给 Agent，而结构化表单与校验仍由 UI 完成的交互方式。
_Avoid_: 全权托管、自动代理

**4 步闭环（four-step loop）**：
独立仿真 UI 工作区的固定流程：模型与分析链 → 前处理工作台 → 预检与求解 → 结果与复核。
_Avoid_: 6 步流程、向导、边界条件页

**前处理工作台（prep workbench）**：
4 步闭环的第 2 步；按所选**分析链**动态展开**模块**，只做编辑、不执行求解。
_Avoid_: 边界条件页、大表单

**模块（module）**：
前处理工作台左侧**模块树**里对应 `case.yaml` 顶层块的一项：材料、网格是任何链都有的公共底座，其余每个分析步骤一个模块，出现与否与顺序由**分析链**决定。模态是只读模块，契约里没有对应的顶层块。模块树另有「链外配置」「选面规则」「原始 YAML」三个入口，它们不是模块。
_Avoid_: 区块、section、页签

**硬参数体检单（case summary card）**：
4 步闭环第 3 步顶部的一屏只读清单，用人话列出：分析链与各步骤、每条材料及其绑定的实体、网格方案、各步绑定的面组与面数、载荷类型与数值、PSD / 响应谱的频率点数、热源与环境温度，以及链外配置；缺的标红、需要留意的标黄，点条目可跳去修改。
_Avoid_: 摘要卡、检查清单、dashboard

**作用对象（target）**：
材料、约束、载荷或激励所施加到的几何对象；在 `case.yaml` 里以一个**选择器**表达。界面上按对象类型细分为「作用实体」（材料）与「作用面组」（约束、载荷、激励）。
_Avoid_: 目标、target 字符串、`body:` / `face:` 字符串

**选择器（selector）**：
`case.yaml` 中 `selection_rules` 的字符串 key，形如 `face:F_fixed`、`body:bar_al`。界面主行显示人话（见**面组**），选择器只以小字附带显示，便于对照工况文件与报错原文；只有在「手动输入」兜底与「原始 YAML」里直接编辑它。
_Avoid_: 规则名、target、面名

**选面规则（selection rule）**：
`selection_rules` 下由一个**选择器**与其规则体（面编号 / 实体编号 / 质心极值 / 实体名）组成的一条规则；SKILL.md 与对话 Agent 使用该词。
_Avoid_: 面集、选面条件、selection

**面组（face group）**：
界面上对「作用于面的**选面规则**」的叫法，下拉里显示为「固定面（2 个面）」，与一个**选择器**一一对应；用户只填名字，`face:` 前缀由界面自动加。
_Avoid_: 命名面组、命名选择、Named Selection

**定温面（fixed-temperature face）**：
纯热链里对固定约束（`supports`）所绑定的**面组**的叫法——此时它的含义是温度保持不变的面，不是力学固定；含静力结构的链里仍叫「固定约束」，热模块只附带展示。
_Avoid_: 固定温度面、恒温面、温度约束面

**链外配置（out-of-chain sections）**：
`case.yaml` 里已填写、但当前**分析链**没有任何**模块**承载的顶层块（含未选链时的固定约束、与 `analysis_chain` 互斥的旧式 `coupling`）；在**前处理工作台**中与链内模块分开呈现。切链时界面不删这些块，由用户决定是否清除。
_Avoid_: 残留配置、多余配置、无效配置、孤儿配置

**基础激励（base excitation）**：
随机振动分析中施加在**固定约束**所绑定**面组**上的激励；`case.yaml` 以 `random_vibration.reference: base` 表达，不单独指定**作用对象**。
_Avoid_: 激励面、激励目标、基础面

**网格方案（mesh decision）**：
门 2 的决策，`case.mesh.decision` 取 `ask` / `default` / `explicit` / `convergence`，决定**预检**给出的下一步是待确认、直接求解还是收敛研究。
_Avoid_: 网格策略、网格模式、网格类型

**面功能分组（feature groups）**：
`face_grouper` 纯离线读盘点，按几何特征把面归成的组：外表面（外底面 / 顶面 / 侧壁）、连接孔（同轴圆柱面合并为一处孔）、搭接面（多零件间的贴合平面）、细碎面（倒角 / 小特征）；旧盘点 `surface_type` 缺失时降级（按面积与质心方向分大外表面，其余归细碎）并标 `degraded`。
_Avoid_: 自动选面、智能选面、面分类

**预选建议（selection suggestion）**：
`cae-auto suggest-selections` 输出的一条候选**选面规则**，带建议用途、**置信度**与理由；只读、不写 `case.yaml`，用户确认后才创建为**面组**。
_Avoid_: 自动选面结果、AI 选面、预填规则

**置信度（confidence）**：
**预选建议**的把握程度，取 `high` / `medium` / `low`；界面上高置信度默认勾选，低置信度默认不勾。
_Avoid_: 概率、可信度分数

**3D 高亮预览（selection preview）**：
`cae-auto preview-selections` 用真实 Mechanical 模型给面着色导出的 PNG：已绑定用途（固定=蓝、载荷=红、激励=橙）与**预选建议**的候选面组（另一种颜色）同图展示；存 `<study>/04_preview/<preview_id>/selection_preview.png`，重型临时工程出图后清理。
_Avoid_: 3D 云图、截图、效果图

**选面复核（selection review）**：
在 Workbench 里人工核对 / 修改面组并读回工况的闭环：`open-selection-review` 生成**复核工程**并拉起 Workbench，用户改完保存关闭后 `sync-selections-from-project` 读回面编号、diff 后写回 `selection_rules`；临时工程在 `<run_root>/reviews/<study_id>/<review_id>/`，同步成功后清理。
_Avoid_: 交互选面、手动选面、复核流程

**复核工程（review project）**：
`open-selection-review` 生成的 Workbench 工程：每个被绑定的**选择器**对应一个 NamedSelection（`PV_<规则名>`），用户只改 NamedSelection 的几何选择；工程只用于选面核对，不用于求解。
_Avoid_: 工作副本、临时工程、review 项目

**读回同步（sync back）**：
`sync-selections-from-project` 只读重开**复核工程**，把 NamedSelection 的面编号与当前 `selection_rules` 做 diff，原子写回有变化的规则并留 `sync_result.json` 证据后清理复核工程。
_Avoid_: 同步工程、导出面、更新面
