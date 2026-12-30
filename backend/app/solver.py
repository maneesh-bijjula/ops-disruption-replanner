from __future__ import annotations

import json
import math
import time
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any

from ortools.sat.python import cp_model


@dataclass
class HubData:
    code: str
    throughput_capacity: int
    congestion_delay_hours: int = 0


@dataclass
class ArcData:
    id: str
    origin: str
    dest: str
    mode: str  # ground | air
    carrier: str
    transit_hours: int
    cost_usd_cents: int
    capacity_units: int
    active: bool = True
    extra_delay_hours: int = 0


@dataclass
class OrderData:
    id: str
    customer: str
    origin: str
    dest: str
    units: int
    priority: str  # CRITICAL | HIGH | STANDARD
    revenue_cents: int
    sla_deadline_hours: int
    late_penalty_per_hr_cents: int
    cold_chain: bool
    assigned_arc_ids: list[str] = field(default_factory=list)


@dataclass
class VehicleData:
    id: str
    carrier: str
    home_hub: str
    mode: str  # ground | air
    capacity_units: int
    max_shift_hours: int = 48
    available: bool = True
    reefer: bool = False


@dataclass
class DisruptionData:
    id: str
    kind: str
    affected_hub: str
    affected_arc_id: str
    affected_vehicle_id: str
    delay_hours: int
    capacity_pct_remaining: int
    active: bool
    prompt_injection_flagged: bool = False


@dataclass
class SolverWeights:
    sla_penalty_multiplier: float = 1.0
    expedite_cost_multiplier: float = 1.0
    churn_penalty_cents: int = 18000  # $180 penalty to avoid unnecessary reroutes
    allow_expedited_air: bool = True
    time_limit_seconds: float = 5.0


@dataclass
class CandidateRoute:
    order_id: str
    hubs: list[str]
    arc_ids: list[str]
    mode: str  # ground | air | mixed
    eta_hours: int
    transport_cost_cents: int
    late_hours: int
    sla_penalty_cents: int
    churn_cents: int
    total_cost_cents: int


@dataclass
class SolveResult:
    solver_status: str
    solve_time_ms: float
    optimality_gap_pct: float
    baseline_cost_cents: int
    greedy_cost_cents: int
    optimal_cost_cents: int
    savings_vs_baseline_cents: int
    savings_vs_greedy_cents: int
    sla_breaches_baseline: int
    sla_breaches_greedy: int
    sla_breaches_optimal: int
    orders_rerouted: int
    orders_dropped: int
    assignments: list[dict[str, Any]]
    binding_constraints: list[dict[str, Any]]
    effective_arcs: dict[str, dict[str, Any]]


_PRIORITY_DROP_MULTIPLIER = {"CRITICAL": 3.5, "HIGH": 2.2, "STANDARD": 1.6}


def apply_disruptions(
    hubs: list[HubData],
    arcs: list[ArcData],
    disruptions: list[DisruptionData],
    vehicles: list[VehicleData] | None = None,
) -> tuple[dict[str, HubData], dict[str, ArcData]]:
    hub_map = {
        h.code: HubData(h.code, h.throughput_capacity, h.congestion_delay_hours)
        for h in hubs
    }
    arc_map = {
        a.id: ArcData(
            a.id, a.origin, a.dest, a.mode, a.carrier,
            a.transit_hours, a.cost_usd_cents, a.capacity_units, a.active, a.extra_delay_hours,
        )
        for a in arcs
    }
    veh_map = {v.id: v for v in vehicles} if vehicles else {}
    for d in disruptions:
        # Never apply quarantined prompt-injection events automatically to solver constraints.
        if not d.active or d.prompt_injection_flagged:
            continue
        if d.kind == "ROAD_CLOSURE" and d.affected_arc_id in arc_map:
            arc_map[d.affected_arc_id].active = False
            arc_map[d.affected_arc_id].capacity_units = 0
        elif d.kind == "CAPACITY_DROP":
            factor = max(0, min(100, d.capacity_pct_remaining)) / 100.0
            if d.affected_arc_id in arc_map:
                arc_map[d.affected_arc_id].capacity_units = int(math.floor(arc_map[d.affected_arc_id].capacity_units * factor))
            elif d.affected_hub in hub_map:
                hub_map[d.affected_hub].throughput_capacity = int(math.floor(hub_map[d.affected_hub].throughput_capacity * factor))
        elif d.kind in {"PORT_DELAY", "HUB_CONGESTION"} and d.affected_hub in hub_map:
            hub_map[d.affected_hub].congestion_delay_hours += d.delay_hours
            if d.capacity_pct_remaining < 100:
                factor = max(0, min(100, d.capacity_pct_remaining)) / 100.0
                hub_map[d.affected_hub].throughput_capacity = int(math.floor(hub_map[d.affected_hub].throughput_capacity * factor))
        elif d.kind == "CARRIER_OUTAGE":
            # Take referenced vehicle offline in-place for the solver call.
            if d.affected_vehicle_id and d.affected_vehicle_id in veh_map:
                veh_map[d.affected_vehicle_id].available = False
            if d.affected_arc_id in arc_map:
                arc_map[d.affected_arc_id].extra_delay_hours += max(8, d.delay_hours)
                arc_map[d.affected_arc_id].capacity_units = int(arc_map[d.affected_arc_id].capacity_units * 0.5)
            elif d.affected_hub in hub_map:
                hub_map[d.affected_hub].congestion_delay_hours += max(6, d.delay_hours)
                hub_map[d.affected_hub].throughput_capacity = max(10, int(hub_map[d.affected_hub].throughput_capacity * 0.7))
    return hub_map, arc_map


def _enumerate_paths(
    origin: str,
    dest: str,
    adj: dict[str, list[ArcData]],
    allow_air: bool,
    max_hops: int = 3,
    limit: int = 12,
) -> list[tuple[list[str], list[ArcData]]]:
    raw: list[tuple[list[str], list[ArcData]]] = []

    def dfs(node: str, visited: set[str], hub_path: list[str], arc_path: list[ArcData]) -> None:
        if node == dest:
            raw.append((hub_path[:], arc_path[:]))
            return
        if len(arc_path) >= max_hops:
            return
        for arc in adj.get(node, []):
            if not arc.active or arc.capacity_units <= 0:
                continue
            if not allow_air and arc.mode == "air":
                continue
            if arc.dest in visited:
                continue
            visited.add(arc.dest)
            hub_path.append(arc.dest)
            arc_path.append(arc)
            dfs(arc.dest, visited, hub_path, arc_path)
            arc_path.pop()
            hub_path.pop()
            visited.remove(arc.dest)

    dfs(origin, {origin}, [origin], [])
    # Keep diverse lowest-ETA and lowest-cost paths so CP-SAT sees ground detours and air expedites.
    raw.sort(key=lambda item: (sum(a.transit_hours + a.extra_delay_hours for a in item[1]), sum(a.cost_usd_cents for a in item[1])))
    fast = raw[: limit // 2 + 2]
    raw.sort(key=lambda item: (sum(a.cost_usd_cents for a in item[1]), sum(a.transit_hours + a.extra_delay_hours for a in item[1])))
    seen: set[tuple[str, ...]] = set()
    out: list[tuple[list[str], list[ArcData]]] = []
    for item in fast + raw[:limit]:
        key = tuple(a.id for a in item[1])
        if key not in seen:
            seen.add(key)
            out.append(item)
        if len(out) >= limit:
            break
    return out


def _score_route(
    order: OrderData,
    hub_path: list[str],
    arc_list: list[ArcData],
    hub_map: dict[str, HubData],
    weights: SolverWeights,
) -> CandidateRoute:
    eta = sum(a.transit_hours + a.extra_delay_hours for a in arc_list)
    # Include hub congestion delay at origin and intermediate transfer hubs.
    for code in hub_path[:-1]:
        if code in hub_map:
            eta += hub_map[code].congestion_delay_hours
    has_air = any(a.mode == "air" for a in arc_list)
    all_air = all(a.mode == "air" for a in arc_list)
    mode = "air" if all_air else ("mixed" if has_air else "ground")

    transport = 0
    for a in arc_list:
        unit_mult = weights.expedite_cost_multiplier if a.mode == "air" else 1.0
        # Cost scales linearly with order volume normalized per 10-unit pallet.
        transport += int(round(a.cost_usd_cents * (max(1, order.units) / 10.0) * unit_mult))

    late = max(0, eta - order.sla_deadline_hours)
    sla_pen = int(round(late * order.late_penalty_per_hr_cents * weights.sla_penalty_multiplier))
    arc_ids = [a.id for a in arc_list]
    changed = bool(order.assigned_arc_ids) and arc_ids != order.assigned_arc_ids
    churn = weights.churn_penalty_cents if changed else 0
    return CandidateRoute(
        order_id=order.id,
        hubs=hub_path,
        arc_ids=arc_ids,
        mode=mode,
        eta_hours=eta,
        transport_cost_cents=transport,
        late_hours=late,
        sla_penalty_cents=sla_pen,
        churn_cents=churn,
        total_cost_cents=transport + sla_pen + churn,
    )


def _evaluate_baseline(
    orders: list[OrderData],
    hub_map: dict[str, HubData],
    arc_map: dict[str, ArcData],
    weights: SolverWeights,
) -> tuple[int, int]:
    total = 0
    breaches = 0
    for o in orders:
        drop_pen = int(round(o.revenue_cents * _PRIORITY_DROP_MULTIPLIER.get(o.priority, 1.8)))
        if not o.assigned_arc_ids:
            total += drop_pen
            breaches += 1
            continue
        broken = any((aid not in arc_map) or (not arc_map[aid].active) or arc_map[aid].capacity_units <= 0 for aid in o.assigned_arc_ids)
        if broken:
            total += drop_pen
            breaches += 1
            continue
        arc_objs = [arc_map[aid] for aid in o.assigned_arc_ids]
        hub_path = [arc_objs[0].origin] + [a.dest for a in arc_objs]
        sc = _score_route(o, hub_path, arc_objs, hub_map, weights)
        total += sc.transport_cost_cents + sc.sla_penalty_cents
        if sc.late_hours > 0:
            breaches += 1
    return total, breaches


def _evaluate_greedy(
    orders: list[OrderData],
    candidates: dict[str, list[CandidateRoute]],
    hub_map: dict[str, HubData],
    arc_map: dict[str, ArcData],
    weights: SolverWeights,
) -> tuple[int, int]:
    """Fast myopic EDF heuristic: allocates orders sequentially without global contention lookahead."""
    prio_rank = {"CRITICAL": 0, "HIGH": 1, "STANDARD": 2}
    ordered = sorted(orders, key=lambda o: (prio_rank.get(o.priority, 3), o.sla_deadline_hours, -o.units))
    rem_arc = {aid: a.capacity_units for aid, a in arc_map.items()}
    rem_hub = {h: hd.throughput_capacity for h, hd in hub_map.items()}
    total = 0
    breaches = 0

    for o in ordered:
        chosen: CandidateRoute | None = None
        for r in sorted(candidates.get(o.id, []), key=lambda c: c.total_cost_cents):
            if all(rem_arc.get(aid, 0) >= o.units for aid in r.arc_ids) and all(
                rem_hub.get(hc, 0) >= o.units for hc in r.hubs[1:-1]
            ):
                chosen = r
                break
        if chosen is None:
            drop_pen = int(round(o.revenue_cents * _PRIORITY_DROP_MULTIPLIER.get(o.priority, 1.8) * weights.sla_penalty_multiplier))
            total += drop_pen
            breaches += 1
        else:
            for aid in chosen.arc_ids:
                rem_arc[aid] -= o.units
            for hc in chosen.hubs[1:-1]:
                rem_hub[hc] -= o.units
            total += chosen.total_cost_cents
            if chosen.late_hours > 0:
                breaches += 1
    return total, breaches


def solve_replan(
    hubs: list[HubData],
    arcs: list[ArcData],
    orders: list[OrderData],
    disruptions: list[DisruptionData],
    weights: SolverWeights | None = None,
    vehicles: list[VehicleData] | None = None,
) -> SolveResult:
    """Solve global multi-commodity disruption replanning via Google OR-Tools CP-SAT."""
    w = weights or SolverWeights()
    t0 = time.perf_counter()
    # Copy vehicles so outage disabling never mutates caller objects.
    veh_list = [
        VehicleData(v.id, v.carrier, v.home_hub, v.mode, v.capacity_units, v.max_shift_hours, v.available, v.reefer)
        for v in (vehicles or [])
    ]
    hub_map, arc_map = apply_disruptions(hubs, arcs, disruptions, veh_list)

    # Index active vehicles for reefer compatibility and deterministic assignment reporting.
    active_vehicles = [v for v in veh_list if v.available]

    def _pick_vehicle(origin: str, mode: str, cold_chain: bool, used_cap: dict[str, int], units: int) -> str:
        eff_mode = "air" if mode == "air" else "ground"
        ranked = sorted(
            active_vehicles,
            key=lambda v: (
                0 if v.home_hub == origin else 1,
                0 if v.mode == eff_mode else 1,
                0 if (not cold_chain or v.reefer or v.mode == "air") else 1,
                used_cap.get(v.id, 0),
                v.id,
            ),
        )
        for v in ranked:
            if cold_chain and not (v.reefer or v.mode == "air"):
                continue
            if used_cap.get(v.id, 0) + units <= v.capacity_units * 2:
                used_cap[v.id] = used_cap.get(v.id, 0) + units
                return v.id
        return ranked[0].id if ranked else ""

    adj: dict[str, list[ArcData]] = defaultdict(list)
    for a in arc_map.values():
        if a.active and a.capacity_units > 0:
            adj[a.origin].append(a)

    baseline_cost, baseline_breaches = _evaluate_baseline(orders, hub_map, arc_map, w)

    candidates: dict[str, list[CandidateRoute]] = {}
    for o in orders:
        paths = _enumerate_paths(o.origin, o.dest, adj, allow_air=w.allow_expedited_air)
        scored = [_score_route(o, hp, al, hub_map, w) for hp, al in paths]
        candidates[o.id] = scored

    greedy_cost, greedy_breaches = _evaluate_greedy(orders, candidates, hub_map, arc_map, w)

    model = cp_model.CpModel()
    x_vars: dict[tuple[str, int], cp_model.IntVar] = {}
    drop_vars: dict[str, cp_model.IntVar] = {}
    arc_load: dict[str, list[Any]] = defaultdict(list)
    hub_load: dict[str, list[Any]] = defaultdict(list)
    objective_terms: list[Any] = []

    for o in orders:
        opts = candidates[o.id]
        row_vars: list[cp_model.IntVar] = []
        for idx, route in enumerate(opts):
            v = model.NewBoolVar(f"x_{o.id}_{idx}")
            x_vars[(o.id, idx)] = v
            row_vars.append(v)
            objective_terms.append(v * route.total_cost_cents)
            for aid in route.arc_ids:
                arc_load[aid].append(v * o.units)
            for hc in route.hubs[1:-1]:
                hub_load[hc].append(v * o.units)

        drop_v = model.NewBoolVar(f"drop_{o.id}")
        drop_vars[o.id] = drop_v
        drop_pen = int(round(o.revenue_cents * _PRIORITY_DROP_MULTIPLIER.get(o.priority, 1.8) * w.sla_penalty_multiplier))
        objective_terms.append(drop_v * drop_pen)
        model.Add(sum(row_vars) + drop_v == 1)

    for aid, exprs in arc_load.items():
        cap = arc_map[aid].capacity_units
        model.Add(sum(exprs) <= cap)

    for hcode, exprs in hub_load.items():
        if hcode in hub_map:
            model.Add(sum(exprs) <= hub_map[hcode].throughput_capacity)

    # Enforce cold-chain & aggregate fleet capacity pool when vehicles are provided.
    if veh_list:
        reefer_air_pool = sum(v.capacity_units * 2 for v in active_vehicles if v.reefer or v.mode == "air")
        cold_exprs = [
            x_vars[(o.id, idx)] * o.units
            for o in orders
            if o.cold_chain
            for idx in range(len(candidates[o.id]))
        ]
        if cold_exprs:
            model.Add(sum(cold_exprs) <= max(0, reefer_air_pool))

    model.Minimize(sum(objective_terms))

    solver = cp_model.CpSolver()
    solver.parameters.max_time_in_seconds = max(0.5, min(15.0, w.time_limit_seconds))
    solver.parameters.num_search_workers = 4
    status_code = solver.Solve(model)
    solve_ms = (time.perf_counter() - t0) * 1000.0

    status_name = solver.StatusName(status_code)
    if status_code not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        return SolveResult(
            solver_status=status_name,
            solve_time_ms=round(solve_ms, 2),
            optimality_gap_pct=100.0,
            baseline_cost_cents=baseline_cost,
            greedy_cost_cents=greedy_cost,
            optimal_cost_cents=baseline_cost,
            savings_vs_baseline_cents=0,
            savings_vs_greedy_cents=0,
            sla_breaches_baseline=baseline_breaches,
            sla_breaches_greedy=greedy_breaches,
            sla_breaches_optimal=baseline_breaches,
            orders_rerouted=0,
            orders_dropped=len(orders),
            assignments=[],
            binding_constraints=[],
            effective_arcs={aid: {"active": a.active, "capacity": a.capacity_units, "delay": a.extra_delay_hours} for aid, a in arc_map.items()},
        )

    opt_obj = int(round(solver.ObjectiveValue()))
    best_bound = solver.BestObjectiveBound()
    gap_pct = 0.0
    if status_code != cp_model.OPTIMAL and opt_obj > 0:
        gap_pct = max(0.0, round(((opt_obj - best_bound) / opt_obj) * 100.0, 2))

    assignments: list[dict[str, Any]] = []
    arc_used: dict[str, int] = defaultdict(int)
    hub_used: dict[str, int] = defaultdict(int)
    veh_used: dict[str, int] = defaultdict(int)
    rerouted = 0
    dropped = 0
    opt_breaches = 0

    for o in orders:
        if solver.Value(drop_vars[o.id]) == 1:
            dropped += 1
            opt_breaches += 1
            drop_pen = int(round(o.revenue_cents * _PRIORITY_DROP_MULTIPLIER.get(o.priority, 1.8) * w.sla_penalty_multiplier))
            assignments.append({
                "order_id": o.id,
                "customer": o.customer,
                "priority": o.priority,
                "units": o.units,
                "origin": o.origin,
                "dest": o.dest,
                "status": "deferred",
                "hubs": [],
                "arc_ids": [],
                "prev_arc_ids": o.assigned_arc_ids,
                "mode": "deferred",
                "eta_hours": 0,
                "sla_deadline_hours": o.sla_deadline_hours,
                "late_hours": 0,
                "total_cost_cents": drop_pen,
                "changed": True,
            })
            continue
        for idx, route in enumerate(candidates[o.id]):
            if solver.Value(x_vars[(o.id, idx)]) == 1:
                for aid in route.arc_ids:
                    arc_used[aid] += o.units
                for hc in route.hubs[1:-1]:
                    hub_used[hc] += o.units
                changed = route.arc_ids != o.assigned_arc_ids
                if changed:
                    rerouted += 1
                if route.late_hours > 0:
                    opt_breaches += 1
                assigned_veh = _pick_vehicle(o.origin, route.mode, o.cold_chain, veh_used, o.units) if veh_list else ""
                assignments.append({
                    "order_id": o.id,
                    "customer": o.customer,
                    "priority": o.priority,
                    "units": o.units,
                    "cold_chain": o.cold_chain,
                    "vehicle_id": assigned_veh,
                    "origin": o.origin,
                    "dest": o.dest,
                    "status": "rerouted" if changed else "unchanged",
                    "hubs": route.hubs,
                    "arc_ids": route.arc_ids,
                    "prev_arc_ids": o.assigned_arc_ids,
                    "mode": route.mode,
                    "eta_hours": route.eta_hours,
                    "sla_deadline_hours": o.sla_deadline_hours,
                    "late_hours": route.late_hours,
                    "transport_cost_cents": route.transport_cost_cents,
                    "sla_penalty_cents": route.sla_penalty_cents,
                    "total_cost_cents": route.total_cost_cents,
                    "changed": changed,
                })
                break

    binding: list[dict[str, Any]] = []
    for aid, used in sorted(arc_used.items()):
        cap = arc_map[aid].capacity_units
        util = round((used / cap) * 100.0, 1) if cap > 0 else 100.0
        if util >= 70.0:
            binding.append({"resource": f"arc:{aid}", "used": used, "capacity": cap, "utilization_pct": util})
    for hc, used in sorted(hub_used.items()):
        cap = hub_map[hc].throughput_capacity
        util = round((used / cap) * 100.0, 1) if cap > 0 else 100.0
        if util >= 65.0:
            binding.append({"resource": f"hub:{hc}", "used": used, "capacity": cap, "utilization_pct": util})
    binding.sort(key=lambda b: b["utilization_pct"], reverse=True)

    return SolveResult(
        solver_status=status_name,
        solve_time_ms=round(solve_ms, 2),
        optimality_gap_pct=gap_pct,
        baseline_cost_cents=baseline_cost,
        greedy_cost_cents=greedy_cost,
        optimal_cost_cents=opt_obj,
        savings_vs_baseline_cents=baseline_cost - opt_obj,
        savings_vs_greedy_cents=greedy_cost - opt_obj,
        sla_breaches_baseline=baseline_breaches,
        sla_breaches_greedy=greedy_breaches,
        sla_breaches_optimal=opt_breaches,
        orders_rerouted=rerouted,
        orders_dropped=dropped,
        assignments=assignments,
        binding_constraints=binding,
        effective_arcs={
            aid: {"active": a.active, "capacity": a.capacity_units, "delay": a.extra_delay_hours, "used": arc_used.get(aid, 0)}
            for aid, a in arc_map.items()
        },
    )


def json_dumps(v: Any) -> str:
    return json.dumps(v, separators=(",", ":"))


def compute_pareto_frontier(
    hubs: list[HubData],
    arcs: list[ArcData],
    orders: list[OrderData],
    disruptions: list[DisruptionData],
    vehicles: list[VehicleData] | None = None,
    churn_penalty_cents: int = 18000,
    expedite_cost_multiplier: float = 1.0,
) -> list[dict[str, Any]]:
    """Sweep SLA penalty weights across CP-SAT to expose the Cost vs. SLA-Breaches Pareto frontier."""
    multipliers = [0.2, 0.5, 1.0, 1.5, 2.5, 4.0]
    raw_points: list[dict[str, Any]] = []
    for mult in multipliers:
        res = solve_replan(
            hubs,
            arcs,
            orders,
            disruptions,
            SolverWeights(
                sla_penalty_multiplier=mult,
                expedite_cost_multiplier=expedite_cost_multiplier,
                churn_penalty_cents=churn_penalty_cents,
                allow_expedited_air=True,
                time_limit_seconds=3.0,
            ),
            vehicles=vehicles,
        )
        transport_only = sum(a.get("transport_cost_cents", 0) for a in res.assignments if a["status"] != "deferred")
        sla_only = sum(a.get("sla_penalty_cents", 0) for a in res.assignments if a["status"] != "deferred")
        raw_points.append({
            "sla_penalty_multiplier": mult,
            "solver_status": res.solver_status,
            "solve_time_ms": res.solve_time_ms,
            "total_cost_cents": res.optimal_cost_cents,
            "transport_cost_cents": transport_only,
            "sla_penalty_cents": sla_only,
            "sla_breaches": res.sla_breaches_optimal,
            "orders_rerouted": res.orders_rerouted,
            "orders_dropped": res.orders_dropped,
        })
    # Mark non-dominated points (no other point has <= cost AND <= breaches with strict improvement).
    for i, pt in enumerate(raw_points):
        dominated = any(
            j != i
            and other["total_cost_cents"] <= pt["total_cost_cents"]
            and other["sla_breaches"] <= pt["sla_breaches"]
            and (other["total_cost_cents"] < pt["total_cost_cents"] or other["sla_breaches"] < pt["sla_breaches"])
            for j, other in enumerate(raw_points)
        )
        pt["pareto_optimal"] = not dominated
    return raw_points
