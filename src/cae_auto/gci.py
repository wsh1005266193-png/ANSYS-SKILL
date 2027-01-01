"""Grid Convergence Index (GCI) / Richardson extrapolation pure functions.

Implements the Celik (2008) / ASME V&V 20 style procedure used by
``mesh-convergence`` as an opt-in criterion (``decision_mode="gci"``).  All
functions are pure math over plain values; the legacy relative-change
criterion stays the default in :mod:`cae_auto.convergence`.
"""

from __future__ import annotations

import math
from typing import Any, Mapping, Sequence

EPS_ZERO_REL = 1e-12
RHO_TOL = 1e-9
P_MAX = 50.0

# Oberkampf & Roy (via Roache's discussion of Richardson factors of safety,
# see docs/reviews/EXTERNAL_RESEARCH_20270101.md §1): when the observed order
# p deviates far from the theoretical order, the Richardson error estimate is
# not trustworthy and the conservative safety factor Fs=3 must replace the
# 3-grid Fs=1.25 (~95% coverage).  Applied as max(fs_multi, 3.0) so a caller
# requesting an even more conservative factor is never loosened.
FS_ORDER_OUT_OF_BAND = 3.0


def _order_result(
    *,
    type: str,
    monotonic: bool | None,
    p: float | None,
    p_status: str,
    rho: float | None = None,
    iterations: int | None = None,
) -> dict[str, Any]:
    """Return a uniform classify_and_order record (all keys always present)."""
    return {
        "type": type,
        "monotonic": monotonic,
        "p": p,
        "p_status": p_status,
        "rho": rho,
        "iterations": iterations,
    }


def _finite(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    return number if math.isfinite(number) else None


def effective_refinement_ratio(n_coarse: Any, n_fine: Any, dimension: int = 3) -> float | None:
    """r_eff = (N_fine / N_coarse)^(1/d), using mesh_elements (not nodes)."""
    coarse = _finite(n_coarse)
    fine = _finite(n_fine)
    if coarse is None or fine is None or coarse <= 0.0 or fine <= 0.0:
        return None
    if isinstance(dimension, bool) or not isinstance(dimension, int) or dimension <= 0:
        raise ValueError(f"dimension 必须是正整数，实际 {dimension!r}")
    ratio = (fine / coarse) ** (1.0 / dimension)
    return ratio if math.isfinite(ratio) else None


def classify_and_order(
    phi1: float,
    phi2: float,
    phi3: float,
    r21: float,
    r32: float,
    *,
    max_iter: int = 100,
    tol: float = 1e-10,
) -> dict[str, Any]:
    """Classify convergence type and solve observed order p.

    Index convention follows Celik: 1 = fine, 2 = medium, 3 = coarse.
    """
    vals = [float(phi1), float(phi2), float(phi3)]
    if not all(math.isfinite(v) for v in vals) or not all(
        math.isfinite(float(r)) and float(r) > 1.0 for r in (r21, r32)
    ):
        return _order_result(
            type="invalid_input", monotonic=None, p=None, p_status="invalid_input"
        )
    eps21 = phi2 - phi1
    eps32 = phi3 - phi2
    scale = max(abs(phi1), abs(phi2), abs(phi3), 1e-300)
    if abs(eps21) <= EPS_ZERO_REL * scale and abs(eps32) <= EPS_ZERO_REL * scale:
        return _order_result(
            type="zero_change", monotonic=True, p=None, p_status="zero_change"
        )
    if abs(eps21) <= EPS_ZERO_REL * scale:
        return _order_result(
            type="non_asymptotic", monotonic=None, p=None, p_status="eps21_zero"
        )
    rho = eps32 / eps21
    if not math.isfinite(rho) or abs(rho) <= RHO_TOL or abs(abs(rho) - 1.0) <= RHO_TOL:
        return _order_result(
            type="non_asymptotic",
            monotonic=None,
            p=None,
            p_status="rho_degenerate",
            rho=rho if math.isfinite(rho) else None,
        )
    if rho > 1.0:
        ctype, s, mono = "monotonic_convergence", 1.0, True
    elif rho > 0.0:
        return _order_result(
            type="monotonic_divergence",
            monotonic=False,
            p=math.log(rho) / math.log(r21),
            p_status="negative",
            rho=rho,
        )
    elif rho < -1.0:
        ctype, s, mono = "oscillatory_convergence", -1.0, False
    else:
        return _order_result(
            type="oscillatory_divergence",
            monotonic=False,
            p=None,
            p_status="oscillatory_divergence",
            rho=rho,
        )

    p = math.log(rho) / math.log(r21) if s > 0 else 2.0
    if not math.isfinite(p):
        return _order_result(
            type=ctype,
            monotonic=mono,
            p=None,
            p_status="iteration_failed",
            rho=rho,
        )
    for iteration in range(1, max_iter + 1):
        try:
            numerator = r21 ** p - s
            denominator = r32 ** p - s
            if numerator <= 0.0 or denominator <= 0.0:
                return _order_result(
                    type=ctype,
                    monotonic=mono,
                    p=None,
                    p_status="iteration_failed",
                    rho=rho,
                    iterations=iteration,
                )
            q = math.log(numerator / denominator)
            p_new = (math.log(abs(rho)) + q) / math.log(r21)
        except (ValueError, OverflowError, ZeroDivisionError):
            return _order_result(
                type=ctype,
                monotonic=mono,
                p=None,
                p_status="iteration_failed",
                rho=rho,
                iterations=iteration,
            )
        if not math.isfinite(p_new) or p_new <= 0.0:
            return _order_result(
                type=ctype,
                monotonic=mono,
                p=None,
                p_status="iteration_failed",
                rho=rho,
                iterations=iteration,
            )
        if p_new > P_MAX:
            return _order_result(
                type=ctype,
                monotonic=mono,
                p=None,
                p_status="p_unbounded",
                rho=rho,
                iterations=iteration,
            )
        if abs(p_new - p) <= tol:
            return _order_result(
                type=ctype,
                monotonic=mono,
                p=p_new,
                p_status="observed",
                rho=rho,
                iterations=iteration,
            )
        p = p_new
    return _order_result(
        type=ctype,
        monotonic=mono,
        p=None,
        p_status="iteration_failed",
        rho=rho,
    )


def metric_role(name: str) -> str:
    """Heuristic role: primary | secondary | diagnostic (stress = diagnostic)."""
    lower = str(name).lower()
    if "stress" in lower:
        return "diagnostic"
    for token in (
        "displacement",
        "deformation",
        "frequency",
        "temperature",
        "reaction",
        "strain_energy",
        "heat_flow",
        "total_heat",
    ):
        if token in lower:
            return "primary"
    return "secondary"


def evaluate_metric_gci(
    values_coarse_to_fine: Sequence[Any],
    sizes_coarse_to_fine: Sequence[Any],
    n_elements_coarse_to_fine: Sequence[Any] | None = None,
    *,
    p_theory: float = 2.0,
    tolerance: float = 0.05,
    fs_multi: float = 1.25,
    fs_two: float = 3.0,
    min_r: float = 1.3,
    warn_r: float = 1.1,
    # asym_lo/asym_hi: Celik 2008 / ASME V&V 20 target the grid-convergence
    # AR (oscillation ratio) check at 0.95–1.05; this repo keeps a wider
    # 0.9–1.1 warn band (AR outside the band never allows verdict=pass).
    asym_lo: float = 0.9,
    asym_hi: float = 1.1,
    # p_band: Oberkampf & Roy prescribe Fs=3 once |p_observed - p_theory|
    # exceeds ~10% of p_theory; this repo uses the wider (0.5, 2.0) x p_theory
    # reasonable band and escalates Fs to 3.0 (FS_ORDER_OUT_OF_BAND) when the
    # observed order leaves it (verdict stays warn, never hard fail).
    p_band: tuple[float, float] = (0.5, 2.0),
    role: str = "secondary",
) -> dict[str, Any]:
    """Evaluate one QoI across coarse->fine levels (2 or >=3 levels).

    Zero/degenerate semantics (fixed by tests):
    - all-zero scale (``zero_scale``): ``fail`` in both 2-level and >=3-level
      branches (fail-closed; no meaningful scale exists);
    - identical nonzero levels (``zero_change``, >=3 levels): ``warn`` with
      ``gci_fine_pct=0.0`` (converged-or-invariant is not proven but not a
      scale failure);
    - ``crosses_zero`` / ``p_out_of_reasonable_band`` / ``normalization_fallback``
      stay soft reasons (``warn``) rather than hard fail: the verdict cannot be
      ``pass`` and ``reasons`` records why the GCI number is not trustworthy.
    - ``p_out_of_reasonable_band`` additionally escalates the safety factor to
      ``FS_ORDER_OUT_OF_BAND`` (3.0, Oberkampf & Roy recipe) via
      ``max(fs_multi, 3.0)``; the record carries ``fs_escalated=True`` —
      meaning the GCI numbers already embed the conservative factor (also
      True when the caller requested an even higher factor) — and the GCI is
      computed with the escalated factor so a misleading order never
      yields an underestimated GCI.  The verdict gate itself is unchanged
      (warn, not fail) — the escalation only widens the reported uncertainty.
    """
    values = [_finite(v) for v in values_coarse_to_fine]
    sizes = [_finite(v) for v in sizes_coarse_to_fine]
    if len(values) < 2 or len(sizes) != len(values):
        return {"role": role, "verdict": "unknown", "reasons": ["insufficient_levels"], "metric_role": role}
    if any(v is None for v in values) or any(s is None or s <= 0.0 for s in sizes):
        return {"role": role, "verdict": "unknown", "reasons": ["non_finite_input"], "metric_role": role}
    vals = [float(v) for v in values]
    sz = [float(s) for s in sizes]

    ne_input = None
    if n_elements_coarse_to_fine is not None and len(n_elements_coarse_to_fine) == len(vals):
        parsed_ne = [_finite(v) for v in n_elements_coarse_to_fine]
        if all(v is not None and v > 0.0 for v in parsed_ne) and all(
            parsed_ne[i] < parsed_ne[i + 1] for i in range(len(parsed_ne) - 1)
        ):
            ne_input = [int(v) for v in parsed_ne]  # type: ignore[arg-type]

    if len(vals) >= 3:
        v3 = vals[-3:]
        s3 = sz[-3:]
        ne3 = ne_input[-3:] if ne_input is not None else None
        phi1, phi2, phi3 = v3[2], v3[1], v3[0]
        h1, h2, h3 = s3[2], s3[1], s3[0]
        r21_nom = h2 / h1
        r32_nom = h3 / h2
        if ne3 is not None:
            r21 = effective_refinement_ratio(ne3[1], ne3[2]) or 0.0
            r32 = effective_refinement_ratio(ne3[0], ne3[1]) or 0.0
            r_source = "elements"
        else:
            r21, r32 = r21_nom, r32_nom
            r_source = "nominal"
        scale = max(abs(phi1), abs(phi2), abs(phi3), 1e-300)
        reasons: list[str] = []
        crosses_zero = bool(min(v3) < 0.0 < max(v3))
        if crosses_zero:
            # P2-3: relative error is not reliable across a sign change; keep
            # as a warn-level reason (crosses_zero=True), never pass.
            reasons.append("crosses_zero")
        if scale <= 1e-300:
            return {"role": role, "metric_role": role, "verdict": "fail", "reasons": ["zero_scale"]}
        if abs(phi1) > 1e-8 * scale:
            normalizer, denom = "fine", abs(phi1)
        else:
            # P2-4: fine value is numerically ~0; normalizing by scale may
            # underestimate e_a.  Keep the computation for auditability but
            # force a non-pass warn reason (never silently pass).
            normalizer, denom = "scale", scale
            reasons.append("normalization_fallback")
        if denom <= 1e-300:
            return {"role": role, "metric_role": role, "verdict": "fail", "reasons": ["zero_scale"]}

        order = classify_and_order(phi1, phi2, phi3, r21, r32)
        eps21 = phi2 - phi1
        eps32 = phi3 - phi2
        base = {
            "role": role,
            "metric_role": role,
            "sizes_mm_coarse_to_fine": list(sz),
            "qoi_values_coarse_to_fine": list(vals),
            "n_elements_coarse_to_fine": ne_input,
            "r21_nominal": r21_nom,
            "r32_nominal": r32_nom,
            "r21_effective": r21,
            "r32_effective": r32,
            "r_source": r_source,
            "eps21": eps21,
            "eps32": eps32,
            "rho": order.get("rho"),
            "convergence_type": order.get("type"),
            "monotonic": order.get("monotonic"),
            "observed_order_p": order.get("p"),
            "p_status": order.get("p_status"),
            "p_source": "observed" if order.get("p_status") == "observed" else order.get("p_status"),
            "p_theory": float(p_theory),
            "normalizer": normalizer,
            "crosses_zero": crosses_zero,
        }
        if order.get("type") == "zero_change":
            reasons.append("zero_change")
            base.update(
                {
                    "monotonic": True,
                    "observed_order_p": None,
                    "gci_fine_pct": 0.0,
                    "gci_mid_pct": None,
                    "asymptotic_ratio": None,
                    "extrapolated_value": phi1,
                    "verdict": "warn",
                    "reasons": reasons,
                }
            )
            return base
        if order.get("p_status") != "observed":
            reasons.append(str(order.get("p_status") or order.get("type") or "not_converging"))
            if r21 < warn_r or r32 < warn_r:
                reasons.append("refinement_ratio_too_small")
            base.update(
                {
                    "observed_order_p": order.get("p"),
                    "p_in_expected_band": False,
                    "fs": fs_multi,
                    "gci_fine_pct": None,
                    "gci_mid_pct": None,
                    "asymptotic_ratio": None,
                    "extrapolated_value": None,
                    "verdict": "fail",
                    "reasons": reasons,
                }
            )
            return base
        p = float(order["p"])
        p_in_band = bool(p_band[0] * p_theory <= p <= p_band[1] * p_theory)
        fs_used = float(fs_multi)
        fs_escalated = False
        if not p_in_band:
            # P2-3: out-of-band p is a warning (not hard fail by policy); the
            # record carries p_in_expected_band=False and never reaches pass.
            reasons.append("p_out_of_reasonable_band")
            # Oberkampf & Roy recipe (research review §1): an observed order
            # far from p_theory makes the Richardson estimate unreliable, so
            # the conservative Fs=3 must be used instead of Fs=1.25.  max()
            # keeps any caller-requested more conservative factor.
            fs_used = max(float(fs_multi), FS_ORDER_OUT_OF_BAND)
            # True whenever the out-of-band rule kept the applied factor at or
            # above FS_ORDER_OUT_OF_BAND: the recorded GCI numbers already
            # embed the conservative factor, so downstream consumers (e.g.
            # convergence._select_multilevel_fs) must never amplify again —
            # recomputing with 3.0 could only LOWER a more conservative value.
            fs_escalated = fs_used >= FS_ORDER_OUT_OF_BAND
        if r21 < warn_r or r32 < warn_r:
            reasons.append("refinement_ratio_too_small")
        elif r21 < min_r or r32 < min_r:
            reasons.append("refinement_ratio_between_1.1_and_1.3")
        try:
            rp21 = r21 ** p
            rp32 = r32 ** p
            denom21 = rp21 - 1.0
            denom32 = rp32 - 1.0
            if denom21 <= 0.0 or denom32 <= 0.0 or not math.isfinite(denom21) or not math.isfinite(denom32):
                raise ValueError("bad refinement denominator")
            e_a21 = abs(eps21) / denom
            norm32 = abs(phi2) if abs(phi2) > 1e-8 * scale else scale
            e_a32 = abs(eps32) / norm32 if norm32 > 0.0 else float("inf")
            gci_fine_pct = fs_used * e_a21 / denom21 * 100.0
            gci_mid_pct = fs_used * e_a32 / denom32 * 100.0
            extrapolated = (rp21 * phi1 - phi2) / denom21
            asymptotic_ratio = (
                gci_mid_pct / (rp21 * gci_fine_pct)
                if gci_fine_pct > 0.0 and math.isfinite(gci_fine_pct)
                else None
            )
        except (ValueError, OverflowError, ZeroDivisionError):
            reasons.append("gci_invalid")
            base.update(
                {
                    "observed_order_p": p,
                    "p_in_expected_band": p_in_band,
                    "fs": fs_used,
                    "fs_escalated": fs_escalated,
                    "gci_fine_pct": None,
                    "gci_mid_pct": None,
                    "asymptotic_ratio": None,
                    "extrapolated_value": None,
                    "verdict": "fail",
                    "reasons": reasons,
                }
            )
            return base
        if not all(math.isfinite(x) for x in (gci_fine_pct, gci_mid_pct, extrapolated)):
            reasons.append("non_finite_result")
            base.update(
                {
                    "observed_order_p": p,
                    "p_in_expected_band": p_in_band,
                    "fs": fs_used,
                    "fs_escalated": fs_escalated,
                    "gci_fine_pct": None,
                    "gci_mid_pct": None,
                    "asymptotic_ratio": None,
                    "extrapolated_value": None,
                    "verdict": "fail",
                    "reasons": reasons,
                }
            )
            return base
        in_asym = asymptotic_ratio is not None and asym_lo <= asymptotic_ratio <= asym_hi
        if not in_asym:
            reasons.append("asymptotic_ratio_out_of_band")
        if order.get("type") == "oscillatory_convergence":
            reasons.append("oscillatory_convergence")
        if gci_fine_pct > 100.0 * tolerance:
            reasons.append("gci_exceeds_tolerance")
        if order.get("type") not in ("monotonic_convergence", "oscillatory_convergence"):
            reasons.append("not_converging")
        fail_reasons = {
            "refinement_ratio_too_small",
            "gci_invalid",
            "non_finite_result",
            "gci_exceeds_tolerance",
            "not_converging",
            "zero_scale",
        }
        if any(item in fail_reasons for item in reasons):
            verdict = "fail"
        elif reasons:
            verdict = "warn"
        else:
            verdict = "pass"
        base.update(
            {
                "monotonic": order.get("monotonic"),
                "observed_order_p": p,
                "p_source": "observed",
                "p_in_expected_band": p_in_band,
                "fs": fs_used,
                "fs_escalated": fs_escalated,
                "gci_fine_pct": gci_fine_pct,
                "gci_mid_pct": gci_mid_pct,
                "asymptotic_ratio": asymptotic_ratio,
                "in_asymptotic_range": bool(in_asym),
                "extrapolated_value": extrapolated,
                "verdict": verdict,
                "reasons": reasons,
            }
        )
        return base

    # Two-level branch: p is assumed from theory, Fs = 3, never pass.
    phi1, phi2 = vals[1], vals[0]  # fine, coarse
    h1, h2 = sz[1], sz[0]
    r21_nom = h2 / h1
    if ne_input is not None:
        r21 = effective_refinement_ratio(ne_input[0], ne_input[1]) or 0.0
        r_source = "elements"
    else:
        r21, r_source = r21_nom, "nominal"
    reasons = []
    scale = max(abs(phi1), abs(phi2), 1e-300)
    crosses_zero = bool(min(phi1, phi2) < 0.0 < max(phi1, phi2))
    if crosses_zero:
        # Same warn-level contract as the >=3-level branch (P2-3).
        reasons.append("crosses_zero")
    if scale <= 1e-300:
        # P2-2: unified fail-closed zero-scale semantics with the >=3-level branch.
        return {"role": role, "metric_role": role, "verdict": "fail", "reasons": ["zero_scale"]}
    if abs(phi1) > 1e-8 * scale:
        normalizer, denom = "fine", abs(phi1)
    else:
        normalizer, denom = "scale", scale
        reasons.append("normalization_fallback")
    eps21 = phi2 - phi1
    p = float(p_theory)
    if r21 <= 0.0 or not math.isfinite(r21) or r21 <= 1.0:
        return {
            "role": role,
            "metric_role": role,
            "verdict": "fail",
            "reasons": reasons + ["refinement_ratio_too_small"],
            "r21_effective": r21,
        }
    try:
        gci_fine_pct = fs_two * (abs(eps21) / denom) / (r21 ** p - 1.0) * 100.0
        extrapolated = (r21 ** p * phi1 - phi2) / (r21 ** p - 1.0)
    except (ValueError, OverflowError, ZeroDivisionError):
        return {"role": role, "metric_role": role, "verdict": "fail", "reasons": reasons + ["gci_invalid"]}
    if not all(math.isfinite(x) for x in (gci_fine_pct, extrapolated)):
        return {"role": role, "metric_role": role, "verdict": "fail", "reasons": reasons + ["non_finite_result"]}
    if r21 < warn_r:
        reasons.append("refinement_ratio_too_small")
    elif r21 < min_r:
        reasons.append("refinement_ratio_between_1.1_and_1.3")
    if gci_fine_pct > 100.0 * tolerance:
        reasons.append("gci_exceeds_tolerance")
    if any(item in ("refinement_ratio_too_small", "gci_exceeds_tolerance") for item in reasons):
        verdict = "fail"
    else:
        reasons.append("two_level_assumed_order")
        verdict = "warn"
    return {
        "role": role,
        "metric_role": role,
        "sizes_mm_coarse_to_fine": list(sz),
        "qoi_values_coarse_to_fine": list(vals),
        "n_elements_coarse_to_fine": ne_input,
        "r21_nominal": r21_nom,
        "r21_effective": r21,
        "r_source": r_source,
        "eps21": eps21,
        "monotonic": None,
        "observed_order_p": p,
        "p_source": "assumed",
        "p_theory": float(p_theory),
        "p_in_expected_band": True,
        "fs": fs_two,
        "gci_fine_pct": gci_fine_pct,
        "gci_mid_pct": None,
        "asymptotic_ratio": None,
        "in_asymptotic_range": None,
        "extrapolated_value": extrapolated,
        "normalizer": normalizer,
        "crosses_zero": crosses_zero,
        "verdict": verdict,
        "reasons": reasons,
    }


_SEVERITY = {"pass": 0, "unknown": 1, "warn": 2, "fail": 3}


def summarize_gci(by_metric: Mapping[str, Mapping[str, Any]], *, qoi_metrics: Sequence[str] | None = None) -> dict[str, Any]:
    """Aggregate per-metric verdicts into a single grade (primary metrics govern).

    ``uncertainty_scope`` is always ``"discretization_only"``: GCI quantifies
    the discretization (solution verification) uncertainty only; model form,
    material property, load and other input uncertainties are explicitly out
    of scope (Celik 2008 / ASME V&V 20, research review §2).  GCI numbers in
    this module are solution-verification evidence, not V&V validation.
    """
    metrics = dict(by_metric)
    primary: list[str] = []
    secondary: list[str] = []
    diagnostic: list[str] = []
    explicit = list(qoi_metrics) if qoi_metrics else []
    for name in sorted(metrics):
        role = metrics[name].get("role") or metric_role(name)
        metrics[name] = dict(metrics[name], role=role, metric_role=role)
        if explicit:
            if name in explicit:
                primary.append(name)
            elif role == "diagnostic":
                diagnostic.append(name)
            else:
                secondary.append(name)
        elif role == "primary":
            primary.append(name)
        elif role == "diagnostic":
            diagnostic.append(name)
        else:
            secondary.append(name)

    if not metrics:
        return {
            "grade": "unknown",
            "gci_converged": None,
            "uncertainty_scope": "discretization_only",
            "primary_metrics": [],
            "secondary_metrics": [],
            "diagnostic_metrics": [],
            "worst_primary_metric": None,
            "max_gci_fine_pct": None,
            "observed_order_p": None,
            "gci_fine_pct": None,
            "gci_mid_pct": None,
            "asymptotic_ratio": None,
            "monotonic": None,
            "extrapolated_value": None,
            "counts": {"pass": 0, "warn": 0, "fail": 0, "unknown": 0},
            "reasons": ["no_metrics"],
        }
    if not primary:
        grade = "unknown"
        reasons = ["no_primary_qoi_metrics"]
        governing = None
    else:
        ordered = sorted(primary, key=lambda n: (-_SEVERITY.get(metrics[n].get("verdict", "unknown"), 1), n))
        governing = ordered[0]
        grade = metrics[governing].get("verdict", "unknown")
        reasons = list(metrics[governing].get("reasons") or [])
        for name in primary:
            if name != governing and metrics[name].get("verdict") in ("fail", "warn"):
                reasons.append(f"{name}: {metrics[name].get('verdict')}")
    counts = {"pass": 0, "warn": 0, "fail": 0, "unknown": 0}
    for rec in metrics.values():
        verdict = rec.get("verdict", "unknown")
        counts[verdict] = counts.get(verdict, 0) + 1
    ref = metrics.get(governing) if governing else None
    gci_values = [
        float(rec["gci_fine_pct"])
        for rec in metrics.values()
        if isinstance(rec.get("gci_fine_pct"), (int, float))
        and not isinstance(rec.get("gci_fine_pct"), bool)
        and math.isfinite(float(rec["gci_fine_pct"]))
    ]
    gci_converged = None if grade == "unknown" else (grade == "pass")
    return {
        "grade": grade,
        "gci_converged": gci_converged,
        "uncertainty_scope": "discretization_only",
        "primary_metrics": primary,
        "secondary_metrics": secondary,
        "diagnostic_metrics": diagnostic,
        "worst_primary_metric": governing,
        "max_gci_fine_pct": max(gci_values) if gci_values else None,
        "observed_order_p": ref.get("observed_order_p") if ref else None,
        "gci_fine_pct": ref.get("gci_fine_pct") if ref else None,
        "gci_mid_pct": ref.get("gci_mid_pct") if ref else None,
        "asymptotic_ratio": ref.get("asymptotic_ratio") if ref else None,
        "monotonic": ref.get("monotonic") if ref else None,
        "extrapolated_value": ref.get("extrapolated_value") if ref else None,
        "counts": counts,
        "reasons": reasons,
        "by_metric": metrics,
    }


__all__ = [
    "classify_and_order",
    "effective_refinement_ratio",
    "evaluate_metric_gci",
    "metric_role",
    "summarize_gci",
]
