from __future__ import annotations

import json
import uuid

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import (
    AuditLog,
    DisruptionEvent,
    Hub,
    OptimizationPlan,
    RouteArc,
    ShipmentOrder,
    Vehicle,
    utc_now_iso,
)
from app.parser import parse_disruption_text
from app.solver import ArcData, DisruptionData, HubData, OrderData, SolverWeights, VehicleData, solve_replan

HUB_DEFS = [
    ("LAX", "Los Angeles Port Hub", "US-WEST", 33.94, -118.41, 130),
    ("OAK", "Oakland / Bay Hub", "US-WEST", 37.72, -122.22, 95),
    ("SEA", "Seattle Freight Hub", "US-NW", 47.45, -122.31, 90),
    ("DEN", "Denver Central Hub", "US-MTN", 39.86, -104.67, 110),
    ("DFW", "Dallas–Fort Worth Hub", "US-SOUTH", 32.90, -97.04, 135),
    ("ORD", "Chicago O'Hare Hub", "US-MIDWEST", 41.97, -87.91, 150),
    ("ATL", "Atlanta Southeast Hub", "US-SE", 33.64, -84.43, 140),
    ("EWR", "Newark / NY Gateway", "US-EAST", 40.69, -74.17, 130),
]

ARC_DEFS = [
    # Ground corridors (origin, dest, carrier, transit_hr, cost_cents_per_10u, cap_units)
    ("G-LAX-DFW", "LAX", "DFW", "ground", "Sunbelt Trucking", 24, 145000, 55),
    ("G-LAX-DEN", "LAX", "DEN", "ground", "Mesa Linehaul", 20, 120000, 50),
    ("G-LAX-OAK", "LAX", "OAK", "ground", "Pacific Freight", 8, 65000, 75),
    ("G-OAK-SEA", "OAK", "SEA", "ground", "Cascade Carriers", 14, 92000, 65),
    ("G-OAK-DEN", "OAK", "DEN", "ground", "Sierra Ground", 21, 130000, 55),
    ("G-SEA-DEN", "SEA", "DEN", "ground", "Northern Express", 22, 135000, 50),
    ("G-SEA-ORD", "SEA", "ORD", "ground", "Northern Express", 34, 210000, 45),
    ("G-DEN-DFW", "DEN", "DFW", "ground", "Mesa Linehaul", 14, 95000, 65),
    ("G-DEN-ORD", "DEN", "ORD", "ground", "Heartland Haul", 18, 118000, 70),
    ("G-DFW-ORD", "DFW", "ORD", "ground", "Heartland Haul", 17, 112000, 70),
    ("G-DFW-ATL", "DFW", "ATL", "ground", "Sunbelt Trucking", 15, 102000, 65),
    ("G-ORD-ATL", "ORD", "ATL", "ground", "Midwest Direct", 13, 90000, 70),
    ("G-ORD-EWR", "ORD", "EWR", "ground", "Keystone Freight", 16, 110000, 75),
    ("G-ATL-EWR", "ATL", "EWR", "ground", "Atlantic Express", 16, 108000, 70),
    # Reverse selected corridors
    ("G-DFW-DEN", "DFW", "DEN", "ground", "Mesa Linehaul", 14, 95000, 60),
    ("G-OAK-LAX", "OAK", "LAX", "ground", "Pacific Freight", 8, 65000, 65),
    # Expedited Air / Spot Carrier backup lanes (faster, higher cost)
    ("A-LAX-ORD", "LAX", "ORD", "air", "AeroCargo Spot", 5, 420000, 35),
    ("A-LAX-EWR", "LAX", "EWR", "air", "AeroCargo Spot", 6, 510000, 28),
    ("A-LAX-ATL", "LAX", "ATL", "air", "Delta Cargo", 5, 440000, 30),
    ("A-OAK-ORD", "OAK", "ORD", "air", "FedEx Priority", 5, 430000, 26),
    ("A-SEA-EWR", "SEA", "EWR", "air", "AeroCargo Spot", 6, 495000, 24),
    ("A-DFW-EWR", "DFW", "EWR", "air", "Delta Cargo", 4, 345000, 32),
    ("A-ORD-EWR", "ORD", "EWR", "air", "FedEx Priority", 3, 240000, 40),
    ("A-DEN-ATL", "DEN", "ATL", "air", "Delta Cargo", 4, 315000, 28),
]

VEHICLE_DEFS = [
    # (id, carrier, home_hub, mode, cap_units, max_shift_hr, reefer)
    ("V-01", "Sunbelt Trucking", "LAX", "ground", 40, 48, True),
    ("V-02", "Mesa Linehaul", "LAX", "ground", 35, 48, False),
    ("V-03", "Pacific Freight", "LAX", "ground", 30, 48, True),
    ("V-04", "Cascade Carriers", "OAK", "ground", 38, 48, False),
    ("V-05", "Heartland Haul", "DEN", "ground", 45, 48, True),
    ("V-06", "Heartland Haul", "DFW", "ground", 45, 48, False),
    ("V-07", "Midwest Direct", "ORD", "ground", 42, 48, True),
    ("V-08", "Keystone Freight", "ORD", "ground", 40, 48, False),
    ("AIR-01", "AeroCargo Spot", "LAX", "air", 30, 24, True),
    ("AIR-02", "Delta Cargo", "DFW", "air", 30, 24, True),
]

# (id, customer, origin, dest, units, priority, rev_cents, sla_hr, late_pen_hr_cents, cold_chain, baseline_arc_ids)
ORDER_DEFS = [
    ("ORD-101", "Biogenix Labs", "LAX", "EWR", 12, "CRITICAL", 2400000, 42, 95000, True, ["G-LAX-DFW", "G-DFW-ATL", "G-ATL-EWR"]),
    ("ORD-102", "Apex Semi", "LAX", "ORD", 16, "CRITICAL", 1950000, 38, 82000, False, ["G-LAX-DEN", "G-DEN-ORD"]),
    ("ORD-103", "Helios MedTech", "LAX", "ATL", 14, "HIGH", 1320000, 40, 48000, True, ["G-LAX-DFW", "G-DFW-ATL"]),
    ("ORD-104", "Vertex Robotics", "LAX", "DFW", 18, "HIGH", 1100000, 26, 42000, False, ["G-LAX-DFW"]),
    ("ORD-105", "Pacific Retail", "LAX", "ORD", 22, "STANDARD", 620000, 56, 18000, False, ["G-LAX-DFW", "G-DFW-ORD"]),
    ("ORD-106", "Solstice Pharma", "LAX", "EWR", 10, "CRITICAL", 2100000, 36, 90000, True, ["G-LAX-DEN", "G-DEN-ORD", "G-ORD-EWR"]),
    ("ORD-107", "Cascade Micro", "OAK", "EWR", 14, "HIGH", 1480000, 54, 44000, False, ["G-OAK-DEN", "G-DEN-ORD", "G-ORD-EWR"]),
    ("ORD-108", "NorthStar Audio", "OAK", "ORD", 18, "STANDARD", 590000, 44, 16000, False, ["G-OAK-DEN", "G-DEN-ORD"]),
    ("ORD-109", "Orion Cloud", "SEA", "EWR", 12, "HIGH", 1390000, 52, 46000, False, ["G-SEA-ORD", "G-ORD-EWR"]),
    ("ORD-110", "Emerald Foods", "SEA", "DEN", 16, "STANDARD", 510000, 30, 14000, True, ["G-SEA-DEN"]),
    ("ORD-111", "LoneStar Energy", "DFW", "EWR", 20, "HIGH", 1180000, 38, 39000, False, ["G-DFW-ATL", "G-ATL-EWR"]),
    ("ORD-112", "Brazos Supply", "DFW", "ORD", 15, "STANDARD", 480000, 26, 15000, False, ["G-DFW-ORD"]),
    ("ORD-113", "Summit Biotech", "DEN", "ATL", 12, "CRITICAL", 1760000, 34, 72000, True, ["G-DEN-ORD", "G-ORD-ATL"]),
    ("ORD-114", "FrontRange Mfg", "DEN", "EWR", 18, "HIGH", 980000, 40, 34000, False, ["G-DEN-ORD", "G-ORD-EWR"]),
    ("ORD-115", "GreatLakes Auto", "ORD", "EWR", 24, "HIGH", 1120000, 22, 38000, False, ["G-ORD-EWR"]),
    ("ORD-116", "Heartland Health", "ORD", "ATL", 12, "CRITICAL", 1640000, 20, 68000, True, ["G-ORD-ATL"]),
    ("ORD-117", "Midwest Packaging", "ORD", "EWR", 20, "STANDARD", 440000, 26, 12000, False, ["G-ORD-EWR"]),
    ("ORD-118", "Peachtree Med", "ATL", "EWR", 16, "HIGH", 1040000, 22, 35000, True, ["G-ATL-EWR"]),
    ("ORD-119", "Kestrel Aero", "LAX", "DFW", 12, "CRITICAL", 1880000, 26, 76000, False, ["G-LAX-DFW"]),
    ("ORD-120", "Redwood Apparel", "LAX", "DEN", 14, "STANDARD", 460000, 28, 13000, False, ["G-LAX-DEN"]),
    ("ORD-121", "Silicon Optics", "OAK", "DFW", 10, "HIGH", 1250000, 38, 41000, False, ["G-OAK-DEN", "G-DEN-DFW"]),
    ("ORD-122", "Harbor Diagnostics", "SEA", "ATL", 10, "CRITICAL", 1720000, 48, 70000, True, ["G-SEA-ORD", "G-ORD-ATL"]),
    ("ORD-123", "Alamo Electronics", "DFW", "ATL", 16, "STANDARD", 520000, 24, 15000, False, ["G-DFW-ATL"]),
    ("ORD-124", "BlueRidge Optics", "DEN", "DFW", 14, "HIGH", 890000, 20, 31000, False, ["G-DEN-DFW"]),
]


def new_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:8]}"


def seed_if_empty(db: Session) -> None:
    if db.execute(select(func.count(Hub.code))).scalar_one() > 0:
        return

    for code, name, region, lat, lon, cap in HUB_DEFS:
        db.add(Hub(code=code, name=name, region=region, lat=lat, lon=lon, throughput_capacity=cap))

    for aid, orig, dest, mode, carrier, transit, cost, cap in ARC_DEFS:
        db.add(RouteArc(
            id=aid, origin=orig, dest=dest, mode=mode, carrier=carrier,
            transit_hours=transit, cost_usd_cents=cost, capacity_units=cap, active=True,
        ))

    for vid, carrier, home, mode, cap, shift, reefer in VEHICLE_DEFS:
        db.add(Vehicle(id=vid, carrier=carrier, home_hub=home, mode=mode, capacity_units=cap, max_shift_hours=shift, reefer=reefer))

    arc_lookup = {a[0]: a for a in ARC_DEFS}
    for oid, cust, orig, dest, units, prio, rev, sla, pen, cold, base_arcs in ORDER_DEFS:
        hubs = [orig] + [arc_lookup[a][2] for a in base_arcs]
        eta = sum(arc_lookup[a][5] for a in base_arcs)
        db.add(ShipmentOrder(
            id=oid, customer=cust, origin=orig, dest=dest, units=units, priority=prio,
            revenue_cents=rev, sla_deadline_hours=sla, late_penalty_per_hr_cents=pen,
            cold_chain=cold, assigned_path_json=json.dumps(hubs),
            assigned_arc_ids_json=json.dumps(base_arcs), assigned_mode="ground",
            assigned_eta_hours=eta,
        ))
    db.flush()

    known_arcs = {a[0] for a in ARC_DEFS}
    known_vehicles = {v[0] for v in VEHICLE_DEFS}
    seed_alerts = [
        "URGENT: Corridor LAX->DFW closed due to I-10 flash flooding washout until further notice.",
        "PORT ALERT: Port of LAX gate backlog causing +14h customs delay and throughput reduced to 55%.",
    ]
    for txt in seed_alerts:
        p = parse_disruption_text(txt, known_arcs, known_vehicles)
        db.add(DisruptionEvent(
            id=new_id("dis"), kind=p.kind, severity=p.severity, title=p.title,
            source_text=txt, affected_hub=p.affected_hub, affected_arc_id=p.affected_arc_id,
            affected_vehicle_id=p.affected_vehicle_id, delay_hours=p.delay_hours,
            capacity_pct_remaining=p.capacity_pct_remaining,
            citations_json=json.dumps(p.citations), confidence=p.confidence,
            prompt_injection_flagged=p.prompt_injection_flagged, active=True,
            created_at=utc_now_iso(),
        ))
    db.flush()

    # Pre-compute an initial draft CP-SAT optimal plan so recruiters land on live savings & reroute map.
    res = solve_replan(
        hubs=[HubData(h[0], h[5], 0) for h in HUB_DEFS],
        arcs=[ArcData(a[0], a[1], a[2], a[3], a[4], a[5], a[6], a[7]) for a in ARC_DEFS],
        orders=[OrderData(o[0], o[1], o[2], o[3], o[4], o[5], o[6], o[7], o[8], o[9], list(o[10])) for o in ORDER_DEFS],
        disruptions=[
            DisruptionData(d.id, d.kind, d.affected_hub, d.affected_arc_id, d.affected_vehicle_id, d.delay_hours, d.capacity_pct_remaining, d.active, d.prompt_injection_flagged)
            for d in db.execute(select(DisruptionEvent)).scalars().all()
        ],
        weights=SolverWeights(),
        vehicles=[VehicleData(v[0], v[1], v[2], v[3], v[4], v[5], True, v[6]) for v in VEHICLE_DEFS],
    )
    prev_snap = [
        {"order_id": o[0], "hubs": [o[2]] + [arc_lookup[a][2] for a in o[10]], "arc_ids": list(o[10]), "mode": "ground", "eta_hours": sum(arc_lookup[a][5] for a in o[10])}
        for o in ORDER_DEFS
    ]
    pid = new_id("pln")
    db.add(OptimizationPlan(
        id=pid, status="draft", solver_status=res.solver_status,
        solve_time_ms=res.solve_time_ms, optimality_gap_pct=res.optimality_gap_pct,
        baseline_cost_cents=res.baseline_cost_cents, greedy_cost_cents=res.greedy_cost_cents,
        optimal_cost_cents=res.optimal_cost_cents,
        savings_vs_baseline_cents=res.savings_vs_baseline_cents,
        savings_vs_greedy_cents=res.savings_vs_greedy_cents,
        sla_breaches_baseline=res.sla_breaches_baseline,
        sla_breaches_greedy=res.sla_breaches_greedy,
        sla_breaches_optimal=res.sla_breaches_optimal,
        orders_rerouted=res.orders_rerouted, orders_dropped=res.orders_dropped,
        weights_json=json.dumps({"sla_penalty_multiplier": 1.0, "expedite_cost_multiplier": 1.0, "churn_penalty_cents": 18000, "allow_expedited_air": True}),
        assignments_json=json.dumps(res.assignments),
        previous_snapshot_json=json.dumps(prev_snap),
        binding_constraints_json=json.dumps(res.binding_constraints),
        created_by="platform-bootstrap",
        created_at=utc_now_iso(),
    ))
    db.add(AuditLog(
        id=new_id("aud"), event_type="bootstrap", actor="platform-bootstrap", entity_id=pid,
        summary=f"Seeded 8 hubs, 24 corridors, 24 orders, 2 active disruptions, and initial CP-SAT draft ({res.solver_status}, saved ${res.savings_vs_baseline_cents/100:,.2f} vs baseline).",
        created_at=utc_now_iso(),
    ))
    db.commit()
