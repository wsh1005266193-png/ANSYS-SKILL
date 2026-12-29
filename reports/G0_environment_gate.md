# G0 环境门禁报告

- 日期：2026-12-17（Asia/Shanghai）
- 对象：ANSYS 2025 R2（v252）/ Windows 本机
- 结论：**Mechanical 无头控制链通过；本轮新建的 Workbench 批处理传输器也完成了真实静力基准（见 G2 报告）。MAPDL 直接求解许可仍未通过，禁止把 MAPDL VERIFICATION 输出当结果。**

## 1. 环境探测

命令（通过 `ansys-automation` 技能出口）：

```powershell
& 'G:\GITHUB\MAVIS\ANSYS-SKILL\.venv\Scripts\python.exe' -X utf8 `
  'G:\GITHUB\MAVIS\ANSYS-SKILL\scripts\core\probe_env.py'
```

结果：退出码 `0`，摘要见 `evidence/probe_env_run.txt`。

- 安装/组件：`ANSYS252.exe`、`RunWB2.exe`、`ansys\...`、`AnsysWBU.exe`、`fluent.exe`、`Discovery.exe` 存在；`ansysedt.exe` 与 `SpaceClaim.exe` 缺失。
- 许可服务：本机 1055 端口监听，`lmgrd.exe` 运行；探测列表可见 `ansys`、`preppost`、`mech_1`、`mech_2`、`FLUENT_*`、`dyna` 等 feature，`Icepak` 缺失。
  - **注意**：清单里出现 feature 不等于 checkout 成功，必须看下方实际冒烟。
- 安装性质（用户补充确认）：本机 ANSYS 由软件管家下载的第三方整合安装包提供，不是官方完整原版环境；组件裁剪/许可不稳定属于已接受的环境边界。所有能力按每次真实探测，不假定官方完整版，也不修改或绕过许可。
- Python：3.12.10（技能隔离 `.venv`）。
- 已装 PyAnsys：`ansys-mechanical-core 0.13.5`、`ansys-mapdl-core 0.74.1`、`ansys-fluent-core 0.45.0`、`ansys-workbench-core 0.15.0`（本轮新装候选）、`PyYAML 6.0.4`、`pandas 2.3.3`、`matplotlib 3.11.2`。
- AEDT/Icepak 路线：AEDT 本体、Icepak feature、`ansys-aedt-core` 均缺失，仍阻塞，不纳入首条主线。

## 2. PyMechanical gRPC / ACT 门禁：通过

执行加固后的 `scripts/core/smoke_mech.py`：

```text
exit=0
OK: Mechanical 进程启动并建立 grpc 连接
OK: Mechanical 冒烟通过 version=252 script_channel=run_python_script
   script_return=MECH-SMOKE-OK 2.7.4
```

证据：`evidence/smoke_mech_run.txt`、`evidence/smoke_mech_20261217_133516.log`。

补充观察：

- 本机 v252 基础版需 `transport_mode="insecure"`，客户端给出无 TLS 警告但本地 gRPC 连接成功。
- 加固后的冒烟必须收到 ACT 返回的 `MECH-SMOKE-OK` 哨兵；本轮真实通过，不只是进程启动。
- 运行结束后等待数秒复查，`AnsysWBU` 等 Mechanical 求解进程已全部退出，未遗留占锁进程。
- 仍在串行执行，期间未并发启动其他求解器。

## 3. PyMAPDL 门禁：阻断（可复现）

执行加固后的 `scripts/mapdl/smoke_mapdl.py`：

```text
exit=1
OK: MAPDL gRPC 连接成功 version=25.2
FAIL: MAPDL 冒烟失败: RuntimeError: MAPDL 处于 VERIFICATION RUN 模式：求解器许可（feature 'ansys'）checkout 失败，结果无效；命中完整输出文件: .__tmp__.out。
```

证据：`evidence/smoke_mapdl_run.txt`；完整日志在技能本地忽略目录 `G:\GITHUB\MAVIS\ANSYS-SKILL\logs\stageB\smoke_mapdl_20261217_133610.log`。

- gRPC/前处理能连上不代表能求解；MAPDL 进入验证模式后输出不可用。
- 修复后的守卫已能在真实运行中拦截，退出码为 `1`；本轮没有绕过或修改许可。
- 直接影响：依赖 `ANSYS252.exe` 求解器（原生 APDL/直接 MAPDL 静力/热）的路线不可用于交付结果。方案主路径是 Workbench/Mechanical，因此优先继续验证 Mechanical 求解链，而不是把 MAPDL 当唯一实现。

## 4. Workbench 项目层与既有证据

- 已将 `ansys-workbench-core==0.15.0` 安装到技能隔离环境，导入版本确认成功；源码调研确认其本质是低层 gRPC 客户端，项目命令仍通过 Workbench journal 字符串执行。本轮没有单独调用 PyWorkbench，而采用更直接的 `RunWB2.exe -B -R journal.wbjn`。
- 本机发现既有 `G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/m0` 实验目录（日期 2026-12-12，非本轮新流水线生成）：其中 `g0_minimal/r14` 记录 Mechanical 静力求解完成且支反力平衡，`l1_link_modal/r10` 记录 Modal→Random Vibration 联动求解得到非零 1σ 响应。它们只作为可复用线索/复现参照，不冒充新流水线结果。
- 本轮新传输器 `cae_auto.ansys.run_workbench_mechanical_batch` 已在 `G:/AI/01_git/MAVIS/ANSYS-SKILL/ansys_work/cae_auto/benchmarks/cantilever_static/r02` 重新完成真实导入、网格、静力求解与回读，证明环境当前仍可用。详见 `reports/G2_static_benchmark.md`。
- `ansys-mapdl-reader 0.56.0` 已安装，可作为 RST/RTH 外部读取候选；`ansys-dpf-core` 尚未安装或验证。

## 5. 门禁结论与下一步

| 路线 | 结论 | 处置 |
|---|---|---|
| Mechanical gRPC/ACT | **通过** | 作为首个真实闭环主线 |
| Workbench journal + Mechanical 真实静力 | **通过** | 新传输器已跑通基准，见 G2 报告 |
| PyMAPDL 求解 | **阻断** | 不用于交付；仅保留失败守卫与后续许可修复后复测入口 |
| PyWorkbench 高层客户端 | **待运行时验证** | 当前不阻塞：直接 RunWB2 批处理已通过，保留为后续候选 |
| Fluent / Icepak / AEDT | 未纳入本轮 | Fluent 仅保留可视化子技能；Icepak 缺本体与许可 |
| 通用输入→求解器映射/热/随机振动 | **未完成** | 目前只有受控悬臂夹具真实静力闭环；禁止把基准脚本冒充生产通用求解器 |
