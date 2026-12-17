# 可选几何前处理子技能：SIM-GEOM-OPT

`ANSYS-SKILL` 自 v0.4.0 起将几何前处理作为普通子技能内置于
`subskills/sim-geom-opt/`，并通过可选命令 `optimize-geometry` 调用。它只做 CAD 几何简化，不生成网格、不运行 ANSYS
求解、不生成验证报告，也不改变现有 `plan` / `inventory` / `run-case` 的行为。

## 为什么是独立命令

几何简化会删除圆角、碎面、小孔、小凸台等拓扑；删除后 body/face ID 会变化，现有
case 中的 `selection_rules` 面 ID 会失效。因此不能静默挂在 `run-case` 内部，必须
作为步骤 0 显式运行，然后在优化后的模型上重新 `inventory` 并绑定选择器。

## 调用方式

在本仓库根目录：

```powershell
$env:PYTHONUTF8 = '1'
$env:PYTHONPATH = "$PWD\src"
$py = "$PWD\.venv\Scripts\python.exe"

& $py -X utf8 -m cae_auto.cli optimize-geometry `
  <original.step> `
  --mode structural `
  --config <sim_geom_opt.yaml> `
  --output <optimized.step>
```

`--mode` 可选值：`structural`、`thermal-steady`、`thermal-transient`、`icepak`。
`--config` 可省略；省略时使用该模块的保守默认规则。

桥接层只使用标准库，优先读取：

- `SIM_GEOM_OPT_HOME`：覆盖子技能根路径；默认定位本仓库 `subskills/sim-geom-opt`；
- `SIM_GEOM_OPT_PYTHON`：优化器 Python 解释器；否则使用其
  `.venv\Scripts\python.exe`。

优化器在独立子进程中运行，**不会向 ANSYS-SKILL 的 `.venv` 安装 OCP/VTK**，因此
不会降级现有 PyVista/VTK 或影响现有 ANSYS 自动化路径。子进程超时默认 300 秒，可用
`--timeout-s` 修改。

## 与现有流水线衔接

```powershell
# 0. 先在 subskills/sim-geom-opt 中 inspect 原始 STEP，查看面 ID/质心并填写 protected_regions（见其 README）
# 1. 优化几何，输出新的 STEP
& $py -X utf8 -m cae_auto.cli optimize-geometry input.step `
  --mode structural --config geom.yaml --output optimized.step

# 2. 用优化后的 STEP 更新 case 的 geometry 并重新做几何盘点
& $py -X utf8 -m cae_auto.cli inventory <updated_case.yaml> --run-id inv02

# 3. 再执行原有求解
& $py -X utf8 -m cae_auto.cli run-case <updated_case.yaml> --run-id r02
```

如果优化没有删除任何面，几何 ID 可能保持不变；仍建议重新运行 `plan` / `inventory`
确认选择器，工具不会假设 ID 稳定。

## 输出

标准输出为单个 JSON，包含模式、优化前后实体/面/边数量、体积、被移除特征摘要和
警告。原模型始终只读，优化结果写入 `--output`；输入输出不能为同一路径。

规则、阈值、`protected_regions` 的完整语法见 `subskills/sim-geom-opt/README.md` 与
`subskills/sim-geom-opt/docs/USER_GUIDE.md`。
