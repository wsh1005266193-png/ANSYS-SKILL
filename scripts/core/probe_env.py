"""ANSYS 环境探测（任务书 §2 五项）。纯标准库，不依赖 pyansys。

输出：控制台摘要表 + logs/stageB/probe_env.json + probe_env_report.md
原则：每项实测、缺一项即 FAIL 并给原因，不猜测、不绕过。
"""
import datetime
import importlib.metadata
import json
import os
import re
import socket
import subprocess
import sys
import winreg
from pathlib import Path

WORKSPACE_ROOT = Path(__file__).resolve().parents[2]  # ansys-automation/
LOGS_DIR = WORKSPACE_ROOT / "logs" / "stageB"

ANSYS_DRIVES = ["C:", "D:", "E:", "F:", "G:", "H:"]
V252 = "v252"

# 任务书 §2.2 关键可执行文件（相对 AWP_ROOT252 / 已知布局）
EXE_CHECKS = [
    ("MAPDL",      r"{root}\ansys\bin\winx64\ANSYS252.exe"),
    ("Workbench",  r"{root}\Framework\bin\Win64\RunWB2.exe"),
    ("Mechanical", r"{root}\aisol\bin\winx64\AnsysWBU.exe"),
    ("AEDT",       r"{root}\Win64\ansysedt.exe"),
    ("AEDT(Alt1)", r"{root}\AnsysEM\Win64\ansysedt.exe"),
    ("AEDT(Alt2)", r"{sibling}\AnsysEM\v252\Win64\ansysedt.exe"),
    ("Fluent",     r"{root}\fluent\ntbin\win64\fluent.exe"),
    ("Discovery",  r"{root}\Discovery\Discovery.exe"),
    ("SpaceClaim", r"{root}\scdm\SpaceClaim.exe"),
]

# 任务书 §2.3 必测许可 feature → 所属产品
REQUIRED_FEATURES = {
    "MAPDL":       ["ansys", "preppost"],
    "Mechanical":  ["mech_1", "mech_2"],
    "Icepak(AEDT)": ["Icepak"],
    "Fluent":      ["FLUENT_MESHING", "FLUENT_SETUP_POST"],
    "LS-DYNA":     ["dyna"],
    "Discovery/SC": ["1spacdes", "a_geometry"],
}

PYANSYS_PACKAGES = [
    "ansys-mapdl-core", "ansys-mechanical-core", "ansys-aedt-core",
    "ansys-fluent-core", "ansys-geometry-core", "pyyaml", "pandas", "matplotlib",
]


def _exists(p: str) -> bool:
    try:
        return Path(p).is_file()
    except OSError:
        return False


def check_env_vars() -> dict:
    wanted = {}
    for k, v in os.environ.items():
        ku = k.upper()
        if any(t in ku for t in ("ANSYS", "AWP", "LMD", "LIC", "LSTC", "CADOE", "ICEMCFD")):
            wanted[k] = v
    return wanted


def check_registry() -> dict:
    out = {}
    try:
        key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\ANSYS, Inc.")
        subkeys, i = [], 0
        while True:
            try:
                subkeys.append(winreg.EnumKey(key, i)); i += 1
            except OSError:
                break
        out["HKLM_SOFTWARE_ANSYS_INC_SUBKEYS"] = subkeys
    except OSError as e:
        out["HKLM_SOFTWARE_ANSYS_INC_SUBKEYS"] = f"FAIL: {e}"
    return out


def find_install_root(env_vars: dict) -> tuple[str | None, str]:
    """优先 AWP_ROOT252 环境变量；否则扫描各盘常见位置。返回 (root, 来源)。"""
    for name in ("AWP_ROOT252", "ANSYS252_DIR"):
        v = env_vars.get(name)
        if v and Path(v).is_dir():
            return v, f"env:{name}"
    for d in ANSYS_DRIVES:
        for cand in (rf"{d}\Program Files\ANSYS Inc\{V252}", rf"{d}\ANSYS Inc\{V252}"):
            if Path(cand).is_dir():
                return cand, "drive-scan"
    return None, "not-found"


def check_exes(root: str | None, ansys_inc_parent: str | None) -> dict:
    out = {}
    for name, tmpl in EXE_CHECKS:
        path = tmpl.format(root=root or "N/A",
                           sibling=ansys_inc_parent or "N/A")
        out[name] = {"path": path, "exists": _exists(path)}
    return out


def check_license_server() -> dict:
    out = {"port_1055": "FAIL: 无法连接"}
    try:
        with socket.create_connection(("127.0.0.1", 1055), timeout=3):
            out["port_1055"] = "OK: 本地 1055 有服务监听"
    except OSError as e:
        out["port_1055"] = f"FAIL: {e}"
    try:
        r = subprocess.run(["tasklist", "/FI", "IMAGENAME eq lmgrd.exe"],
                           capture_output=True, timeout=15)
        # Windows 命令输出为本地代码页（GBK），显式按 GBK 解码避免 UTF-8 线程异常
        txt = r.stdout.decode("gbk", errors="replace")
        out["lmgrd_process"] = "OK: lmgrd.exe 运行中" if "lmgrd.exe" in txt else "FAIL: lmgrd 未运行"
    except Exception as e:  # noqa: BLE001 —— 探测脚本只记录不中断
        out["lmgrd_process"] = f"FAIL: {e}"
    return out


def _discover_lic_files(lic_dir: Path) -> list[Path]:
    """枚举 lic 候选文件：常见固定位置优先，其后按路径排序去重递归搜索。"""
    preferred = [
        lic_dir / "license_files" / "ansyslmd.lic",
        lic_dir / "shared_files" / "licensing" / "ansyslmd.lic",
        lic_dir / "ansyslmd.lic",
    ]
    found: list[Path] = []
    seen: set[str] = set()
    for candidate in preferred:
        if candidate.is_file():
            key = str(candidate.resolve()).lower()
            if key not in seen:
                seen.add(key)
                found.append(candidate)
    try:
        for candidate in sorted(lic_dir.rglob("*.lic")):
            if candidate.is_file():
                key = str(candidate.resolve()).lower()
                if key not in seen:
                    seen.add(key)
                    found.append(candidate)
    except OSError:
        pass
    return found


def check_lic_features(env_vars: dict) -> dict:
    lic_dir = env_vars.get("ANSYSLIC_DIR")
    out = {"lic_file": None, "lic_candidates": [], "features": {}, "required": {},
           "issuers": [], "issued": []}
    if not lic_dir:
        out["lic_file"] = "FAIL: ANSYSLIC_DIR 未设置"
        return out
    candidates = _discover_lic_files(Path(lic_dir))
    out["lic_candidates"] = [str(p) for p in candidates]
    if not candidates:
        out["lic_file"] = f"FAIL: {lic_dir} 下未找到 lic 文件"
        return out
    lic_path = candidates[0]
    out["lic_file"] = str(lic_path)
    try:
        text = lic_path.read_text(encoding="utf-8", errors="ignore")
    except OSError as e:
        out["lic_file"] = f"FAIL: 读取失败 {e}"
        return out
    # FlexLM 续行以反斜杠结尾，ISSUER/ISSUED 等字段在续行上：先合并再解析
    for line in re.sub(r"\\\s*\r?\n\s*", " ", text).splitlines():
        line = line.strip()
        if not line.startswith(("FEATURE", "INCREMENT")):
            continue
        parts = line.split()
        if len(parts) < 3:
            continue
        # FlexLM: FEATURE/INCREMENT name vendor version expires [count] ...
        vendor = parts[2]
        version = parts[3] if len(parts) > 3 else "?"
        expires = parts[4] if len(parts) > 4 else "?"
        # count 可省略；其后可能是 ISSUER=... 等键值字段，不能误当 count
        count = parts[5] if len(parts) > 5 and "=" not in parts[5] else "?"
        out["features"].setdefault(
            parts[1], f"vendor={vendor} ver={version} expires={expires} count={count}")
        m = re.search(r'\bISSUER\s*=\s*(?:"([^"]*)"|(\S+))', line)
        if m:
            # 续行拼接可能把一个值拆在两行，空白数量不一致 → 归一后再去重
            issuer = re.sub(r"\s+", " ", m.group(1) or m.group(2))
            if issuer not in out["issuers"]:
                out["issuers"].append(issuer)
        m = re.search(r"\bISSUED\s*=(\S+)", line)
        if m and m.group(1) not in out["issued"]:
            out["issued"].append(m.group(1))
    for product, feats in REQUIRED_FEATURES.items():
        out["required"][product] = {f: ("OK " + out["features"][f]) if f in out["features"]
                                    else "缺失" for f in feats}
    return out


def evaluate_report(report: dict) -> list[str]:
    """汇总所有核查项的失败原因；空列表表示全部通过。"""
    failures: list[str] = []
    root = report.get("install_root", {})
    if not root.get("path"):
        failures.append(f"安装根目录未找到（来源 {root.get('source')}）")
    for name, info in report.get("executables", {}).items():
        if not info.get("exists"):
            failures.append(f"可执行文件缺失: {name} ({info.get('path')})")
    for key, value in report.get("license_server", {}).items():
        if isinstance(value, str) and value.startswith("FAIL"):
            failures.append(f"许可证服务检查失败: {key}: {value}")
    lic = report.get("lic_features", {})
    lic_file = lic.get("lic_file")
    if not lic_file or (isinstance(lic_file, str) and lic_file.startswith("FAIL")):
        failures.append(f"lic 文件检查失败: {lic_file}")
    for product, feats in lic.get("required", {}).items():
        for feat, status in feats.items():
            if not str(status).startswith("OK"):
                failures.append(f"必测许可 feature 缺失: {product}/{feat}")
    for pkg, ver in report.get("python", {}).get("packages", {}).items():
        if ver is None:
            failures.append(f"Python 包未安装: {pkg}")
    return failures


def check_python_and_packages() -> dict:
    out = {"python": sys.version.split()[0], "python_path": sys.executable, "packages": {}}
    for pkg in PYANSYS_PACKAGES:
        try:
            out["packages"][pkg] = importlib.metadata.version(pkg)
        except importlib.metadata.PackageNotFoundError:
            out["packages"][pkg] = None
    return out


def write_reports(report: dict) -> None:
    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    (LOGS_DIR / "probe_env.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    md = ["# 阶段 B 环境探测（自动生成 probe_env.py）",
          f"生成时间：{report['generated_at']}", ""]
    md += ["## 1. 安装根目录", f"- 根目录：`{report['install_root']['path']}`（来源：{report['install_root']['source']}）", ""]
    md += ["## 2. 求解器可执行文件", "| 模块 | 路径 | 存在 |", "|---|---|---|"]
    for name, info in report["executables"].items():
        md.append(f"| {name} | `{info['path']}` | {'✅' if info['exists'] else '❌'} |")
    md += ["", "## 3. 许可证服务与文件", ""]
    for k, v in report["license_server"].items():
        md.append(f"- {k}: {v}")
    lic = report["lic_features"]
    md.append(f"- lic 文件：{lic['lic_file']}")
    md.append(f"- ISSUER（签发方）：{', '.join(lic.get('issuers', [])) or '未标注'}")
    md.append(f"- ISSUED：{', '.join(lic.get('issued', [])) or '未标注'}")
    md.append("- 注：feature 清单是静态文本解析，只表示该行存在，不代表能签出；签出以冒烟测试为准")
    md += ["", "### 必测 feature（lic 文件静态清单，真实 checkout 见冒烟测试）", "| 产品 | feature | 状态 |", "|---|---|---|"]
    for product, feats in report["lic_features"]["required"].items():
        for f, st in feats.items():
            md.append(f"| {product} | {f} | {'✅' if st.startswith('OK') else '❌ ' + st} |")
    md += ["", "## 4. Python 环境", f"- 版本：{report['python']['python']}（{report['python']['python_path']}）", "", "## 5. ansys-* 包", "| 包 | 版本 |", "|---|---|"]
    for pkg, ver in report["python"]["packages"].items():
        md.append(f"| {pkg} | {ver or '未安装'} |")
    (LOGS_DIR / "probe_env_report.md").write_text("\n".join(md), encoding="utf-8")


def main() -> int:
    env = check_env_vars()
    root, source = find_install_root(env)
    parent = str(Path(root).parent) if root else None
    report = {
        "generated_at": datetime.datetime.now().isoformat(),
        "install_root": {"path": root, "source": source},
        "env_vars": env,
        "registry": check_registry(),
        "executables": check_exes(root, parent),
        "license_server": check_license_server(),
        "lic_features": check_lic_features(env),
        "python": check_python_and_packages(),
    }
    write_reports(report)

    # 控制台摘要
    print("=" * 60)
    print(f"[1] 安装根目录: {root}  (来源 {source})")
    print("[2] 关键可执行文件:")
    for name, info in report["executables"].items():
        print(f"    {'OK ' if info['exists'] else 'MISS'} {name:<12} {info['path']}")
    print("[3] 许可证服务:")
    for k, v in report["license_server"].items():
        print(f"    {k}: {v}")
    for product, feats in report["lic_features"]["required"].items():
        for f, st in feats.items():
            print(f"    feature [{product}] {f}: {'在清单内' if st.startswith('OK') else '缺失'}")
    print(f"    ISSUER: {', '.join(report['lic_features'].get('issuers', [])) or '未标注'}")
    print(f"[4] Python: {report['python']['python']} @ {report['python']['python_path']}")
    print("[5] ansys-* 包:")
    for pkg, ver in report["python"]["packages"].items():
        print(f"    {pkg}: {ver or '未安装'}")
    print("=" * 60)
    failures = evaluate_report(report)
    if failures:
        print(f"[FAIL] 环境核查未通过，共 {len(failures)} 项:")
        for item in failures:
            print(f"    - {item}")
        print(f"完整报告: {LOGS_DIR / 'probe_env_report.md'} 与 probe_env.json")
        return 1
    print("[OK] 环境核查全部通过")
    print(f"完整报告: {LOGS_DIR / 'probe_env_report.md'} 与 probe_env.json")
    return 0


if __name__ == "__main__":
    sys.exit(main())
