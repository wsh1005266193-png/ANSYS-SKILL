"""Independent mesh-generation capability (structural / thermal) for ANSYS-SKILL.

Two domain modules with separate contracts, sizing rules, quality gates and
runners:

- ``cae_auto.meshing.structural``: ``mesh-structural`` (Mechanical)
- ``cae_auto.meshing.thermal``: ``mesh-thermal`` with ``medium: solid``
  (Mechanical) and ``medium: fluid`` (Fluent Meshing)

Only ``common`` (contracts helpers, sizing math, gate evaluation, reporting,
RunManifest glue) and ``backends`` (ANSYS adapters) are shared; the two domain
modules never import each other's rules.
"""

from __future__ import annotations

__all__ = ["common", "backends", "structural", "thermal"]
