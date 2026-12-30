# B-00 实施基线（2026-12-30）

> 本方案实施前快照。后续批次以本清单为回归基准，不覆盖旧证据。

## 1. 代码基线

| 项 | 值 |
|---|---|
| Core HEAD | `22e06c7b69d9cae01d9f881fc5cec7da8ab8cf4c`（`refactor: consolidate shared helpers and fix study/selection/preflight bugs`） |
| Core 工作树 | 干净；仅 `docs/reviews/` 未跟踪（评审与方案文档） |
| Core 分支 | `main` |
| 前序基线 | `304001e`（v1.3.9）；工作树原有未提交改动已由用户提交为 `22e06c7`，本方案不覆盖该提交 |
| UI HEAD | `dd4139cabb97e4817b8bf2871f82584b9c240b2c`（`main`，干净） |
| 版本号 | `VERSION=1.3.9`，`pyproject.toml=1.3.9` |
| Python | `ANSYS_cae_wish/Scripts/python.exe` → Python 3.12.10 |
| pytest | 9.2.0 |
| AWP_ROOT252 | `G:\Program Files\ANSYS Inc\v252`（已设置） |

## 2. 既定回归命令

```bash
ANSYS_cae_wish/Scripts/python.exe -m pytest tests/unit -q
```

- 基线结果（`22e06c7`）：`4117 passed, 1 skipped`（symlink 权限跳过 `test_geometry_python_resolution`），耗时约 35s。
- UI 侧（B-06 涉及）：`npm test`（vitest，仅 `src/**/*.test.ts`）。

## 3. 本方案外部前置（保留）

- `22e06c7` 已包含此前工作树的全部未提交改动（`study.json` 两个写入口已切 `update_study()` 加锁；`selection_preview`/`selection_review` 共享 helper；路径迁移等）。
- 评审 B 文档 `docs/reviews/B_智能仿真助手方案评审.md`、`C_AI仿真工程师演进建议.md`、实施方案 `ANSYS-SKILL_改造实施方案.md` 保持只读。
- 第二份评审（微信文件 `ANSYS-SKILL_review_304001e(1).md`）已逐条落位，详见实施方案修订版；其 1.2 项已在 `22e06c7` 修复。

## 4. 离线最小回归集（每批必跑）

| 面 | 测试文件 |
|---|---|
| 静力 / 热链 / RV | `test_pipeline.py`, `test_thermal_static_chain.py`, `test_modal_random.py`, `test_study.py` |
| 网格 / 收敛 | `test_mesh_contract.py`, `test_convergence.py`, `test_convergence_study_reuse.py` |
| 复核 / 采用 | `test_review_summary.py`, `test_readback_consistency.py` |
| 选面同步 | `test_selection_preview.py`, `test_selection_review.py`, `test_selection_suggester.py` |
| 契约 / 计划 | `test_contract.py`, `test_chain_gate.py`, `test_preflight_consistency.py` |
| 轨迹 / 清单 | `test_run_manifest.py`, `test_route_registry.py`, `test_audit_pipeline_routing.py` |

## 5. 真机验证口径

- 现有真机矩阵见 `docs/VERIFIED_MATRIX.md`（最后一次全量 20-flow 真机记录早于当前代码）。
- 本环境 `AWP_ROOT252` 已设置，但完整 Workbench/Mechanical 求解耗时且需交互环境；B-05/B-08 P2 真机探针能跑则跑，不能跑必须在产物与报告中标 `implemented_unverified`，不得把离线测试或旧证据冒充当前 commit 的真机通过。
