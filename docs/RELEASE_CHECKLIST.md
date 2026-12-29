# 发布与封版检查清单（SOP）

> 适用于 ANSYS-SKILL：离线门禁 → 真机矩阵 → 提交/tag → 父仓库/AI 指向 → 打包/归档 → 恢复演练。
> 任何一档未通过都不得写成“通过”；无 ANSYS 机器只能给出 `unverified/unavailable`，真机结果必须来自实际运行日志与证据。

## 1. 离线门禁（无 ANSYS 可执行）

```powershell
cd G:/AI/01_git/MAVIS\ANSYS-SKILL
.\ANSYS_cae_wish\Scripts\python.exe -m pytest tests\unit -q
.\ANSYS_cae_wish\Scripts\python.exe scripts\precheck_gate.py
.\ANSYS_cae_wish\Scripts\python.exe -m cae_auto.cli doctor
```

- `pytest tests\unit`：全量通过；`requires_ansys` 标记的真实 RST/IronPython 用例在无环境时 skip，不视为失败。
- `scripts\precheck_gate.py`：输出 `status=passed`；包含 `unit_tests`、`preflight_matrix`（预检四态/`next_action`）、`entry_files`（四入口必交文件 + `unit_sync.py`）、`manifest_selfcheck`（正例通过 + 篡改必败）。无 ANSYS 时明确 `real_ansys_verified=false`。
- `doctor`：无 ANSYS 机器上退出码仍为 0，但 `ansys:awp_root252`/`ansys:runwb2` 必须为 `unverified/unavailable`；路径/依赖缺失会列在 `checks` 中。

## 2. 真机门禁（Windows + ANSYS v252）

```powershell
# 真机工作区必须位于 G:/AI/01_git/MAVIS/ANSYS-SKILL/evidence/release_<date>（不得覆盖旧证据）
$py = "G:/AI/01_git/MAVIS\ANSYS-SKILL\ANSYS_cae_wish\Scripts\python.exe"
& $py scripts\release_check.py --workspace G:/AI/01_git/MAVIS/ANSYS-SKILL/evidence/release_20261223
```

- 脚本必须检测 `AWP_ROOT252` 与 `Framework\bin\Win64\RunWB2.exe`；缺失时退出码 2、`status=unavailable`，不执行任何流程，不写“通过”矩阵。
- 默认流程：`static_cantilever`、`static_bolts`、`multimaterial`、`thermal_material`、`thermal_coupled`、`prestressed_rv`、`rv`、`shock_srs`、`mesh_structural`（可用 `--flows` 选择子集，`--list` 查看）。
- v1.3.1 新增流程（默认矩阵共 20 条）：`transient_thermal`、`transient_thermal_hist`、`steady_transient_thermal`、`static_transient_structural`、`static_modal_harmonic`、`static_modal_srs`、`static_modal_transient`、`shared_static_steady`、`shared_steady_transient`、`shared_static_modal`、`shared_modal_transient`；对应 benchmark 在 `cases/_benchmarks/<flow 名>/`，`precheck_gate.py` 预检矩阵同步覆盖 11 个新 benchmark（22 checks）。
- 产物：`<workspace>\release_matrix\verified_matrix_<date>_<time>.json/.md`（flow / status / last_pass_version / commit / date / evidence path / notes）。任一流程失败或超时退出码 1。
- 真机专项（手册另记在 `G:/AI/01_git/MAVIS/ANSYS-SKILL/evidence/dz097_remediation_20261223/README.md`）：热静力链 `unit_sync.py`/`StandardNMM`、N1 `balanced`/`AspectRatio` 探针、DZ097 T1 增加模态阶数、T2 仅盖板 R1.7 孔面局部加密三档；结论按实际结果写入，不追阈值造假。
- 将真机通过记录同步到 `docs/VERIFIED_MATRIX.md`（只写有证据的版本/commit/日期/路径）。

## 3. 版本与提交（需用户明确授权）

1. 更新 `VERSION`、`pyproject.toml`、`src/cae_auto/__init__.py`、`CHANGELOG.md`；运行全量离线门禁与真实矩阵。
2. 更新受本次改动影响的 `docs/` 能力文档及其“适用版本”：按 `CHANGELOG.md` 本次条目涉及的模块同步对应文档（带“适用版本”头的现有 `docs/MESHING.md`、`docs/GEOMETRY_OPTIMIZATION.md`）；文档已落后多个版本时把中间版本遗漏的改动一并补齐，不要只改版本号；未受影响的文档不动。
3. `git status` 确认只含预期修改（不得带入 `.workbuddy/`、临时证据、`ANSYS_cae_wish/`）。
4. 得到用户授权后 commit，并在目标版本打 annotated tag；推送前确认远端与分支。
5. 父仓库 `MAVIS` 的子模块指针按发布流程更新；`G:\AI` 指向文件（README/索引/技能目录等）同步到同一版本号。
6. 归档包/评审包只读冻结；旧评审包与既有证据不得重写。

## 4. 评审/发布包（E6）

```powershell
& $py scripts\build_review_bundle.py --repo <repo> --output <new-bundle-dir> `
  --evidence <run_dir> [--evidence <run_dir> ...] `
  [--omit "cases/mesh/dz097_structural/input/*.step"] [--zip <bundle.zip>]
```

- 输出必须包含 `BUNDLE_MANIFEST.json`（`included/missing/omitted/hash_mismatches` 全量清单，缺失项带原因）、`SOURCE_REVISION.json`（git HEAD/tag/dirty/version）、`SHA256SUMS.txt`。
- 缺文件不得静默裁剪；`--omit` 的每一项都在 `OMITTED.json` 记原因。校验 `python -c "import scripts.build_review_bundle..."` 或脚本返回 `status=passed`。
- 发布包记录 source commit/tag；不同步 GitHub 的评审说明/凭据/私有证据按既有约定处理。

## 5. 备份与恢复演练

- 封版前备份：仓库（含 tag）、`config/`、`materials/`、关键 study/run 证据目录与发布矩阵。
- 恢复演练：在空临时目录用 `build_review_bundle.py` + `SHA256SUMS.txt` 校验恢复包完整性；确认 `verify_bundle` 通过后才宣布归档完成。
- 恢复后运行 `doctor` 与 `precheck_gate.py` 确认离线可复现；真机复测按需另排，不拿旧日志冒充新版本通过。
