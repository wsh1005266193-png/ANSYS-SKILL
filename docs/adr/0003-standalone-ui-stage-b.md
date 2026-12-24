# 独立仿真 UI 阶段 B：独立仓库 + Tauri + CLI 子进程 + 双执行器

全流程独立仿真 UI（阶段 B）需独立于技能仓库发布，又必须复用 ANSYS-SKILL 作为唯一仿真内核。2026-12-24 与用户 grill 确认：UI 独立仓库 `MAVIS/ANSYS-SKILL-UI`（MAVIS 子模块），Tauri 壳（React + TypeScript + Vite 前端），Rust 端以子进程调用 `python -m cae_auto.cli ...` 并解析 JSON stdout，不监听本地端口、无认证。运行时提供双执行器：默认直连 CLI，Agent 执行器按通用命令模板（示例 `zcode.cmd -p {prompt}`）做任务级交接；v1.3.2 不含 3D 查看器与安装包，3D 查看器（three.js）与内核 RST 导出命令放 v1.3.3，打包/安装/升级按阶段 D。

考虑过的选项：
- 本地 HTTP 服务 + 端口/令牌认证（否决：CLI 子进程模型已定，无监听端口即无攻击面，取消即终止子进程）；
- UI 放进 ANSYS-SKILL 的 `ui/` 子目录（否决：界面须独立于技能仓库发布）；
- Electron / pywebview / PySide6（否决：用户选择 Tauri，工具链可自行安装）；
- Agent 作为唯一执行入口（否决：依赖 Agent 登录/额度/非确定性输出，违背独立 UI 且破坏离线可测）；
- 3D 查看器与打包塞进 v1.3.2（否决：跨仓库契约与新 UI 工程同版本风险过高，按小版本推进切到 v1.3.3 与阶段 D）；
- UI/Rust 直接解析 RST 或模型文件（否决：违反 ANSYS-SKILL 是唯一内核维护位置）。

后果：每次直连调用有秒级 Python 冷启动延迟（求解为分钟级，无感）；v1.3.2 真机验收以 `cases/_benchmarks/cantilever_static` 从 UI 端到端走通并与 CLI 直跑对照；Agent 执行器可用性受外部 Agent CLI 与登录状态约束。
