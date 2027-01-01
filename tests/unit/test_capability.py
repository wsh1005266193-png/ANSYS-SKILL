"""B-02 capability identity and snapshot tests."""

from __future__ import annotations

import json
from pathlib import Path

from cae_auto.capability import (
    CAPABILITY_STATUSES,
    STATUS_IMPLEMENTED_UNVERIFIED,
    STATUS_PLANNED,
    STATUS_VERIFIED,
    build_capability_snapshot,
    capability_for_route,
    write_capability_snapshot,
)
from cae_auto import __version__
from cae_auto.capability import VERIFIED_ROUTES
from cae_auto.planning.chain_catalog import list_chains
from cae_auto.pipeline import preview_case

ROOT = Path(__file__).resolve().parents[2]
BENCH = ROOT / "cases" / "_benchmarks"


def _source(head: str = "abc123", dirty: bool = False) -> dict:
    return {
        "git_head": head,
        "git_tag": None,
        "git_dirty": dirty,
        "package_version": "1.3.10",
        "tool_name": "cae-auto",
        "tool_version": "1.3.10",
        "status": "captured",
    }


def test_clean_and_dirty_source_identity_differ() -> None:
    clean = build_capability_snapshot("static_loads", source_revision=_source(dirty=False))
    dirty = build_capability_snapshot("static_loads", source_revision=_source(dirty=True))
    assert clean["source_revision"]["git_dirty"] is False
    assert dirty["source_revision"]["git_dirty"] is True
    assert clean["limitations"] != dirty["limitations"]
    assert any("dirty" in item or "未提交" in item for item in dirty["limitations"])
    assert any("release_verification_required" in item for item in dirty["required_confirmations"])
    assert clean["status"] in CAPABILITY_STATUSES
    # no verified evidence for this synthetic revision
    assert clean["status"] == STATUS_IMPLEMENTED_UNVERIFIED
    assert dirty["status"] == STATUS_IMPLEMENTED_UNVERIFIED


def test_verified_requires_exact_clean_commit_and_unknown_route_is_planned(monkeypatch) -> None:
    monkeypatch.setitem(
        VERIFIED_ROUTES,
        "static_loads",
        {"revision": "abc123", "matrix_ref": "docs/VERIFIED_MATRIX.md#static", "ansys_version": "252"},
    )
    clean = capability_for_route("static_loads", source_revision=_source("abc123", False))
    assert clean["status"] == STATUS_VERIFIED
    assert clean["verified_revision"] == "abc123"
    assert clean["verified_matrix_ref"] == "docs/VERIFIED_MATRIX.md#static"

    dirty = capability_for_route("static_loads", source_revision=_source("abc123", True))
    assert dirty["status"] == STATUS_IMPLEMENTED_UNVERIFIED
    assert dirty["verified_revision"] is None
    assert any("dirty" in item or "未提交" in item for item in dirty["limitations"])

    other = capability_for_route("static_loads", source_revision=_source("def456", False))
    assert other["status"] == STATUS_IMPLEMENTED_UNVERIFIED

    unknown = capability_for_route("not_a_real_route", source_revision=_source())
    assert unknown["status"] == STATUS_PLANNED
    assert unknown["verified_revision"] is None
    assert unknown["limitations"]


def test_snapshot_is_self_contained_and_written_atomically(tmp_path: Path) -> None:
    snapshot, path, digest = write_capability_snapshot(
        tmp_path, route="steady_thermal", source_revision=_source()
    )
    assert path.name == "capability_snapshot.json"
    assert path.is_file()
    loaded = json.loads(path.read_text(encoding="utf-8"))
    assert loaded == snapshot
    assert len(digest) == 64
    assert loaded["route"] == "steady_thermal"
    assert loaded["tool_version"] == __version__
    assert loaded["solver_environment"]["python_version"]
    assert "ansys_version" in loaded["solver_environment"]
    assert set(loaded) >= {
        "schema_version",
        "tool_version",
        "source_revision",
        "solver_environment",
        "route",
        "status",
        "verified_revision",
        "verified_matrix_ref",
        "limitations",
        "required_confirmations",
    }
    # moving/copying outside the repository must still explain its source
    moved = tmp_path / "moved" / "snapshot.json"
    moved.parent.mkdir()
    moved.write_bytes(path.read_bytes())
    assert json.loads(moved.read_text(encoding="utf-8"))["source_revision"]["git_head"] == "abc123"


def test_plan_and_chains_expose_capability_status() -> None:
    case_path = BENCH / "cantilever_static" / "case.yaml"
    plan = preview_case(
        case_path,
        inventory_path=case_path.parent / "observed_inventory.json",
    )
    capability = plan["capability"]
    assert capability["route"] == "static_loads"
    assert capability["status"] in CAPABILITY_STATUSES
    assert capability["status"] == STATUS_IMPLEMENTED_UNVERIFIED
    assert capability["limitations"]
    assert (ROOT / "cases" / "_benchmarks" / "cantilever_static" / "case.yaml").is_file()

    chains = list_chains(include_planned=True)
    assert chains
    for entry in chains:
        assert entry["capability_status"] in CAPABILITY_STATUSES
        if not entry["implemented"]:
            assert entry["capability_status"] == STATUS_PLANNED
    implemented = [entry for entry in chains if entry["implemented"]]
    assert implemented
    assert all(
        entry["capability_status"] != STATUS_VERIFIED for entry in implemented
    ), "current dirty/unverified revision must not report verified"
