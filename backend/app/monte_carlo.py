from __future__ import annotations

import math
import random
from typing import Any

from app.solver import ArcData, HubData, OrderData

_VOLATILITY_SIGMA = {
    "low": 0.25,
    "normal": 0.45,
    "storm": 0.72,
}


def _pct(sorted_vals: list[float], p: float) -> float:
    if not sorted_vals:
        return 0.0
    idx = min(len(sorted_vals) - 1, max(0, int((p / 100.0) * (len(sorted_vals) - 1))))
    return sorted_vals[idx]


def run_monte_carlo(
    assignments: list[dict[str, Any]],
    orders: list[OrderData],
    hub_map: dict[str, HubData],
    arc_map: dict[str, ArcData],
    sla_penalty_multiplier: float = 1.0,
    trials: int = 500,
    volatility: str = "normal",
    seed: int = 42,
) -> dict[str, Any]:
    """Run seeded right-skewed Monte Carlo delay shocks over a plan to measure tail risk & CVaR95.

    Disrupted/congested arcs and hubs experience higher shock variance than clear lanes.
    Uses integer cents throughout so cost distributions match the CP-SAT objective scale.
    """
    n = max(100, min(2000, int(trials)))
    vol_key = volatility if volatility in _VOLATILITY_SIGMA else "normal"
    sigma = _VOLATILITY_SIGMA[vol_key]
    rng = random.Random(seed)
    order_map = {o.id: o for o in orders}

    # Pre-index active assigned orders for fast inner loops.
    active_items: list[dict[str, Any]] = []
    deferred_cost_cents = 0
    deferred_breaches = 0
    for a in assignments:
        o = order_map.get(a["order_id"])
        if o is None:
            continue
        if a.get("status") == "deferred":
            deferred_cost_cents += int(a.get("total_cost_cents", 0))
            deferred_breaches += 1
            continue
        arc_ids = list(a.get("arc_ids") or [])
        hubs = list(a.get("hubs") or [])
        base_eta = int(a.get("eta_hours", 0))
        transport_cents = int(a.get("transport_cost_cents", 0))
        if transport_cents <= 0:
            transport_cents = max(0, int(a.get("total_cost_cents", 0)) - int(a.get("sla_penalty_cents", 0)))
        active_items.append({
            "order_id": o.id,
            "customer": o.customer,
            "priority": o.priority,
            "sla_deadline_hours": o.sla_deadline_hours,
            "late_penalty_per_hr_cents": int(round(o.late_penalty_per_hr_cents * sla_penalty_multiplier)),
            "base_eta": base_eta,
            "transport_cents": transport_cents,
            "arc_ids": arc_ids,
            "hubs": hubs,
            "breach_hits": 0,
            "total_late_hrs": 0.0,
            "max_late_hrs": 0.0,
        })

    # Identify disrupted arcs and congested hubs (higher right-tail variance).
    disrupted_arcs = {aid for aid, arc in arc_map.items() if arc.extra_delay_hours > 0 or not arc.active}
    congested_hubs = {hc for hc, h in hub_map.items() if h.congestion_delay_hours > 0}
    arc_ids_used = sorted({aid for item in active_items for aid in item["arc_ids"]})
    hubs_used = sorted({hc for item in active_items for hc in item["hubs"][:-1]})

    trial_costs: list[float] = []
    trial_breaches: list[int] = []
    zero_new_breach_trials = 0
    det_breaches = deferred_breaches + sum(1 for it in active_items if it["base_eta"] > it["sla_deadline_hours"])

    for _ in range(n):
        # Correlated network-wide weather shock factor.
        global_shock = max(0.0, rng.gauss(0.0, sigma * 0.4))
        arc_delay: dict[str, float] = {}
        for aid in arc_ids_used:
            arc = arc_map.get(aid)
            base_h = float(arc.transit_hours + arc.extra_delay_hours) if arc else 12.0
            amp = 1.65 if aid in disrupted_arcs else 0.75
            # Zero-mean-ish centered lognormal shifted to nonnegative right-tail delay hours.
            raw = rng.lognormvariate(0.0, sigma) - 1.0
            arc_delay[aid] = max(0.0, raw) * base_h * 0.14 * amp + global_shock * 2.5

        hub_delay: dict[str, float] = {}
        for hc in hubs_used:
            amp = 2.0 if hc in congested_hubs else 0.65
            raw = rng.lognormvariate(0.0, sigma * 0.9) - 1.0
            hub_delay[hc] = max(0.0, raw) * 3.0 * amp

        total_cost = float(deferred_cost_cents)
        breaches = deferred_breaches
        for it in active_items:
            shock_h = sum(arc_delay.get(aid, 0.0) for aid in it["arc_ids"]) + sum(
                hub_delay.get(hc, 0.0) for hc in it["hubs"][:-1]
            )
            eff_eta = it["base_eta"] + shock_h
            late_h = max(0.0, eff_eta - it["sla_deadline_hours"])
            sla_pen = late_h * it["late_penalty_per_hr_cents"]
            total_cost += it["transport_cents"] + sla_pen
            if late_h > 0.0:
                breaches += 1
                it["breach_hits"] += 1
                it["total_late_hrs"] += late_h
                if late_h > it["max_late_hrs"]:
                    it["max_late_hrs"] = late_h

        trial_costs.append(total_cost)
        trial_breaches.append(breaches)
        if breaches <= det_breaches:
            zero_new_breach_trials += 1

    trial_costs.sort()
    p50 = _pct(trial_costs, 50)
    p90 = _pct(trial_costs, 90)
    p95 = _pct(trial_costs, 95)
    p99 = _pct(trial_costs, 99)
    tail_idx = max(0, int(math.floor(0.95 * len(trial_costs))))
    tail_slice = trial_costs[tail_idx:]
    cvar95 = sum(tail_slice) / len(tail_slice) if tail_slice else p95
    mean_cost = sum(trial_costs) / len(trial_costs) if trial_costs else 0.0

    # Build 12 histogram bins for SVG visualization.
    lo = trial_costs[0] if trial_costs else 0.0
    hi = trial_costs[-1] if trial_costs else 1.0
    span = max(hi - lo, 100.0)
    bins = 12
    counts = [0] * bins
    for c in trial_costs:
        b = min(bins - 1, max(0, int(((c - lo) / span) * bins)))
        counts[b] += 1
    histogram = [
        {
            "min_cents": int(round(lo + (i / bins) * span)),
            "max_cents": int(round(lo + ((i + 1) / bins) * span)),
            "count": counts[i],
            "is_tail": (lo + ((i + 0.5) / bins) * span) >= p95,
        }
        for i in range(bins)
    ]

    top_risk = sorted(
        [
            {
                "order_id": it["order_id"],
                "customer": it["customer"],
                "priority": it["priority"],
                "breach_prob_pct": round((it["breach_hits"] / n) * 100.0, 1),
                "expected_late_hours": round(it["total_late_hrs"] / n, 1),
                "worst_late_hours": round(it["max_late_hrs"], 1),
                "tail_penalty_risk_cents": int(round(it["max_late_hrs"] * it["late_penalty_per_hr_cents"])),
            }
            for it in active_items
            if it["breach_hits"] > 0
        ],
        key=lambda r: (r["breach_prob_pct"], r["tail_penalty_risk_cents"]),
        reverse=True,
    )[:6]

    return {
        "trials": n,
        "volatility": vol_key,
        "seed": seed,
        "deterministic_breaches": det_breaches,
        "expected_breaches": round(sum(trial_breaches) / n, 2),
        "prob_no_new_breaches_pct": round((zero_new_breach_trials / n) * 100.0, 1),
        "mean_cost_cents": int(round(mean_cost)),
        "p50_cost_cents": int(round(p50)),
        "p90_cost_cents": int(round(p90)),
        "p95_cost_cents": int(round(p95)),
        "p99_cost_cents": int(round(p99)),
        "cvar95_cost_cents": int(round(cvar95)),
        "tail_spread_cents": int(round(max(0.0, cvar95 - p50))),
        "histogram": histogram,
        "top_risk_orders": top_risk,
    }
