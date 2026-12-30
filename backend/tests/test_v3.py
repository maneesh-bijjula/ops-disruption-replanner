from __future__ import annotations

import importlib
import os
from pathlib import Path

from fastapi.testclient import TestClient

from app.diagnostics import compute_relaxation_diagnostics, replay_rolling_horizon_waves
from app.monte_carlo import run_monte_carlo
from app.seed import ARC_DEFS, HUB_DEFS, ORDER_DEFS, VEHICLE_DEFS
from app.solver import (
    ArcData,
    DisruptionData,
    HubData,
    OrderData,
    SolverWeights,
    VehicleData,
    apply_disruptions,
    solve_replan,
)


def _sample_inputs():
    hubs = [HubData(h[0], h[5], 0) for h in HUB_DEFS]
    arcs = [ArcData(a[0], a[1], a[2], a[3], a[4], a[5], a[6], a[7], True, 0) for a in ARC_DEFS]
    vehicles = [VehicleData(v[0], v[1], v[2], v[3], v[4], v[5], True, v[6]) for v in VEHICLE_DEFS]
    orders = [
        OrderData(o[0], o[1], o[2], o[3], o[4], o[5], o[6], o[7], o[8], o[9], list(o[10]))
        for o in ORDER_DEFS
    ]
    disruptions = [
        DisruptionData("D1", "PORT_DELAY", "LAX", "", "", 14, 55, True, False),
        DisruptionData("D2", "ROAD_CLOSURE", "LAX", "G-LAX-DFW", "", 0, 0, True, False),
    ]
    return hubs, arcs, orders, disruptions, vehicles


def test_monte_carlo_reproducible_and_cvar_invariants() -> None:
    hubs, arcs, orders, disruptions, vehicles = _sample_inputs()
    hub_map, arc_map = apply_disruptions(hubs, arcs, disruptions, vehicles=vehicles)
    res = solve_replan(hubs, arcs, orders, disruptions, SolverWeights(), vehicles=vehicles)

    mc_a = run_monte_carlo(res.assignments, orders, hub_map, arc_map, trials=300, volatility="normal", seed=42)
    mc_b = run_monte_carlo(res.assignments, orders, hub_map, arc_map, trials=300, volatility="normal", seed=42)
    assert mc_a["cvar95_cost_cents"] == mc_b["cvar95_cost_cents"]
    assert mc_a["p50_cost_cents"] <= mc_a["p95_cost_cents"] <= mc_a["cvar95_cost_cents"]
    assert len(mc_a["histogram"]) == 12
    assert sum(b["count"] for b in mc_a["histogram"]) == 300

    mc_storm = run_monte_carlo(res.assignments, orders, hub_map, arc_map, trials=300, volatility="storm", seed=42)
    assert mc_storm["cvar95_cost_cents"] >= mc_a["cvar95_cost_cents"]


def test_diagnostics_and_wave_replay_non_destructive() -> None:
    hubs, arcs, orders, disruptions, vehicles = _sample_inputs()
    orig_paths = {o.id: list(o.assigned_arc_ids) for o in orders}

    diag = compute_relaxation_diagnostics(hubs, arcs, orders, disruptions, vehicles, SolverWeights())
    assert diag["base_status"] in ("OPTIMAL", "FEASIBLE")
    assert len(diag["proposals"]) >= 2
    assert any(p["category"] == "corridor_restore" and p["cost_saved_cents"] > 0 for p in diag["proposals"])

    replay = replay_rolling_horizon_waves(hubs, arcs, orders, vehicles)
    assert replay["wave_count"] == 3
    assert replay["waves"][0]["wave"] == 1
    assert replay["waves"][2]["wave"] == 3
    assert replay["total_cumulative_churn"] == replay["waves"][2]["cumulative_churn"]
    # Caller orders must remain completely untouched.
    assert {o.id: o.assigned_arc_ids for o in orders} == orig_paths


def test_v3_api_risk_diagnostics_wave_and_outbox(tmp_path: Path) -> None:
    os.environ["DATABASE_URL"] = f"sqlite:///{tmp_path / 'v3.db'}"
    os.environ["SEED_ON_STARTUP"] = "true"
    os.environ["DISPATCH_WEBHOOK_URL"] = ""
    os.environ["WEBHOOK_SIGNING_SECRET"] = "test-secret-key"

    import app.config as cfg_mod
    import app.db as db_mod
    import app.main as main_mod
    import app.models as models_mod
    import app.seed as seed_mod

    importlib.reload(cfg_mod)
    importlib.reload(db_mod)
    importlib.reload(models_mod)
    importlib.reload(seed_mod)
    importlib.reload(main_mod)

    with TestClient(main_mod.app) as client:
        hz = client.get("/healthz")
        assert hz.status_code == 200
        assert hz.json()["version"] == "3.0.0"

        net = client.get("/api/network").json()
        plan_id = net["latest_plan"]["id"]

        sim = client.post(f"/api/plans/{plan_id}/simulate", json={"trials": 250, "volatility": "storm", "seed": 7})
        assert sim.status_code == 200
        sd = sim.json()
        assert sd["cvar95_cost_cents"] >= sd["p95_cost_cents"] >= sd["p50_cost_cents"]
        assert len(sd["histogram"]) == 12

        diag = client.get(f"/api/plans/{plan_id}/diagnostics")
        assert diag.status_code == 200
        assert len(diag.json()["proposals"]) >= 2

        wave = client.post("/api/scenarios/replay-wave")
        assert wave.status_code == 200
        assert wave.json()["wave_count"] == 3

        # Approve creates a transactional signed outbox event.
        appr = client.post(f"/api/plans/{plan_id}/approve", headers={"X-Actor-Name": "ops-lead"})
        assert appr.status_code == 200

        ob = client.get("/api/outbox").json()
        assert ob["pending_count"] == 1
        evt = ob["items"][0]
        assert evt["event_type"] == "dispatch.plan_approved"
        assert evt["signature_sha256"].startswith("hmac-sha256=")

        # Deliver once + verify idempotency on second call.
        d1 = client.post(f"/api/outbox/{evt['id']}/deliver").json()
        assert d1["event"]["status"] == "delivered"
        assert d1["already_delivered"] is False
        d2 = client.post(f"/api/outbox/{evt['id']}/deliver").json()
        assert d2["already_delivered"] is True

        # Rollback enqueues a rollback dispatch event.
        rb = client.post(f"/api/plans/{plan_id}/rollback")
        assert rb.status_code == 200
        ob2 = client.get("/api/outbox").json()
        assert len(ob2["items"]) == 2
        assert any(i["event_type"] == "dispatch.plan_rolled_back" for i in ob2["items"])

        metrics = client.get("/metrics").text
        assert "replanner_outbox_pending 1" in metrics
        assert "replanner_outbox_delivered 1" in metrics
        assert "replanner_mc_simulations_total 1" in metrics

        # Simulate webhook failure -> exponential backoff -> dead_letter on 3rd attempt.
        rb_evt = next(i for i in ob2["items"] if i["event_type"] == "dispatch.plan_rolled_back")
        monkeypatch_orig = main_mod.httpx.post
        orig_settings = main_mod.settings
        try:
            main_mod.settings = main_mod.settings.__class__(
                **{**main_mod.settings.__dict__, "dispatch_webhook_url": "https://tms.invalid/hook"}
            )

            def _boom(*_args, **_kwargs):
                raise RuntimeError("connection refused")

            main_mod.httpx.post = _boom  # type: ignore[assignment]
            for expected_attempts, expected_status in [(1, "pending"), (2, "pending"), (3, "dead_letter")]:
                r = client.post(f"/api/outbox/{rb_evt['id']}/deliver").json()
                assert r["event"]["attempts"] == expected_attempts
                assert r["event"]["status"] == expected_status
                assert r["event"]["next_retry_at"]
        finally:
            main_mod.httpx.post = monkeypatch_orig
            main_mod.settings = orig_settings

