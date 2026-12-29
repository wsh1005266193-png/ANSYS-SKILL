# Fluent Meshing（热模块-流体分支）探测记录与范围结论

> 结论先行：**Fluent 流体/共轭传热网格分支预留、未纳入 v1、不属于当前范围。**
> v1 散热只走 ANSYS Mechanical：稳态/瞬态热 + 结构网格；空气对流以对流系数（膜系数）边界建模，导热硅脂/导热垫/灌封胶以材料层建模，**不做 CFD 流场**。
> 本文件仅记录真实做过的探测；未执行过的步骤明确标为“未实测”。

## 1. 已实测事实（来自前置探测脚本的运行记录，已核对结果文件）

| 项 | 实测结果 | 证据路径 |
|---|---|---|
| 启动方式 | PyFluent 0.45.0：`launch_fluent(product_version="252", mode="meshing", ui_mode="no_gui_or_graphics", processor_count=2, start_timeout=300, cleanup_on_exit=True, cwd=..., start_transcript=True)` | `G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/meshing_probe/fluent_probe01.py` |
| 许可/会话 | 该调用在约 30 s 内真实返回 `ansys.fluent.core.meshing.session.meshing.Meshing` 会话对象，说明本机 v252 Fluent Meshing 许可至少能起会话（启动转录 1705 字节） | `G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/meshing_probe/fluent01/fluent_probe.json`、`fluent-*.trn` |
| 工作流入口 | `session.meshing_workflow` 属性报 `RuntimeError`：缺少 PyFluent 包内 v252 生成的 `generated/v252/meshing/meshing_workflow.py`（`fluent02` 探测因此 `stage: "failed"`）；`session.watertight()` 可返回 legacy 水密工作流对象（`ansys.fluent.core.meshing.meshing_workflow_old.WatertightMeshingWorkflow`）。`fluent03` 尝试 `wf.task("<python名>")` 全部 `LookupError`（`wf.task()` 需传显示名，如 `Import Geometry`） | `fluent02\workflow_probe.json`、`fluent03\wf_tasks_probe.json` |
| 水密任务清单 | `fluent03`/`fluent04` 用属性访问 `getattr(wf, name)` 取到 11 个任务：`update_regions, enclose_fluid_regions, update_boundaries, create_surface_mesh, add_boundary_layer, import_geometry, create_volume_mesh, apply_share_topology, create_regions, describe_geometry, add_local_sizing`；各任务默认 `arguments.get_state()` 已抓取（如 `describe_geometry` 默认 `setup_type='The geometry consists of only solid regions'`、`capping_required='Yes'`；`create_surface_mesh.cfd_surface_mesh_controls` 含 `max_size/min_size/growth_rate/curvature_normal_angle`；`create_volume_mesh` 含 `prism_layers/first_height`；`add_boundary_layer` 为 `CompoundTask`，含 `number_of_layers/first_height/rate`）。`session.meshing_workflow` 和 `wf.task(python_name)` 两条路均不可直接用 | `fluent03\wf_tasks_probe.json`、`fluent04\wf_tasks_attrs.json` |

说明：以上探测只验证到“能起会话 + 能读到 legacy 工作流任务与默认参数”，未执行任何任务。

## 2. 未实测 / 明确边界

- **未实测**水密工作流完整链路：导入 STEP → describe geometry → 尺寸控制 → 表面网格 → 边界层 → 体积网格 → 写出 `.msh.h5` → 质量回读；因此**没有任何 Fluent 网格规模或质量指标数据**。
- **未验证**“纯固体 STEP 当作流体域”在 `describe_geometry` 下的可行组合（如 `setup_type`/`capping_required`），也未验证 `CompoundTask`（`add_boundary_layer`）的实际执行签名。
- **未验证** Fluent 许可的长期稳定性与并发占用表现；会话可启动不等于完整网格生成可用。
- 本轮范围调整后未再启动 Fluent、未创建 `src/cae_auto/meshing/thermal/fluid/**`、`tests/unit/mesh/test_thermal_fluid*.py`、`cases/mesh/thermal_fluid*/**`、`reports/mesh_thermal_fluid*.md`，也无持有中的 `G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/.cae_auto_solver.lock`。

## 3. 后续若重启流体分支的最小路径（未经实测，仅依据上述任务清单）

1. 用 `with SolverLease("fluid-mesher:<run_id>", timeout_s=...):` 包裹整个 Fluent 会话生命周期。
2. `wf = session.watertight()`；经属性访问或显示名调用任务，按 `import_geometry → describe_geometry → update_boundaries → update_regions/create_regions → add_local_sizing → create_surface_mesh → add_boundary_layer → create_volume_mesh` 顺序推进（参数通过 `.arguments.get_state()/set_state()/update_dict()`）。
3. 写 `.msh.h5` 与转录，从 TUI/转录解析 `check-mesh` / 质量指标；解析前先实测命令与输出格式，不编造指标。
4. 若水密流程对给定几何走不通，返回 `status: "blocked"` 并附真实转录证据。

当前 v1 交付不包含以上内容。
