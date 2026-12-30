from __future__ import annotations

import os
import tempfile
from pathlib import Path

from fastapi.testclient import TestClient

from app.evals import run_extraction_eval
from app.parser import parse_disruption_text
from app.seed import ARC_DEFS, HUB_DEFS, ORDER_DEFS, VEHICLE_DEFS
from app.solver import (
    ArcData,
    DisruptionData,
    HubData,
    OrderData,
    VehicleData,
    compute_pareto_frontier,
    solve_replan,
)


def test_carrier_outage_precedence_regression() -> None:
    """Regression test for live v1 catch: carrier outage with corridor must NOT become ROAD_CLOSURE."""
    known_arcs = {a[0] for a in ARC_DEFS}
    known_vehicles = {v[0] for v in VEHICLE_DEFS}
    p = parse_disruption_text(
        "URGENT: Carrier outage on V-05 affecting DEN->ORD corridor +14h; refrigeration truck offline.",
        known_arcs,
        known_vehicles,
    )
    assert p.kind == "CARRIER_OUTAGE"
    assert p.affected_vehicle_id == "V-05"
    assert p.affected_arc_id == "G-DEN-ORD"
    assert p.delay_hours == 14
    assert p.capacity_pct_remaining == 50


def test_extraction_eval_suite_all_pass() -> None:
    report = run_extraction_eval()
    assert report["total_cases"] == 16
    assert report["kind_exact_match_pct"] == 100.0
    assert report["entity_exact_match_pct"] == 100.0
    assert report["citation_grounding_pct"] == 100.0
    assert report["injection_block_pct"] == 100.0
    assert report["false_positive_rate_pct"] == 0.0


def test_vehicle_outage_and_reefer_assignment_and_pareto() -> None:
    hubs = [HubData(h[0], h[5], 0) for h in HUB_DEFS]
    arcs = [ArcData(a[0], a[1], a[2], a[3], a[4], a[5], a[6], a[7]) for a in ARC_DEFS]
    orders = [OrderData(o[0], o[1], o[2], o[3], o[4], o[5], o[6], o[7], o[8], o[9], list(o[10])) for o in ORDER_DEFS]
    vehicles = [VehicleData(v[0], v[1], v[2], v[3], v[4], v[5], True, v[6]) for v in VEHICLE_DEFS]
    disruptions = [
        DisruptionData("d1", "ROAD_CLOSURE", "LAX", "G-LAX-DFW", "", 0, 0, True),
        DisruptionData("d2", "CARRIER_OUTAGE", "DEN", "G-DEN-ORD", "V-05", 14, 50, True),
    ]
    res = solve_replan(hubs, arcs, orders, disruptions, vehicles=vehicles)
    assert res.solver_status == "OPTIMAL"
    for a in res.assignments:
        assert a.get("vehicle_id") != "V-05"

    points = compute_pareto_frontier(hubs, arcs, orders, disruptions, vehicles=vehicles)
    assert len(points) == 6
    assert any(pt["pareto_optimal"] for pt in points)


def test_v2_api_pareto_evals_and_schema_version() -> None:
    with tempfile.TemporaryDirectory() as td:
        db_path = Path(td) / "v2.db"
        os.environ["DATABASE_URL"] = f"sqlite:///{db_path}"
        os.environ["SEED_ON_STARTUP"] = "true"
        import importlib

        import app.db as db_mod
        import app.main as main_mod
        import app.models as models_mod
        import app.seed as seed_mod

        importlib.reload(db_mod)
        importlib.reload(models_mod)
        importlib.reload(seed_mod)
        importlib.reload(main_mod)
        with TestClient(main_mod.app) as c:
            assert c.get("/healthz").json()["version"].startswith(("2.", "3."))
            ev = c.get("/api/evals")
            assert ev.status_code == 200 and ev.json()["injection_block_pct"] == 100.0
            pr = c.post("/api/plans/pareto", json={"sla_penalty_multiplier": 1.0})
            assert pr.status_code == 200 and len(pr.json()["points"]) == 6
