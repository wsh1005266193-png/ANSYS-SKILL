# G5 运行清单与证据哈希骨架（Lane M，纯离线）

- 日期：2026-12-17（Asia/Shanghai）
- 范围：统一 `RunManifest` 数据模型、前向阶段状态机、SHA-256 证据核验、运行目录骨架与原子 JSON 写出。
- 状态：**离线基础设施完成；未启动 ANSYS / Workbench / Mechanical，未申请求解租约，未生成或声称任何求解结果。**
- 新增文件（未改动任何既有文件及共享导出）：
  - `src/cae_auto/run_manifest.py`
  - `tests/unit/test_run_manifest.py`
  - `reports/G5_run_manifest.md`
  - `reports/G5_run_manifest_unit_tests.txt`

## 1. 设计结论

模块 `cae_auto.run_manifest` 仅依赖 Python 标准库（另有包内 `__version__ = "0.1.0"` 作为默认工具版本），
无 CLI、无导入副作用；核心状态迁移是冻结 dataclass 上的纯函数，文件 I/O 集中在显式辅助函数中。
所有输出均为普通 JSON 可序列化类型，可被 lead 的编排器、报告层或只读审计工具直接复用。

### 1.1 版本与顶层字段

| 字段 | 说明 |
|---|---|
| `schema_version` | 当前 `SCHEMA_VERSION = 1`；`from_dict()` 严格拒绝其他版本及布尔/浮点伪整数。 |
| `case_id` / `run_id` | 匹配 `^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$` / 最长 127 后缀。 |
| `created_at` / `updated_at` | 规范 UTC：`YYYY-MM-DDTHH:MM:SS.ffffffZ`；带偏移输入转 UTC，naive 时间拒绝。 |
| `operator` | 操作者/驱动脚本标识，非空。 |
| `tool_name` / `tool_version` | 默认 `cae-auto` / 包版本 `0.1.0`，可显式覆盖。 |
| `inputs` | `InputRef[]`：`role`、`path`、`sha256`、`size_bytes`；按 `role` 排序且 role 不可重复。约定角色常量：`case_yaml`、`model`、`material_config`。 |
| `solver_environment` | `awp_root252`（绝对路径）+ `package_versions[]`（`name`、`version`，按名称排序）。 |
| `stages` | `StageRecord[]`：声明即执行顺序，非空且名称不可重复。 |
| `final_status` | `FinalStatus` 枚举：`pending` / `running` / `succeeded` / `failed` / `timed_out`，后三者为终态。 |

`inputs` 至少一条，角色名可扩展；不强制三条固定角色，是因为不同 case 可能把材料写在 `case.yaml` 内或采用模型默认材料。
调用方完整记录三类输入时，直接使用 `make_input_ref(run_dir, "case_yaml" | "model" | "material_config", path)`。

### 1.2 阶段与证据字段

每个 `StageRecord` 序列化为：

```json
{
  "name": "transport",
  "status": "succeeded",
  "command": ["RunWB2.exe", "-B", "-R", "journal.wbjn"],
  "returncode": 0,
  "evidence": [
    {"path": "DONE", "sha256": "<64 lowercase hex>", "size_bytes": 2},
    {"path": "results.json", "sha256": "<64 lowercase hex>", "size_bytes": 4583}
  ],
  "started_at": "2026-12-17T08:00:03.000000Z",
  "ended_at": "2026-12-17T08:00:04.000000Z"
}
```

`evidence` 按相对路径排序并拒绝重复路径；`command` 规范为字符串元组（JSON 数组），字符串入参会变成单元素数组，
无 shell 字符串解析，不执行命令。被哈希的输入/证据路径若位于 `run_dir` 内则存相对 POSIX 路径（清单可随目录迁移）；
位于 `run_dir` 外则存绝对 POSIX 路径（例如未复制的源 CAD/材料配置或工作区报告）。相对路径中的 `.`、`..` 被拒绝。

## 2. 状态机与不变量

阶段迁移表（`STAGE_TRANSITIONS`，冻结映射）：

| 当前 \ 目标 | `running` | `succeeded` | `failed` | `timed_out` |
|---|---|---|---|---|
| `pending` | 允许（仅下一个待执行阶段） | 拒绝 | 拒绝 | 拒绝 |
| `running` | 拒绝 | 允许（须有证据，rc 为 0 或 null） | 允许 | 允许 |
| 任意终态 | 拒绝 | 拒绝 | 拒绝 | 拒绝 |

整体规则（`RunManifest.__post_init__` 每次构造/反序列化时校验，`from_dict()` 也受约束）：

- 阶段严格按声明顺序推进：只能开始 `succeeded* -> pending*` 的第一个 `pending`；无并行阶段、无跳过状态。
- 运行整体序列只允许：`pending*`；`succeeded* -> running -> pending*`；`succeeded+ -> pending*`；
  全部 `succeeded`；或 `succeeded* -> failed|timed_out -> pending*`。
- 开始阶段：记录 `started_at` 与可选 `command`，整体变 `running`；此时不允许 `returncode` 或 `evidence`。
- 完成阶段：记录 `ended_at`、`returncode` 与证据；整体在 `failed` / `timed_out` 时立即锁定终态，
  仅在最后一个阶段也 `succeeded` 后变 `succeeded`。
- 失败/超时后其余阶段保持 `pending`，任何进一步迁移都抛 `InvalidTransitionError`；不提供同清单重跑/恢复。
- 非法输入、坏 schema、坏哈希格式、重复角色/阶段/证据、错误字段组合抛 `ManifestValidationError`
  （其子类 `InvalidTransitionError`、`UnknownStageError`）；均为 `ValueError` 子类。

## 3. 完整性、序列化与原子写

- **哈希**：`sha256_file` / `make_input_ref` / `evidence_ref` / `collect_evidence`
  以 1 MiB 分块读取，记录小写 SHA-256 与字节数；缺失文件抛 `FileNotFoundError`，目录抛 `IsADirectoryError`。
- **核验**：`verify_evidence_hashes(manifest, run_dir, include_inputs=True, include_stage_evidence=True)`
  返回 `EvidenceVerification`（`.ok`、`.failures`、`.to_dict()`），不因文件问题抛异常。
  检查项区分 `input` 与 `stage_evidence`，问题标记为 `missing`、`not_a_file`、`hash_mismatch`、
  `size_mismatch` 或 `unreadable:<ExcType>`。默认同时核验输入与全部阶段证据；可单独关闭输入核验（两者不能同时关闭）。
- **确定性 JSON**：`canonical_json` = UTF-8、`sort_keys=True`、`indent=2`、`ensure_ascii=False`、
  `allow_nan=False`，固定尾随 `\n`；`RunManifest.to_json()` 输出在输入/包/证据顺序打乱后仍字节一致。
- **原子 JSON**：`atomic_write_json` 在目标同目录创建唯一临时文件，写入并 `flush` + `fsync` 后 `os.replace`；
  任一步失败清理临时文件且保留旧目标。`write_manifest_atomic(run_dir, manifest)` 写 `run_manifest.json`，
  `load_manifest(run_dir)` 读取并重新做完整校验。目标父目录必须已存在。
- **目录骨架**：`create_run_scaffold(run_dir)` 仅接受全新 ASCII 路径，拒绝复用既有目录；
  创建 `input/`、`logs/`、`evidence/` 并返回 `RunScaffold`。`run_manifest.json` 由调用方在暂存输入并哈希后写入。

## 4. 给 lead 的 API 速查

| API | 用途 |
|---|---|
| `create_run_scaffold`, `RunScaffold` | 新建全新 ASCII 运行目录及 `input/logs/evidence` 子目录。 |
| `make_input_ref`, `evidence_ref`, `collect_evidence`, `sha256_file` | 计算文件 SHA-256 并生成 `InputRef` / `EvidenceRef`。 |
| `build_solver_environment`, `capture_solver_environment` | 构造/采集 `AWP_ROOT252` 与 Python 包版本（缺包记 `NOT_INSTALLED`，不触碰 ANSYS）。 |
| `create_manifest` | 创建 `pending` 清单，声明有序阶段名。 |
| `begin_stage`, `finish_stage`, `update_stage_status` | 前向阶段迁移；后两者是通用入口，非法迁移统一拒绝。 |
| `verify_evidence_hashes`, `EvidenceVerification` | 核验输入与阶段证据哈希/字节数，返回结构化问题列表。 |
| `atomic_write_json`, `write_manifest_atomic`, `load_manifest`, `RunManifest.from_json/from_dict` | 原子持久化与严格回读。 |
| `FinalStatus`, `StageStatus`, `STAGE_TRANSITIONS` | 状态枚举与只读迁移表。 |

### 4.1 使用片段（离线可运行骨架）

```python
from pathlib import Path
from cae_auto.run_manifest import (
    StageStatus,
    begin_stage,
    capture_solver_environment,
    collect_evidence,
    create_manifest,
    create_run_scaffold,
    finish_stage,
    make_input_ref,
    verify_evidence_hashes,
    write_manifest_atomic,
)

run_dir = Path(r"G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto/benchmarks/housing_001_lane_m") / "r01"
scaffold = create_run_scaffold(run_dir)  # 全新 ASCII 目录；拒绝复用旧证据

# 调用方先把输入副本暂存到 scaffold.input_dir（或使用外部源文件绝对路径）
inputs = (
    make_input_ref(run_dir, "case_yaml", "input/case.yaml"),
    make_input_ref(run_dir, "model", "input/model.step"),
    make_input_ref(run_dir, "material_config", "input/materials.yaml"),
)
manifest = create_manifest(
    case_id="housing_001_lane_m",
    run_id="r01",
    operator="lane-lead/driver.py",
    inputs=inputs,
    solver_environment=capture_solver_environment(),
    stage_names=("prepare", "solver", "verify"),
)
write_manifest_atomic(run_dir, manifest)

# 开始/完成单个阶段；at 省略时用当前 UTC，测试可注入固定时间保证确定性
manifest = begin_stage(
    manifest,
    "prepare",
    command=["python", "prepare.py"],
)
manifest = finish_stage(
    manifest,
    "prepare",
    status=StageStatus.SUCCEEDED,
    returncode=0,
    evidence=collect_evidence(run_dir, ["logs/prepare.log"]),
)
write_manifest_atomic(run_dir, manifest)

# 求解阶段只能在真实运行结束后凭结果与证据登记（示例占位，不是结果）：
# manifest = begin_stage(manifest, "solver", command=actual_argv)
# manifest = finish_stage(
#     manifest, "solver",
#     status=StageStatus.SUCCEEDED,          # 或 FAILED / TIMED_OUT
#     returncode=result.returncode,
#     evidence=collect_evidence(
#         run_dir,
#         ["DONE", "journal_log.txt", "results.json",
#          "results_after_update.json", "mech_status.txt"],
#     ),
# )
# write_manifest_atomic(run_dir, manifest)

verification = verify_evidence_hashes(manifest, run_dir)
assert verification.ok, verification.failures
```

## 5. 与现有 runner 的集成说明

1. **当前 `run_workbench_mechanical_batch` 自己创建并占用全新 `round_dir`，且拒绝既有目录**；
   本 lane 的 `create_run_scaffold` 也会拒绝既有目录。因此**不要**先对同一个路径调用 `create_run_scaffold`
   再调用现有 runner（会触发 `FileExistsError`）。在本 lane 不改共享文件的前提下，当前最稳妥的是**运行后登记**：
   正常调用共享 runner 得到 `WorkbenchBatchResult` 后，在既有 `round_dir` 上跳过 scaffold，直接
   `make_input_ref` / `create_manifest` / `begin_stage` / `finish_stage` / `collect_evidence` /
   `write_manifest_atomic`。`case.yaml` 与材料配置可用源文件绝对路径入清单，或复制到 `round_dir/input/` 后入清单。
2. **状态映射（仅记录进程事实，不判定工程正确性）**：
   - `result.timed_out == True` -> 阶段 `timed_out`；
   - 否则 `result.returncode != 0 or result.failed_marker or not result.done` -> 阶段 `failed`；
   - 否则 `succeeded`（物理正确性、有限值、解析基准、独立复核仍须由后续 `verify` 阶段与报告门禁判定）。
3. **证据文件建议**：`DONE` 或 `FAILED`、`journal_log.txt`、`workbench_stdout.log`、
   `workbench_stderr.log`、`mech_status.txt`（若存在）、`results.json`、`results_after_update.json`、
   `solve_out_*.txt`。`collect_evidence` 只接受实际存在的常规文件，调用方应先用 `Path.is_file()` 过滤可选文件，
   不要把缺失文件伪装成通过。
4. **实时逐阶段写入**需要后续由 lead 让 runner/wrapper 接受预备目录或在运行过程中回写清单；本 lane 按边界
   未修改 `workbench_batch.py`、`ansys/__init__.py` 或任何共享文件，也未改动现有 reports。
5. **导出**：本模块位于 `cae_auto.run_manifest`；未改包级 `__init__.py`，集成时直接 `from cae_auto.run_manifest import ...`
   或由 lead 自行决定是否导出。

## 6. 测试与实测证据

命令（离线，无 ANSYS 启动）：

```powershell
$env:PYTHONUTF8='1'
$env:PYTHONPATH='G:\杂活儿\CAE-AUTO\src'
& 'G:\GITHUB\MAVIS\ANSYS-SKILL\.venv\Scripts\python.exe' -m pytest tests/unit/test_run_manifest.py -q
```

结果：**32 passed**（新增单测；详见 `reports/G5_run_manifest_unit_tests.txt` 的最终原始输出）。

覆盖点：

- 成功全链路：3 个输入角色 + 3 个顺序阶段 -> `final_status=succeeded`，原子写/读回、JSON 往返、证据全量核验通过。
- 失败与超时：阶段 `failed` / `timed_out` 锁定整体终态，后续阶段保持 `pending` 且不可再迁移。
- 证据缺失与篡改：删除证据、同字节长度替换证据内容、篡改输入文件均被检出（`missing` / `hash_mismatch`）；
  输入核验可单独关闭，阶段证据核验保持严格。
- 非法迁移：`pending -> succeeded/failed`、终态再次迁移、同状态迁移、`running/pending` 传入 `finish_stage`、
  乱序开始阶段、未知阶段、开始/完成阶段错放 `returncode/evidence/command` 均拒绝。
- 成功约束：`succeeded` 无证据、`returncode` 非 0 或 bool 均拒绝。
- 序列化确定性：输入顺序、包顺序、阶段证据顺序打乱后 `to_json()` 字节一致；键排序、尾随换行、往返稳定。
- 校验与边界：schema 版本/未知字段/缺失字段/类型错误/生命周期不一致/路径穿越/坏 SHA/负 size/naive 时间拒绝；
  偏移时区归一化为 `Z`；外部绝对路径输入可核验；缺失/目录文件由哈希 helper 拒绝。
- 原子写：临时文件 + 替换；模拟 `os.replace` 失败时旧文件字节不变且无 `.tmp` 残留；父目录缺失拒绝。
- 环境采集：注入环境变量/版本查询，验证 `AWP_ROOT252` 与非空包排序、缺包 `NOT_INSTALLED`、相对 AWP 根拒绝。

### 6.1 额外离线 API 冒烟（临时目录，不启动 ANSYS）

用临时 `TemporaryDirectory` 走 `create_run_scaffold -> make_input_ref -> create_manifest -> begin/finish ->
write_manifest_atomic -> load_manifest -> verify_evidence_hashes`，并调用默认 `capture_solver_environment()`：

```text
final_status=succeeded
evidence_checks=4
verification_ok=true
manifest_bytes=1794
awp_root252=G:\Program Files\ANSYS Inc\v252
ansys-mechanical-core=0.13.5, ansys-workbench-core=0.15.0, ansys-tools-common=0.5.4, ansys-tools-path=NOT_INSTALLED
```

此冒烟仅证明离线清单/原子写/哈希设施可用，不涉及任何求解或数值结果。

### 6.2 当前全量单测回归状态

同环境运行 `pytest tests/unit -q` 的结果记录在 `reports/G5_run_manifest_unit_tests.txt`：
最终全量结果为 **692 passed, 2 warnings**（2.06s，warnings 来自既有 `test_rst_reader.py` 的
PyVista 弃用提示），本 lane 的 32 条全部通过。按边界未修改任何其他 lane 的文件。

## 7. 局限与边界

- **不执行求解、不判定物理正确性**：`final_status=succeeded` 只表示清单声明的阶段完成且证据哈希可核验；
  不证明网格/边界/材料合理、解析基准通过或结果未过期。清单不替代既有结果验证与独立复核门禁。
- **未接入现有 runner 的实时生命周期**：本 lane 仅新增离线模块；`begin_stage`/`finish_stage` 需由 lead 的 wrapper 调用。
- **顺序阶段模型**：不支持并行阶段、跳过/可选阶段、取消、同一清单重跑失败阶段；失败后需新 `run_id`/新目录。
- **未做签名/外部锚定**：SHA-256 清单可检测文件相对清单记录值的变化，但无法阻止能同时改写清单与证据的对手；
  不是不可抵赖账本或沙箱边界。哈希期间的文件 TOCTOU 属常规限制，调用方应在证据稳定后记录。
- **外部绝对路径**：离开 `run_dir` 的输入/证据不会随运行目录搬迁；如需可移植证据包，应先复制进 `run_dir` 再哈希。
- **包版本采集**：`capture_solver_environment` 记录当前 Python 环境的已安装分发版本，缺包写 `NOT_INSTALLED`；
  默认包含 `ansys-mechanical-core`、`ansys-workbench-core`、`ansys-tools-common`、`ansys-tools-path`，
  可由调用方传入 `package_names` / `version_lookup` 扩展。它不探测许可证，也不启动 ANSYS。
