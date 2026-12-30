"""Run capability identity and evidence snapshot (B-02).

Core-only producer of ``capability_snapshot.json`` and route capability
status.  Status is bound to source revision + clean tree + real-machine
evidence registry; documentation labels never promote a route to ``verified``.
"""

from __future__ import annotations

import os
import platform
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

from cae_auto import __version__
from cae_auto.run_manifest import (
    atomic_write_json,
    capture_source_revision,
    sha256_file,
)

SCHEMA_VERSION = "1.0"

STATUS_VERIFIED = "verified"
STATUS_IMPLEMENTED_UNVERIFIED = "implemented_unverified"
STATUS_PLANNED = "planned"
STATUS_BLOCKED = "blocked"
CAPABILITY_STATUSES = (
    STATUS_VERIFIED,
    STATUS_IMPLEMENTED_UNVERIFIED,
    STATUS_PLANNED,
    STATUS_BLOCKED,
)

# Route -> real-machine evidence bound to an exact commit + clean tree.
# Intentionally empty until a release-matrix run is recorded for the current
# commit; an empty registry can never claim ``verified``.
VERIFIED_ROUTES: dict[str, dict[str, Any]] = {}

_IMPLEMENTED_ROUTE_CACHE: frozenset[str] | None = None


def _implemented_routes() -> frozenset[str]:
    global _IMPLEMENTED_ROUTE_CACHE
    if _IMPLEMENTED_ROUTE_CACHE is None:
        try:
            from cae_auto.route_registry import registered_routes

            _IMPLEMENTED_ROUTE_CACHE = frozenset(registered_routes())
        except Exception:
            _IMPLEMENTED_ROUTE_CACHE = frozenset()
    return _IMPLEMENTED_ROUTE_CACHE


def _ansys_version() -> str:
    override = os.environ.get("CAE_AUTO_ANSYS_VERSION")
    if isinstance(override, str) and override.strip():
        return override.strip()
    awp_root = os.environ.get("AWP_ROOT252", "")
    match = re.search(r"v(\d{3})", str(awp_root))
    return match.group(1) if match else "unknown"


def _solver_environment() -> dict[str, Any]:
    return {
        "ansys_version": _ansys_version(),
        "awp_root252": os.environ.get("AWP_ROOT252") or None,
        "python_version": platform.python_version(),
    }


def _source_identity(source_revision: Mapping[str, Any]) -> dict[str, Any]:
    keys = (
        "git_head",
        "git_tag",
        "git_dirty",
        "package_version",
        "tool_name",
        "tool_version",
        "status",
    )
    return {key: source_revision.get(key) for key in keys}


def capability_for_route(
    route: str | None,
    *,
    source_revision: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Return route capability status bound to the current source revision."""
    source = (
        dict(source_revision)
        if isinstance(source_revision, Mapping)
        else capture_source_revision()
    )
    head = source.get("git_head")
    dirty = source.get("git_dirty")
    git_status = source.get("status")
    limitations: list[str] = []
    required_confirmations: list[str] = []
    if not route:
        return {
            "route": None,
            "status": STATUS_PLANNED,
            "source_state": "unverified_revision",
            "verified_revision": None,
            "verified_matrix_ref": None,
            "limitations": ["route 尚未解析，不能执行"],
            "required_confirmations": [],
        }
    if route not in _implemented_routes():
        return {
            "route": route,
            "status": STATUS_PLANNED,
            "source_state": "unverified_revision",
            "verified_revision": None,
            "verified_matrix_ref": None,
            "limitations": ["route 未在统一流水线登记（planned），不能执行"],
            "required_confirmations": [],
        }
    evidence = VERIFIED_ROUTES.get(route)
    if (
        isinstance(evidence, Mapping)
        and isinstance(head, str)
        and evidence.get("revision") == head
        and dirty is False
        and evidence.get("ansys_version") in (None, _ansys_version())
    ):
        status = STATUS_VERIFIED
        verified_revision = str(evidence["revision"])
        matrix_ref = evidence.get("matrix_ref")
    else:
        status = STATUS_IMPLEMENTED_UNVERIFIED
        verified_revision = None
        matrix_ref = None
        limitations.append("当前源码版本没有绑定 commit 的真机验证证据")
    if dirty is True:
        limitations.append("git_dirty=true：工作树有未提交改动，结果不能等同发布验证")
        required_confirmations.append("release_verification_required")
    if git_status == "git_unavailable":
        limitations.append("git 不可用：源码版本无法绑定 commit")
    if status == STATUS_VERIFIED:
        source_state = "verified_revision"
    elif git_status == "git_unavailable":
        source_state = "git_unavailable"
    elif dirty is True:
        source_state = "dirty_working_tree"
    else:
        source_state = "unverified_revision"
    return {
        "route": route,
        "status": status,
        "source_state": source_state,
        "verified_revision": verified_revision,
        "verified_matrix_ref": matrix_ref,
        "limitations": limitations,
        "required_confirmations": required_confirmations,
    }


def build_capability_snapshot(
    route: str | None,
    *,
    source_revision: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Build a self-contained capability_snapshot.json payload for one run/study."""
    source = (
        dict(source_revision)
        if isinstance(source_revision, Mapping)
        else capture_source_revision()
    )
    capability = capability_for_route(route, source_revision=source)
    return {
        "schema_version": SCHEMA_VERSION,
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "tool_version": __version__,
        "source_revision": _source_identity(source),
        "solver_environment": _solver_environment(),
        "route": capability["route"],
        "status": capability["status"],
        "source_state": capability.get("source_state"),
        "verified_revision": capability["verified_revision"],
        "verified_matrix_ref": capability["verified_matrix_ref"],
        "limitations": capability["limitations"],
        "required_confirmations": capability["required_confirmations"],
    }


def write_capability_snapshot(
    target_dir: str | Path,
    *,
    route: str | None,
    source_revision: Mapping[str, Any] | None = None,
) -> tuple[dict[str, Any], Path, str]:
    """Atomically write ``<target_dir>/capability_snapshot.json`` (Core-only)."""
    directory = Path(target_dir).expanduser().resolve()
    if not directory.is_dir():
        raise FileNotFoundError(f"目标目录不存在（拒绝创建）: {directory}")
    snapshot = build_capability_snapshot(route, source_revision=source_revision)
    path = directory / "capability_snapshot.json"
    atomic_write_json(path, snapshot)
    return snapshot, path, sha256_file(path)


__all__ = [
    "SCHEMA_VERSION",
    "STATUS_VERIFIED",
    "STATUS_IMPLEMENTED_UNVERIFIED",
    "STATUS_PLANNED",
    "STATUS_BLOCKED",
    "CAPABILITY_STATUSES",
    "VERIFIED_ROUTES",
    "capability_for_route",
    "build_capability_snapshot",
    "write_capability_snapshot",
]
