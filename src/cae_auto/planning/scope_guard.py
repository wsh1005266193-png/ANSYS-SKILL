"""Shared top-level scope guard for single-route resolvers.

Each resolver consumes a small set of top-level CaseSpec blocks.  Any other
non-empty analysis block, load section or unsupported bookkeeping field must be
rejected explicitly: silently dropping a requested physics block would make a
successful run answer a different question than the user asked.
"""

from __future__ import annotations

from typing import Iterable

from cae_auto.contract.models import CaseSpec

_ANALYSIS_BLOCKS = (
    "thermal",
    "transient_thermal",
    "random_vibration",
    "shock",
    "coupling",
    "harmonic_response",
    "transient_structural",
    "fatigue",
    "topology_optimization",
    "workflow",
)


def unsupported_top_level_fields(
    case: CaseSpec, consumed: Iterable[str] = ()
) -> list[str]:
    """Return names of top-level inputs present on ``case`` but not consumed.

    ``consumed`` names the fields the caller maps into its solver setup, e.g.
    ``{"loads", "gravity"}`` for static-loads resolvers.  Analysis blocks are
    checked for ``is not None``; loads, bolts and requested_metrics are checked
    for truthiness / presence.
    """

    used = set(consumed)
    unsupported: list[str] = []
    for name in _ANALYSIS_BLOCKS:
        if name in used:
            continue
        if getattr(case, name) is not None:
            unsupported.append(name)
    if "loads" not in used and case.loads:
        unsupported.append("loads")
    if "gravity" not in used and case.gravity is not None:
        unsupported.append("gravity")
    if "bolts" not in used and case.bolts:
        unsupported.append("bolts")
    if "requested_metrics" not in used and case.requested_metrics:
        unsupported.append("requested_metrics")
    return unsupported
