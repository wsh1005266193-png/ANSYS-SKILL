"""Canonical mesh-settings fingerprint shared by convergence and review."""

from __future__ import annotations

import hashlib
import json
from typing import Any, Mapping


def mesh_settings_fingerprint(mesh: Mapping[str, Any] | None) -> str:
    """Return a stable SHA-256 over the mesh block (profile/gates/refinements included)."""
    payload: Any
    if isinstance(mesh, Mapping):
        # JSON-normalize tuples/lists and nested values deterministically.
        try:
            payload = json.loads(
                json.dumps(dict(mesh), ensure_ascii=False, sort_keys=True, default=str)
            )
        except (TypeError, ValueError):
            payload = dict(mesh)
    else:
        payload = None
    text = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


__all__ = ["mesh_settings_fingerprint"]
