#!/usr/bin/env python3
"""Build a review/release bundle with explicit included/missing/omitted lists (E6).

Copies repository sources plus manifest-referenced run inputs/evidence, records
every manifest reference (never silently drops missing files), records the
source git revision, and writes SHA256SUMS.txt + BUNDLE_MANIFEST.json.
"""

from __future__ import annotations

import argparse
import fnmatch
import hashlib
import json
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = REPO_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

_SKIP_DIRS = {
    ".git",
    ".venv",
    "ANSYS_cae_wish",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    ".workbuddy",
    "logs",
}


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _normalise_rel(raw: str) -> str:
    text = raw.replace("\\", "/")
    while text.startswith("./"):
        text = text[2:]
    return text


def list_source_files(
    repo_root: Path, omit_patterns: Iterable[str] = ()
) -> tuple[list[str], list[dict[str, str]]]:
    """Return tracked/source relative paths and explicit omitted entries."""

    repo_root = repo_root.expanduser().resolve()
    patterns = [str(item) for item in omit_patterns if str(item).strip()]
    if (repo_root / ".git").exists():
        import subprocess

        proc = subprocess.run(
            ["git", "-C", str(repo_root), "ls-files", "-z"],
            capture_output=True,
            timeout=30,
            check=False,
        )
        if proc.returncode == 0:
            raw_items = [
                item.decode("utf-8", errors="replace")
                for item in proc.stdout.split(b"\x00")
                if item
            ]
        else:
            raw_items = []
    else:
        raw_items = []
    if not raw_items:
        for path in sorted(repo_root.rglob("*")):
            if not path.is_file():
                continue
            rel_parts = path.relative_to(repo_root).parts
            if any(part in _SKIP_DIRS for part in rel_parts):
                continue
            raw_items.append(path.relative_to(repo_root).as_posix())
    included: list[str] = []
    omitted: list[dict[str, str]] = []
    for raw in sorted(set(_normalise_rel(item) for item in raw_items)):
        matched = next(
            (pattern for pattern in patterns if fnmatch.fnmatch(raw, pattern) or fnmatch.fnmatch(Path(raw).name, pattern)),
            None,
        )
        if matched is not None:
            omitted.append(
                {"path": raw, "reason": f"explicit --omit {matched!r}"}
            )
            continue
        if (repo_root / raw).is_file():
            included.append(raw)
        else:
            omitted.append({"path": raw, "reason": "listed but missing at source"})
    return included, omitted


def collect_manifest_references(run_dir: Path) -> dict[str, Any]:
    """List all manifest input/evidence references plus verification status."""

    from cae_auto.run_manifest import load_manifest, verify_evidence_hashes

    run_dir = run_dir.expanduser().resolve()
    manifest_path = run_dir / "run_manifest.json"
    result: dict[str, Any] = {
        "run_dir": str(run_dir),
        "manifest_path": str(manifest_path),
        "manifest_exists": manifest_path.is_file(),
        "references": [],
        "manifest_verification": None,
        "error": None,
    }
    if not manifest_path.is_file():
        result["error"] = "run_manifest.json missing"
        return result
    try:
        manifest = load_manifest(run_dir)
    except Exception as exc:
        result["error"] = f"manifest invalid: {type(exc).__name__}: {exc}"
        return result
    verification = verify_evidence_hashes(manifest, run_dir)
    result["manifest_verification"] = {
        "ok": bool(verification.ok),
        "failures": [check.to_dict() for check in verification.failures],
        "check_count": len(verification.checks),
    }
    for ref in manifest.inputs:
        result["references"].append(
            {
                "kind": "input",
                "owner": ref.role,
                "path": ref.path,
                "sha256": ref.sha256,
                "size_bytes": ref.size_bytes,
            }
        )
    for stage in manifest.stages:
        for ref in stage.evidence:
            result["references"].append(
                {
                    "kind": "evidence",
                    "owner": stage.name,
                    "path": ref.path,
                    "sha256": ref.sha256,
                    "size_bytes": ref.size_bytes,
                }
            )
    return result


def _resolve_ref_path(run_dir: Path, raw: str) -> Path:
    candidate = Path(raw)
    if candidate.is_absolute():
        return candidate
    return (run_dir / candidate).resolve()


def _safe_parts(text: str) -> list[str]:
    parts = [
        part
        for part in text.replace("\\", "/").split("/")
        if part and part not in (".", "..", ":")
    ]
    return parts or ["_root"]


def build_bundle(
    repo_root: str | Path,
    output_dir: str | Path,
    *,
    evidence_run_dirs: Iterable[str | Path] = (),
    omit_patterns: Iterable[str] = (),
    allow_missing: bool = False,
    zip_output: str | Path | None = None,
) -> dict[str, Any]:
    from cae_auto.run_manifest import capture_source_revision

    repo_root = Path(repo_root).expanduser().resolve()
    output_dir = Path(output_dir).expanduser().resolve()
    if output_dir.exists() and any(output_dir.iterdir()):
        raise FileExistsError(f"输出目录已存在且非空，拒绝覆盖: {output_dir}")
    output_dir.mkdir(parents=True, exist_ok=True)

    source_revision = capture_source_revision()
    included: list[dict[str, Any]] = []
    missing: list[dict[str, Any]] = []
    omitted: list[dict[str, Any]] = []
    hash_mismatches: list[dict[str, Any]] = []
    evidence_manifests: list[dict[str, Any]] = []

    source_files, source_omitted = list_source_files(repo_root, omit_patterns)
    omitted.extend({"kind": "source", **item} for item in source_omitted)
    for rel in source_files:
        src = repo_root / rel
        dest = output_dir / "source" / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dest)
        included.append(
            {
                "kind": "source",
                "source_path": str(src),
                "bundle_path": dest.relative_to(output_dir).as_posix(),
                "sha256": _sha256_file(dest),
                "size_bytes": dest.stat().st_size,
            }
        )

    used_labels: set[str] = set()
    for raw_run in evidence_run_dirs:
        run_dir = Path(raw_run).expanduser().resolve()
        label = run_dir.name or "run"
        if label in used_labels:
            label = f"{run_dir.parent.name}__{label}"
        used_labels.add(label)
        info = collect_manifest_references(run_dir)
        evidence_manifests.append(
            {
                "label": label,
                "run_dir": str(run_dir),
                "manifest_verification": info.get("manifest_verification"),
                "error": info.get("error"),
            }
        )
        manifest_file = run_dir / "run_manifest.json"
        if manifest_file.is_file():
            dest_manifest = output_dir / "evidence" / label / "run_manifest.json"
            dest_manifest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(manifest_file, dest_manifest)
            included.append(
                {
                    "kind": "manifest",
                    "run": label,
                    "source_path": str(manifest_file),
                    "bundle_path": dest_manifest.relative_to(output_dir).as_posix(),
                    "sha256": _sha256_file(dest_manifest),
                }
            )
        if info.get("error"):
            missing.append(
                {
                    "kind": "manifest",
                    "run": label,
                    "owner": "run_manifest",
                    "path": str(manifest_file),
                    "reason": str(info["error"]),
                }
            )
        for ref in info.get("references") or []:
            resolved = _resolve_ref_path(run_dir, ref["path"])
            if not resolved.is_file():
                missing.append(
                    {
                        "kind": ref["kind"],
                        "run": label,
                        "owner": ref["owner"],
                        "path": str(resolved),
                        "manifest_path": ref["path"],
                        "reason": "referenced file missing at source",
                    }
                )
                continue
            parts = _safe_parts(ref["path"])
            dest = (
                output_dir
                / "evidence"
                / label
                / ref["kind"]
                / _safe_parts(ref["owner"])[0]
                / Path(*parts).name
            )
            if dest.exists():
                dest = dest.with_name(dest.stem + "__" + ref["sha256"][:8] + dest.suffix)
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(resolved, dest)
            actual_sha = _sha256_file(dest)
            entry = {
                "kind": ref["kind"],
                "run": label,
                "owner": ref["owner"],
                "source_path": str(resolved),
                "bundle_path": dest.relative_to(output_dir).as_posix(),
                "sha256": actual_sha,
                "expected_sha256": ref["sha256"],
                "match": actual_sha == ref["sha256"],
            }
            included.append(entry)
            if actual_sha != ref["sha256"]:
                hash_mismatches.append(entry)

    omitted_path = output_dir / "OMITTED.json"
    if omitted:
        omitted_path.write_text(
            json.dumps(omitted, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
    revision_path = output_dir / "SOURCE_REVISION.json"
    revision_payload = {
        "source_revision": source_revision,
        "captured_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "repo_root": str(repo_root),
    }
    revision_path.write_text(
        json.dumps(revision_payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    ok = not hash_mismatches and (allow_missing or not missing)
    manifest_payload = {
        "schema_version": "1.0",
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "repo_root": str(repo_root),
        "source_revision": source_revision,
        "allow_missing": bool(allow_missing),
        "ok": bool(ok),
        "counts": {
            "included": len(included),
            "missing": len(missing),
            "omitted": len(omitted),
            "hash_mismatches": len(hash_mismatches),
        },
        "included": included,
        "missing": missing,
        "omitted": omitted,
        "hash_mismatches": hash_mismatches,
        "evidence_manifests": evidence_manifests,
    }
    manifest_path = output_dir / "BUNDLE_MANIFEST.json"
    manifest_path.write_text(
        json.dumps(manifest_payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    sums_path = output_dir / "SHA256SUMS.txt"
    all_files = sorted(
        path
        for path in output_dir.rglob("*")
        if path.is_file() and path != sums_path
    )
    lines = [
        f"{_sha256_file(path)}  {path.relative_to(output_dir).as_posix()}"
        for path in all_files
    ]
    sums_path.write_text("\n".join(lines) + "\n", encoding="utf-8")

    verification = verify_bundle(output_dir)
    final_ok = bool(ok and verification["ok"])
    zip_path: str | None = None
    if zip_output is not None:
        zip_target = Path(zip_output).expanduser().resolve()
        zip_target.parent.mkdir(parents=True, exist_ok=True)
        archive_base = zip_target.with_suffix("")
        archive_path = Path(
            shutil.make_archive(str(archive_base), "zip", root_dir=str(output_dir))
        )
        zip_path = str(archive_path)
    return {
        "status": "passed" if final_ok else "failed",
        "ok": final_ok,
        "output_dir": str(output_dir),
        "manifest_path": str(manifest_path),
        "sums_path": str(sums_path),
        "zip_path": zip_path,
        "counts": manifest_payload["counts"],
        "missing": missing,
        "omitted_count": len(omitted),
        "hash_mismatches": hash_mismatches,
        "evidence_manifests": evidence_manifests,
        "source_revision": source_revision,
        "sums_verification": verification,
    }


def verify_bundle(output_dir: str | Path) -> dict[str, Any]:
    directory = Path(output_dir).expanduser().resolve()
    sums_path = directory / "SHA256SUMS.txt"
    if not sums_path.is_file():
        return {"ok": False, "checked": 0, "failures": ["SHA256SUMS.txt missing"]}
    failures: list[str] = []
    checked = 0
    listed: set[str] = set()
    for line_number, line in enumerate(
        sums_path.read_text(encoding="utf-8").splitlines(), start=1
    ):
        if not line.strip():
            continue
        if "  " not in line:
            failures.append(f"line {line_number}: malformed")
            continue
        digest, rel = line.split("  ", 1)
        listed.add(rel)
        target = directory / rel
        checked += 1
        if not target.is_file():
            failures.append(f"missing: {rel}")
            continue
        actual = _sha256_file(target)
        if actual != digest:
            failures.append(f"hash_mismatch: {rel}")
    return {"ok": not failures, "checked": checked, "failures": failures}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", default=str(REPO_ROOT))
    parser.add_argument("--output", required=True)
    parser.add_argument(
        "--evidence",
        action="append",
        default=[],
        help="run directory whose run_manifest.json inputs/evidence are bundled",
    )
    parser.add_argument(
        "--omit",
        action="append",
        default=[],
        help="explicit source glob to omit (recorded with reason)",
    )
    parser.add_argument("--allow-missing", action="store_true")
    parser.add_argument("--zip", default=None, help="optional zip output path")
    args = parser.parse_args(argv)
    try:
        payload = build_bundle(
            args.repo,
            args.output,
            evidence_run_dirs=args.evidence,
            omit_patterns=args.omit,
            allow_missing=args.allow_missing,
            zip_output=args.zip,
        )
    except (ValueError, FileExistsError, FileNotFoundError) as exc:
        print(json.dumps({"status": "rejected", "error": str(exc)}, ensure_ascii=False))
        return 2
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0 if payload["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
