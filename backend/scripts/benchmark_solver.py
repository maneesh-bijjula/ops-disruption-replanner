"""Reproducible Google OR-Tools CP-SAT vs Greedy heuristic solver benchmark.

Scales synthetic order cohorts across the US 8-hub disruption network (24, 60, and 150 orders)
and outputs verified Markdown timing, optimality gap, and SLA cost-savings metrics.
"""

from __future__ import annotations

import random
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.seed import ARC_DEFS, HUB_DEFS, ORDER_DEFS
from app.solver import ArcData, DisruptionData, HubData, OrderData, SolverWeights, solve_replan


def make_orders(n: int, seed: int = 20261229) -> list[OrderData]:
    if n == 24:
        return [OrderData(o[0], o[1], o[2], o[3], o[4], o[5], o[6], o[7], o[8], o[9], list(o[10])) for o in ORDER_DEFS]
    rng = random.Random(seed + n)
    hubs = [h[0] for h in HUB_DEFS]
    prios = ["CRITICAL", "HIGH", "STANDARD"]
    out: list[OrderData] = []
    for i in range(n):
        base = ORDER_DEFS[i % len(ORDER_DEFS)]
        o = hubs[i % len(hubs)]
        d = base[3] if base[3] != o else hubs[(i + 3) % len(hubs)]
        prio = prios[rng.randrange(len(prios))]
        units = rng.randint(4, 14)
        out.append(OrderData(
            id=f"ORD-{200+i}",
            customer=base[1],
            origin=o,
            dest=d,
            units=units,
            priority=prio,
            revenue_cents=base[6],
            sla_deadline_hours=base[7],
            late_penalty_per_hr_cents=base[8],
            cold_chain=base[9],
            assigned_arc_ids=list(base[10]) if o == base[2] else [],
        ))
    return out


def main() -> None:
    print("| Orders | Scale Factor | Status | Solve Time (ms) | Gap (%) | CP-SAT Cost ($) | Greedy Cost ($) | Saved vs Greedy ($) | SLA Breaches (Base/Greedy/Opt) |")
    print("| ---: | ---: | --- | ---: | ---: | ---: | ---: | ---: | :---: |")
    disruptions = [
        DisruptionData("d1", "ROAD_CLOSURE", "LAX", "G-LAX-DFW", "", 0, 0, True),
        DisruptionData("d2", "PORT_DELAY", "LAX", "", "", 14, 55, True),
    ]
    for n, cap_mult in ((24, 1), (60, 2), (150, 5)):
        hubs = [HubData(h[0], h[5] * cap_mult, 0) for h in HUB_DEFS]
        arcs = [ArcData(a[0], a[1], a[2], a[3], a[4], a[5], a[6], a[7] * cap_mult) for a in ARC_DEFS]
        orders = make_orders(n)
        res = solve_replan(hubs, arcs, orders, disruptions, SolverWeights(time_limit_seconds=8.0))
        print(
            f"| {n} | {cap_mult}x | `{res.solver_status}` | **{res.solve_time_ms:.1f}** | {res.optimality_gap_pct:.2f}% | "
            f"${res.optimal_cost_cents/100:,.0f} | ${res.greedy_cost_cents/100:,.0f} | "
            f"**${res.savings_vs_greedy_cents/100:,.0f}** | "
            f"{res.sla_breaches_baseline} / {res.sla_breaches_greedy} / **{res.sla_breaches_optimal}** |"
        )


if __name__ == "__main__":
    main()
