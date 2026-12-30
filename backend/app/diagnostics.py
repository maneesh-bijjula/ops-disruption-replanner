from __future__ import annotations

from typing import Any

from app.solver import (
    ArcData,
    DisruptionData,
    HubData,
    OrderData,
    SolverWeights,
    VehicleData,
    solve_replan,
)


def compute_relaxation_diagnostics(
    hubs: list[HubData],
    arcs: list[ArcData],
    orders: list[OrderData],
    disruptions: list[DisruptionData],
    vehicles: list[VehicleData],
    weights: SolverWeights | None = None,
) -> dict[str, Any]:
    """Compute solver-backed counterfactual minimal-relaxation proposals.

    Instead of heuristic guesses or LLM text, each proposal modifies one concrete physical
    resource constraint (arc spot capacity, hub throughput, air lane toggle, or unit restoration)
    and re-solves CP-SAT to measure exact cost and SLA breach delta.
    """
    w = weights or SolverWeights()
    base = solve_replan(hubs, arcs, orders, disruptions, w, vehicles=vehicles)

    proposals: list[dict[str, Any]] = []

    def _evaluate(
        pid: str,
        category: str,
        action: str,
        detail: str,
        c_hubs: list[HubData] = hubs,
        c_arcs: list[ArcData] = arcs,
        c_dis: list[DisruptionData] = disruptions,
        c_veh: list[VehicleData] = vehicles,
        c_w: SolverWeights = w,
    ) -> None:
        cand = solve_replan(c_hubs, c_arcs, orders, c_dis, c_w, vehicles=c_veh)
        cost_saved = base.optimal_cost_cents - cand.optimal_cost_cents
        breaches_saved = base.sla_breaches_optimal - cand.sla_breaches_optimal
        dropped_saved = base.orders_dropped - cand.orders_dropped
        proposals.append({
            "id": pid,
            "category": category,
            "action": action,
            "detail": detail,
            "new_status": cand.solver_status,
            "cost_saved_cents": cost_saved,
            "breaches_avoided": breaches_saved,
            "deferred_avoided": dropped_saved,
            "solve_time_ms": cand.solve_time_ms,
        })

    # 1. Expand top 2 binding ground arcs with +20 units spot capacity.
    binding_arcs = [b["resource"].removeprefix("arc:") for b in base.binding_constraints if b["resource"].startswith("arc:")][:2]
    for aid in binding_arcs:
        mod_arcs = [
            ArcData(
                a.id, a.origin, a.dest, a.mode, a.carrier, a.transit_hours, a.cost_usd_cents,
                a.capacity_units + (20 if a.id == aid else 0), a.active, a.extra_delay_hours,
            )
            for a in arcs
        ]
        _evaluate(
            f"spot-{aid}",
            "capacity",
            f"Add +20u spot capacity on {aid}",
            "Re-solves CP-SAT with temporary linehaul surge allocation on a binding corridor.",
            c_arcs=mod_arcs,
        )

    # 2. Relieve congested hubs by clearing 50% of active congestion delay.
    congested = sorted({d.affected_hub for d in disruptions if d.active and not d.prompt_injection_flagged and d.affected_hub and d.delay_hours > 0})[:2]
    for hc in congested:
        mod_dis = [
            DisruptionData(
                d.id, d.kind, d.affected_hub, d.affected_arc_id, d.affected_vehicle_id,
                d.delay_hours // 2 if d.affected_hub == hc else d.delay_hours,
                min(100, d.capacity_pct_remaining + 25) if d.affected_hub == hc else d.capacity_pct_remaining,
                d.active, d.prompt_injection_flagged,
            )
            for d in disruptions
        ]
        _evaluate(
            f"hub-{hc}",
            "hub_relief",
            f"Deploy surge dock crew at {hc} (−50% delay, +25% cap)",
            "Models temporary yard/gate labor relief reducing hub dwell and restoring dock throughput.",
            c_dis=mod_dis,
        )

    # 3. Reopen closed corridor(s) via emergency detour / bridge bypass.
    closed = [d for d in disruptions if d.active and not d.prompt_injection_flagged and d.kind == "ROAD_CLOSURE" and d.affected_arc_id][:1]
    for cd in closed:
        mod_dis = [d for d in disruptions if d.id != cd.id]
        _evaluate(
            f"reopen-{cd.affected_arc_id}",
            "corridor_restore",
            f"Reopen emergency bypass on {cd.affected_arc_id}",
            "Upper-bound shadow value of restoring the closed primary corridor.",
            c_dis=mod_dis,
        )

    # 4. If air expedites were disabled, show exact value of re-enabling them.
    if not w.allow_expedited_air:
        mod_w = SolverWeights(
            sla_penalty_multiplier=w.sla_penalty_multiplier,
            expedite_cost_multiplier=w.expedite_cost_multiplier,
            churn_penalty_cents=w.churn_penalty_cents,
            allow_expedited_air=True,
            time_limit_seconds=3.0,
        )
        _evaluate(
            "enable-air",
            "mode_unlock",
            "Enable expedited air backup lanes",
            "Unlocks high-speed air capacity for time-critical and cold-chain freight.",
            c_w=mod_w,
        )

    # 5. If any carrier outage took a vehicle offline, measure restoring a backup unit.
    outages = [d for d in disruptions if d.active and not d.prompt_injection_flagged and d.kind == "CARRIER_OUTAGE"][:1]
    for od in outages:
        mod_dis = [d for d in disruptions if d.id != od.id]
        label = od.affected_vehicle_id or od.affected_arc_id or od.affected_hub
        _evaluate(
            f"restore-{label}",
            "fleet_backup",
            f"Dispatch backup unit for outage ({label})",
            "Restores vehicle/carrier availability removed by the active CARRIER_OUTAGE alert.",
            c_dis=mod_dis,
        )

    proposals.sort(key=lambda p: (p["deferred_avoided"], p["breaches_avoided"], p["cost_saved_cents"]), reverse=True)
    return {
        "base_status": base.solver_status,
        "base_cost_cents": base.optimal_cost_cents,
        "base_breaches": base.sla_breaches_optimal,
        "base_deferred": base.orders_dropped,
        "binding_count": len(base.binding_constraints),
        "proposals": proposals,
    }


def replay_rolling_horizon_waves(
    hubs: list[HubData],
    arcs: list[ArcData],
    orders: list[OrderData],
    vehicles: list[VehicleData],
) -> dict[str, Any]:
    """Non-destructive 3-wave rolling-horizon disruption cascade simulation.

    Each wave applies new compounding disruptions, solves CP-SAT with churn penalties
    against the previous wave's committed routes, and commits those routes into Wave N+1.
    """
    waves_spec = [
        {
            "wave": 1,
            "t_label": "T+0h",
            "event": "Port of LAX gate backlog (+14h, 55% throughput)",
            "disruptions": [
                DisruptionData("W1-PORT", "PORT_DELAY", "LAX", "", "", 14, 55, True, False),
            ],
        },
        {
            "wave": 2,
            "t_label": "T+4h",
            "event": "I-10 flash flood closes LAX→DFW corridor",
            "disruptions": [
                DisruptionData("W1-PORT", "PORT_DELAY", "LAX", "", "", 14, 55, True, False),
                DisruptionData("W2-ROAD", "ROAD_CLOSURE", "LAX", "G-LAX-DFW", "", 0, 0, True, False),
            ],
        },
        {
            "wave": 3,
            "t_label": "T+8h",
            "event": "Reefer unit V-05 offline on DEN→ORD (+12h)",
            "disruptions": [
                DisruptionData("W1-PORT", "PORT_DELAY", "LAX", "", "", 14, 55, True, False),
                DisruptionData("W2-ROAD", "ROAD_CLOSURE", "LAX", "G-LAX-DFW", "", 0, 0, True, False),
                DisruptionData("W3-UNIT", "CARRIER_OUTAGE", "DEN", "G-DEN-ORD", "V-05", 12, 50, True, False),
            ],
        },
    ]

    # Copy orders so replay never mutates live DB rows or caller state.
    rolling_orders = [
        OrderData(
            o.id, o.customer, o.origin, o.dest, o.units, o.priority, o.revenue_cents,
            o.sla_deadline_hours, o.late_penalty_per_hr_cents, o.cold_chain, list(o.assigned_arc_ids),
        )
        for o in orders
    ]
    by_id = {o.id: o for o in rolling_orders}
    results: list[dict[str, Any]] = []
    cumulative_churn = 0

    for spec in waves_spec:
        res = solve_replan(
            hubs,
            arcs,
            rolling_orders,
            spec["disruptions"],
            SolverWeights(churn_penalty_cents=18000, allow_expedited_air=True, time_limit_seconds=3.0),
            vehicles=vehicles,
        )
        cumulative_churn += res.orders_rerouted
        # Advance committed route state into the next wave.
        for a in res.assignments:
            if a["status"] != "deferred" and a["order_id"] in by_id:
                by_id[a["order_id"]].assigned_arc_ids = list(a["arc_ids"])
        results.append({
            "wave": spec["wave"],
            "t_label": spec["t_label"],
            "event": spec["event"],
            "solver_status": res.solver_status,
            "solve_time_ms": res.solve_time_ms,
            "optimal_cost_cents": res.optimal_cost_cents,
            "savings_vs_greedy_cents": res.savings_vs_greedy_cents,
            "sla_breaches": res.sla_breaches_optimal,
            "orders_rerouted": res.orders_rerouted,
            "orders_dropped": res.orders_dropped,
            "cumulative_churn": cumulative_churn,
        })

    return {
        "wave_count": len(results),
        "total_cumulative_churn": cumulative_churn,
        "final_cost_cents": results[-1]["optimal_cost_cents"] if results else 0,
        "final_breaches": results[-1]["sla_breaches"] if results else 0,
        "waves": results,
    }
