from __future__ import annotations

import csv
import hashlib
import hmac
import io
import json
import time
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, PlainTextResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.config import settings
from app.db import DB_DIALECT, SessionLocal, get_db, init_db
from app.diagnostics import compute_relaxation_diagnostics, replay_rolling_horizon_waves
from app.evals import run_extraction_eval
from app.models import (
    AuditLog,
    DispatchOutbox,
    DisruptionEvent,
    Hub,
    OptimizationPlan,
    RouteArc,
    ShipmentOrder,
    Vehicle,
    utc_now_iso,
)
from app.monte_carlo import run_monte_carlo
from app.observability import MetricsRegistry, elapsed_s, log_access
from app.parser import parse_disruption_text
from app.seed import new_id, seed_if_empty
from app.solver import (
    ArcData,
    DisruptionData,
    HubData,
    OrderData,
    SolverWeights,
    VehicleData,
    apply_disruptions,
    compute_pareto_frontier,
    solve_replan,
)

metrics_reg = MetricsRegistry()


def _csv_safe(v: str) -> str:
    if v and v[0] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + v
    return v


def _require_admin(
    x_admin_key: str | None = Header(default=None),
    authorization: str | None = Header(default=None),
) -> None:
    if not settings.admin_api_key:
        return
    presented = (x_admin_key or "").strip()
    if not presented and authorization and authorization.lower().startswith("bearer "):
        presented = authorization[7:].strip()
    if not presented or not hmac.compare_digest(presented, settings.admin_api_key):
        raise HTTPException(status_code=401, detail="valid admin API key required")


def _actor(x_actor_name: str | None) -> str:
    name = (x_actor_name or "").strip()
    return name[:64] if name else "ops-planner"


def _load_solver_inputs(db: Session) -> tuple[list[HubData], list[ArcData], list[OrderData], list[DisruptionData], list[VehicleData]]:
    hubs = [HubData(h.code, h.throughput_capacity, h.congestion_delay_hours) for h in db.execute(select(Hub)).scalars().all()]
    arcs = [
        ArcData(a.id, a.origin, a.dest, a.mode, a.carrier, a.transit_hours, a.cost_usd_cents, a.capacity_units, a.active, a.extra_delay_hours)
        for a in db.execute(select(RouteArc)).scalars().all()
    ]
    orders = [
        OrderData(
            o.id, o.customer, o.origin, o.dest, o.units, o.priority, o.revenue_cents,
            o.sla_deadline_hours, o.late_penalty_per_hr_cents, o.cold_chain,
            json.loads(o.assigned_arc_ids_json or "[]"),
        )
        for o in db.execute(select(ShipmentOrder).order_by(ShipmentOrder.id.asc())).scalars().all()
    ]
    disruptions = [
        DisruptionData(
            d.id, d.kind, d.affected_hub, d.affected_arc_id, d.affected_vehicle_id,
            d.delay_hours, d.capacity_pct_remaining, d.active, d.prompt_injection_flagged,
        )
        for d in db.execute(select(DisruptionEvent)).scalars().all()
    ]
    vehicles = [
        VehicleData(v.id, v.carrier, v.home_hub, v.mode, v.capacity_units, v.max_shift_hours, v.available, v.reefer)
        for v in db.execute(select(Vehicle).order_by(Vehicle.id.asc())).scalars().all()
    ]
    return hubs, arcs, orders, disruptions, vehicles


def _serialize_plan(p: OptimizationPlan) -> dict[str, Any]:
    return {
        "id": p.id,
        "status": p.status,
        "solver_status": p.solver_status,
        "solve_time_ms": p.solve_time_ms,
        "optimality_gap_pct": p.optimality_gap_pct,
        "baseline_cost_cents": p.baseline_cost_cents,
        "greedy_cost_cents": p.greedy_cost_cents,
        "optimal_cost_cents": p.optimal_cost_cents,
        "savings_vs_baseline_cents": p.savings_vs_baseline_cents,
        "savings_vs_greedy_cents": p.savings_vs_greedy_cents,
        "sla_breaches_baseline": p.sla_breaches_baseline,
        "sla_breaches_greedy": p.sla_breaches_greedy,
        "sla_breaches_optimal": p.sla_breaches_optimal,
        "orders_rerouted": p.orders_rerouted,
        "orders_dropped": p.orders_dropped,
        "weights": json.loads(p.weights_json or "{}"),
        "assignments": json.loads(p.assignments_json or "[]"),
        "binding_constraints": json.loads(p.binding_constraints_json or "[]"),
        "created_by": p.created_by,
        "approved_by": p.approved_by,
        "created_at": p.created_at,
    }


def _create_draft_plan(db: Session, weights: SolverWeights, actor: str) -> OptimizationPlan:
    hubs, arcs, orders, disruptions, vehicles = _load_solver_inputs(db)
    t0 = time.perf_counter()
    res = solve_replan(hubs, arcs, orders, disruptions, weights, vehicles=vehicles)
    metrics_reg.observe_solve(res.solver_status, elapsed_s(t0))

    prev_snapshot = [
        {
            "order_id": o.id,
            "hubs": json.loads(o.assigned_path_json or "[]"),
            "arc_ids": json.loads(o.assigned_arc_ids_json or "[]"),
            "mode": o.assigned_mode,
            "eta_hours": o.assigned_eta_hours,
            "vehicle_id": o.assigned_vehicle_id,
        }
        for o in db.execute(select(ShipmentOrder).order_by(ShipmentOrder.id.asc())).scalars().all()
    ]
    pid = new_id("pln")
    plan = OptimizationPlan(
        id=pid,
        status="draft",
        solver_status=res.solver_status,
        solve_time_ms=res.solve_time_ms,
        optimality_gap_pct=res.optimality_gap_pct,
        baseline_cost_cents=res.baseline_cost_cents,
        greedy_cost_cents=res.greedy_cost_cents,
        optimal_cost_cents=res.optimal_cost_cents,
        savings_vs_baseline_cents=res.savings_vs_baseline_cents,
        savings_vs_greedy_cents=res.savings_vs_greedy_cents,
        sla_breaches_baseline=res.sla_breaches_baseline,
        sla_breaches_greedy=res.sla_breaches_greedy,
        sla_breaches_optimal=res.sla_breaches_optimal,
        orders_rerouted=res.orders_rerouted,
        orders_dropped=res.orders_dropped,
        weights_json=json.dumps({
            "sla_penalty_multiplier": weights.sla_penalty_multiplier,
            "expedite_cost_multiplier": weights.expedite_cost_multiplier,
            "churn_penalty_cents": weights.churn_penalty_cents,
            "allow_expedited_air": weights.allow_expedited_air,
        }),
        assignments_json=json.dumps(res.assignments),
        previous_snapshot_json=json.dumps(prev_snapshot),
        binding_constraints_json=json.dumps(res.binding_constraints),
        created_by=actor,
        created_at=utc_now_iso(),
    )
    db.add(plan)
    db.add(AuditLog(
        id=new_id("aud"),
        event_type="plan_solved",
        actor=actor,
        entity_id=pid,
        summary=f"CP-SAT {res.solver_status} in {res.solve_time_ms:.1f}ms (gap {res.optimality_gap_pct:.2f}%): saved ${res.savings_vs_baseline_cents/100:,.2f} vs baseline, ${res.savings_vs_greedy_cents/100:,.2f} vs greedy.",
        created_at=utc_now_iso(),
    ))
    db.commit()
    db.refresh(plan)
    return plan


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    init_db()
    if settings.seed_on_startup:
        with SessionLocal() as db:
            seed_if_empty(db)
    yield


app = FastAPI(
    title="Ops Disruption Replanner API",
    version="3.0.0",
    description="Google OR-Tools CP-SAT supply-chain disruption replanning, Monte Carlo CVaR95 robustness simulation, solver-backed relaxation diagnostics, rolling-horizon wave replay, Pareto frontier sweeps, adversarial evals, and transactional dispatch outbox.",
    lifespan=lifespan,
)

if settings.allowed_origins:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.allowed_origins,
        allow_credentials=False,
        allow_methods=["GET", "POST", "PUT", "OPTIONS"],
        allow_headers=["Content-Type", "Authorization", "X-Admin-Key", "X-Actor-Name", "X-Request-Id"],
    )


@app.middleware("http")
async def security_and_observability(request: Request, call_next) -> Response:  # type: ignore[no-untyped-def]
    req_id = (request.headers.get("X-Request-Id") or f"req-{uuid.uuid4().hex[:10]}")[:64]
    t0 = time.perf_counter()
    resp = await call_next(request)
    dur = elapsed_s(t0)
    resp.headers["X-Request-Id"] = req_id
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["X-Frame-Options"] = "DENY"
    resp.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    if request.url.path != "/metrics":
        metrics_reg.observe_http(request.method, request.url.path, resp.status_code, dur)
    if not request.url.path.startswith("/assets/") and request.url.path != "/metrics":
        log_access(req_id, request.method, request.url.path, resp.status_code, dur * 1000.0)
    return resp


class IngestDisruptionBody(BaseModel):
    source_text: str = Field(..., min_length=5, max_length=2000)
    auto_replan: bool = True


class SolveWeightsBody(BaseModel):
    sla_penalty_multiplier: float = Field(default=1.0, ge=0.1, le=5.0)
    expedite_cost_multiplier: float = Field(default=1.0, ge=0.25, le=4.0)
    churn_penalty_cents: int = Field(default=18000, ge=0, le=500000)
    allow_expedited_air: bool = True
    time_limit_seconds: float = Field(default=5.0, ge=0.5, le=15.0)


@app.get("/healthz")
def healthz(db: Session = Depends(get_db)) -> dict[str, Any]:
    db.execute(text("SELECT 1"))
    return {
        "status": "ok",
        "version": "3.0.0",
        "db_dialect": DB_DIALECT,
        "solver": "ortools-cp-sat",
        "parser_mode": "openai-compatible-llm" if settings.llm_base_url else "deterministic-grounded",
        "admin_gated": bool(settings.admin_api_key),
    }


@app.get("/metrics", response_class=PlainTextResponse)
def metrics(db: Session = Depends(get_db)) -> PlainTextResponse:
    return PlainTextResponse(
        content=metrics_reg.render_prometheus(db),
        media_type="text/plain; version=0.0.4; charset=utf-8",
    )


@app.get("/api/network")
def get_network(db: Session = Depends(get_db)) -> dict[str, Any]:
    hubs_db = db.execute(select(Hub).order_by(Hub.code.asc())).scalars().all()
    arcs_db = db.execute(select(RouteArc).order_by(RouteArc.id.asc())).scalars().all()
    vehicles_db = db.execute(select(Vehicle).order_by(Vehicle.id.asc())).scalars().all()
    orders_db = db.execute(select(ShipmentOrder).order_by(ShipmentOrder.id.asc())).scalars().all()
    dis_db = db.execute(select(DisruptionEvent).order_by(DisruptionEvent.created_at.desc())).scalars().all()
    plans_db = db.execute(select(OptimizationPlan).order_by(OptimizationPlan.created_at.desc()).limit(10)).scalars().all()

    veh_data = [VehicleData(v.id, v.carrier, v.home_hub, v.mode, v.capacity_units, v.max_shift_hours, v.available, v.reefer) for v in vehicles_db]
    hub_map, arc_map = apply_disruptions(
        [HubData(h.code, h.throughput_capacity, h.congestion_delay_hours) for h in hubs_db],
        [ArcData(a.id, a.origin, a.dest, a.mode, a.carrier, a.transit_hours, a.cost_usd_cents, a.capacity_units, a.active, a.extra_delay_hours) for a in arcs_db],
        [DisruptionData(d.id, d.kind, d.affected_hub, d.affected_arc_id, d.affected_vehicle_id, d.delay_hours, d.capacity_pct_remaining, d.active, d.prompt_injection_flagged) for d in dis_db],
        vehicles=veh_data,
    )
    veh_avail = {v.id: v.available for v in veh_data}

    return {
        "db_dialect": DB_DIALECT,
        "hubs": [
            {
                "code": h.code,
                "name": h.name,
                "region": h.region,
                "lat": h.lat,
                "lon": h.lon,
                "base_capacity": h.throughput_capacity,
                "effective_capacity": hub_map[h.code].throughput_capacity,
                "congestion_delay_hours": hub_map[h.code].congestion_delay_hours,
            }
            for h in hubs_db
        ],
        "arcs": [
            {
                "id": a.id,
                "origin": a.origin,
                "dest": a.dest,
                "mode": a.mode,
                "carrier": a.carrier,
                "transit_hours": a.transit_hours,
                "cost_usd_cents": a.cost_usd_cents,
                "base_capacity": a.capacity_units,
                "effective_capacity": arc_map[a.id].capacity_units,
                "active": arc_map[a.id].active,
                "extra_delay_hours": arc_map[a.id].extra_delay_hours,
            }
            for a in arcs_db
        ],
        "vehicles": [
            {"id": v.id, "carrier": v.carrier, "home_hub": v.home_hub, "mode": v.mode, "capacity_units": v.capacity_units, "max_shift_hours": v.max_shift_hours, "available": veh_avail.get(v.id, v.available), "reefer": v.reefer}
            for v in vehicles_db
        ],
        "orders": [
            {
                "id": o.id,
                "customer": o.customer,
                "origin": o.origin,
                "dest": o.dest,
                "units": o.units,
                "priority": o.priority,
                "revenue_cents": o.revenue_cents,
                "sla_deadline_hours": o.sla_deadline_hours,
                "late_penalty_per_hr_cents": o.late_penalty_per_hr_cents,
                "cold_chain": o.cold_chain,
                "assigned_path": json.loads(o.assigned_path_json or "[]"),
                "assigned_arc_ids": json.loads(o.assigned_arc_ids_json or "[]"),
                "assigned_mode": o.assigned_mode,
                "assigned_eta_hours": o.assigned_eta_hours,
                "assigned_vehicle_id": o.assigned_vehicle_id,
            }
            for o in orders_db
        ],
        "disruptions": [
            {
                "id": d.id,
                "kind": d.kind,
                "severity": d.severity,
                "title": d.title,
                "source_text": d.source_text,
                "affected_hub": d.affected_hub,
                "affected_arc_id": d.affected_arc_id,
                "affected_vehicle_id": d.affected_vehicle_id,
                "delay_hours": d.delay_hours,
                "capacity_pct_remaining": d.capacity_pct_remaining,
                "citations": json.loads(d.citations_json or "[]"),
                "confidence": d.confidence,
                "prompt_injection_flagged": d.prompt_injection_flagged,
                "active": d.active,
                "created_at": d.created_at,
            }
            for d in dis_db
        ],
        "latest_plan": _serialize_plan(plans_db[0]) if plans_db else None,
        "plans": [_serialize_plan(p) for p in plans_db],
    }


@app.post("/api/disruptions/ingest", dependencies=[Depends(_require_admin)])
def ingest_disruption(
    body: IngestDisruptionBody,
    x_actor_name: str | None = Header(default=None),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    actor = _actor(x_actor_name)
    known_arcs = set(db.execute(select(RouteArc.id)).scalars().all())
    known_vehicles = set(db.execute(select(Vehicle.id)).scalars().all())
    p = parse_disruption_text(body.source_text, known_arcs, known_vehicles)

    did = new_id("dis")
    ev = DisruptionEvent(
        id=did,
        kind=p.kind,
        severity=p.severity,
        title=p.title,
        source_text=body.source_text.strip(),
        affected_hub=p.affected_hub,
        affected_arc_id=p.affected_arc_id,
        affected_vehicle_id=p.affected_vehicle_id,
        delay_hours=p.delay_hours,
        capacity_pct_remaining=p.capacity_pct_remaining,
        citations_json=json.dumps(p.citations),
        confidence=p.confidence,
        prompt_injection_flagged=p.prompt_injection_flagged,
        active=not p.prompt_injection_flagged,
        created_at=utc_now_iso(),
    )
    db.add(ev)
    db.add(AuditLog(
        id=new_id("aud"),
        event_type="disruption_quarantined" if p.prompt_injection_flagged else "disruption_ingested",
        actor=actor,
        entity_id=did,
        summary=f"{p.title} (kind={p.kind}, delay=+{p.delay_hours}h, cap={p.capacity_pct_remaining}%, injection={p.prompt_injection_flagged}).",
        created_at=utc_now_iso(),
    ))
    db.commit()

    plan_out: dict[str, Any] | None = None
    if body.auto_replan and not p.prompt_injection_flagged:
        plan = _create_draft_plan(db, SolverWeights(), actor)
        plan_out = _serialize_plan(plan)

    return {
        "disruption": {
            "id": ev.id,
            "kind": ev.kind,
            "severity": ev.severity,
            "title": ev.title,
            "prompt_injection_flagged": ev.prompt_injection_flagged,
            "active": ev.active,
            "citations": p.citations,
            "confidence": p.confidence,
            "parser_mode": p.mode,
        },
        "plan": plan_out,
    }


@app.post("/api/disruptions/{disruption_id}/toggle", dependencies=[Depends(_require_admin)])
def toggle_disruption(
    disruption_id: str,
    x_actor_name: str | None = Header(default=None),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    ev = db.get(DisruptionEvent, disruption_id)
    if ev is None:
        raise HTTPException(status_code=404, detail="disruption not found")
    if ev.prompt_injection_flagged:
        raise HTTPException(status_code=409, detail="quarantined prompt-injection alert cannot be activated automatically")
    ev.active = not ev.active
    db.add(AuditLog(
        id=new_id("aud"),
        event_type="disruption_toggled",
        actor=_actor(x_actor_name),
        entity_id=ev.id,
        summary=f"Set disruption {ev.id} active={ev.active}.",
        created_at=utc_now_iso(),
    ))
    db.commit()
    return {"id": ev.id, "active": ev.active}


@app.post("/api/plans/solve", dependencies=[Depends(_require_admin)])
def solve_plan(
    body: SolveWeightsBody,
    x_actor_name: str | None = Header(default=None),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    plan = _create_draft_plan(
        db,
        SolverWeights(
            sla_penalty_multiplier=body.sla_penalty_multiplier,
            expedite_cost_multiplier=body.expedite_cost_multiplier,
            churn_penalty_cents=body.churn_penalty_cents,
            allow_expedited_air=body.allow_expedited_air,
            time_limit_seconds=body.time_limit_seconds,
        ),
        _actor(x_actor_name),
    )
    return _serialize_plan(plan)


@app.post("/api/plans/{plan_id}/approve", dependencies=[Depends(_require_admin)])
def approve_plan(
    plan_id: str,
    x_actor_name: str | None = Header(default=None),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    plan = db.get(OptimizationPlan, plan_id)
    if plan is None:
        raise HTTPException(status_code=404, detail="plan not found")
    if plan.status != "draft":
        raise HTTPException(status_code=409, detail=f"cannot approve plan in status '{plan.status}'")
    if plan.solver_status not in ("OPTIMAL", "FEASIBLE"):
        raise HTTPException(status_code=409, detail="cannot approve infeasible plan")

    actor = _actor(x_actor_name)
    assignments = json.loads(plan.assignments_json or "[]")
    orders_by_id = {o.id: o for o in db.execute(select(ShipmentOrder)).scalars().all()}
    for a in assignments:
        o = orders_by_id.get(a["order_id"])
        if o is None:
            continue
        if a["status"] != "deferred":
            o.assigned_path_json = json.dumps(a["hubs"])
            o.assigned_arc_ids_json = json.dumps(a["arc_ids"])
            o.assigned_mode = a["mode"]
            o.assigned_eta_hours = a["eta_hours"]
            o.assigned_vehicle_id = a.get("vehicle_id", "")

    plan.status = "approved"
    plan.approved_by = actor
    _enqueue_outbox(
        db,
        plan_id=plan.id,
        event_type="dispatch.plan_approved",
        payload={
            "plan_id": plan.id,
            "actor": actor,
            "solver_status": plan.solver_status,
            "orders_rerouted": plan.orders_rerouted,
            "savings_vs_baseline_cents": plan.savings_vs_baseline_cents,
            "assignments": [
                {
                    "order_id": a["order_id"],
                    "status": a["status"],
                    "hubs": a["hubs"],
                    "mode": a["mode"],
                    "vehicle_id": a.get("vehicle_id", ""),
                    "eta_hours": a["eta_hours"],
                }
                for a in assignments
                if a.get("changed") or a.get("status") == "deferred"
            ],
        },
    )
    db.add(AuditLog(
        id=new_id("aud"),
        event_type="plan_approved",
        actor=actor,
        entity_id=plan.id,
        summary=f"Approved plan {plan.id} ({plan.orders_rerouted} rerouted, ${plan.savings_vs_baseline_cents/100:,.2f} saved vs baseline).",
        created_at=utc_now_iso(),
    ))
    db.commit()
    return _serialize_plan(plan)


@app.post("/api/plans/{plan_id}/rollback", dependencies=[Depends(_require_admin)])
def rollback_plan(
    plan_id: str,
    x_actor_name: str | None = Header(default=None),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    plan = db.get(OptimizationPlan, plan_id)
    if plan is None:
        raise HTTPException(status_code=404, detail="plan not found")
    if plan.status != "approved":
        raise HTTPException(status_code=409, detail="only approved plans can be rolled back")

    actor = _actor(x_actor_name)
    snap = json.loads(plan.previous_snapshot_json or "[]")
    orders_by_id = {o.id: o for o in db.execute(select(ShipmentOrder)).scalars().all()}
    for s in snap:
        o = orders_by_id.get(s["order_id"])
        if o is None:
            continue
        o.assigned_path_json = json.dumps(s["hubs"])
        o.assigned_arc_ids_json = json.dumps(s["arc_ids"])
        o.assigned_mode = s["mode"]
        o.assigned_eta_hours = s["eta_hours"]
        o.assigned_vehicle_id = s.get("vehicle_id", "")

    plan.status = "rolled_back"
    _enqueue_outbox(
        db,
        plan_id=plan.id,
        event_type="dispatch.plan_rolled_back",
        payload={
            "plan_id": plan.id,
            "actor": actor,
            "restored_orders": len(snap),
        },
    )
    db.add(AuditLog(
        id=new_id("aud"),
        event_type="plan_rolled_back",
        actor=actor,
        entity_id=plan.id,
        summary=f"Atomically rolled back plan {plan.id} to pre-approval route snapshot.",
        created_at=utc_now_iso(),
    ))
    db.commit()
    return _serialize_plan(plan)


class SimulateRiskBody(BaseModel):
    trials: int = Field(default=500, ge=100, le=2000)
    volatility: str = Field(default="normal")
    seed: int = Field(default=42, ge=0, le=999999)


def _sign_payload(payload_str: str) -> str:
    raw = payload_str.encode("utf-8")
    if settings.webhook_signing_secret:
        digest = hmac.new(settings.webhook_signing_secret.encode("utf-8"), raw, hashlib.sha256).hexdigest()
        return f"hmac-sha256={digest}"
    digest = hashlib.sha256(raw).hexdigest()
    return f"sha256={digest}"


def _enqueue_outbox(db: Session, plan_id: str, event_type: str, payload: dict[str, Any]) -> DispatchOutbox:
    idem_key = f"{plan_id}:{event_type}"
    existing = db.execute(select(DispatchOutbox).where(DispatchOutbox.idempotency_key == idem_key)).scalar_one_or_none()
    if existing is not None:
        return existing
    payload_str = json.dumps(payload, separators=(",", ":"), sort_keys=True)
    rec = DispatchOutbox(
        id=new_id("obx"),
        plan_id=plan_id,
        idempotency_key=idem_key,
        event_type=event_type,
        payload_json=payload_str,
        status="pending",
        attempts=0,
        signature_sha256=_sign_payload(payload_str),
        created_at=utc_now_iso(),
    )
    db.add(rec)
    return rec


def _serialize_outbox(r: DispatchOutbox) -> dict[str, Any]:
    return {
        "id": r.id,
        "plan_id": r.plan_id,
        "idempotency_key": r.idempotency_key,
        "event_type": r.event_type,
        "status": r.status,
        "attempts": r.attempts,
        "last_error": r.last_error,
        "signature_sha256": r.signature_sha256,
        "next_retry_at": r.next_retry_at,
        "created_at": r.created_at,
        "delivered_at": r.delivered_at,
        "payload": json.loads(r.payload_json or "{}"),
    }


def _attempt_outbox_delivery(db: Session, rec: DispatchOutbox, actor: str) -> dict[str, Any]:
    if rec.status == "delivered":
        return {"event": _serialize_outbox(rec), "already_delivered": True, "mode": "idempotent-noop"}

    rec.attempts += 1
    mode = "simulated-tms"
    if settings.dispatch_webhook_url:
        mode = "webhook"
        try:
            resp = httpx.post(
                settings.dispatch_webhook_url,
                content=rec.payload_json.encode("utf-8"),
                headers={
                    "Content-Type": "application/json",
                    "X-Idempotency-Key": rec.idempotency_key,
                    "X-Signature-SHA256": rec.signature_sha256,
                    "X-Event-Type": rec.event_type,
                },
                timeout=5.0,
            )
            if resp.status_code >= 300:
                raise RuntimeError(f"webhook returned HTTP {resp.status_code}")
        except Exception as exc:
            rec.last_error = str(exc)[:300]
            backoff_s = min(300, 15 * (2 ** (rec.attempts - 1)))
            rec.next_retry_at = (datetime.now(UTC) + timedelta(seconds=backoff_s)).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
            rec.status = "dead_letter" if rec.attempts >= 3 else "pending"
            db.add(AuditLog(
                id=new_id("aud"),
                event_type="outbox_delivery_failed",
                actor=actor,
                entity_id=rec.id,
                summary=f"Outbox {rec.id} attempt {rec.attempts} failed: {rec.last_error}",
                created_at=utc_now_iso(),
            ))
            db.commit()
            return {"event": _serialize_outbox(rec), "already_delivered": False, "mode": mode}

    rec.status = "delivered"
    rec.last_error = ""
    rec.next_retry_at = ""
    rec.delivered_at = utc_now_iso()
    db.add(AuditLog(
        id=new_id("aud"),
        event_type="outbox_delivered",
        actor=actor,
        entity_id=rec.id,
        summary=f"Delivered {rec.event_type} ({rec.idempotency_key}) via {mode} on attempt {rec.attempts}.",
        created_at=utc_now_iso(),
    ))
    db.commit()
    return {"event": _serialize_outbox(rec), "already_delivered": False, "mode": mode}


@app.post("/api/plans/{plan_id}/simulate")
def simulate_plan_risk(
    plan_id: str,
    body: SimulateRiskBody,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    plan = db.get(OptimizationPlan, plan_id)
    if plan is None:
        raise HTTPException(status_code=404, detail="plan not found")
    hubs, arcs, orders, disruptions, vehicles = _load_solver_inputs(db)
    hub_map, arc_map = apply_disruptions(hubs, arcs, disruptions, vehicles=vehicles)
    weights = json.loads(plan.weights_json or "{}")
    assignments = json.loads(plan.assignments_json or "[]")
    result = run_monte_carlo(
        assignments=assignments,
        orders=orders,
        hub_map=hub_map,
        arc_map=arc_map,
        sla_penalty_multiplier=float(weights.get("sla_penalty_multiplier", 1.0)),
        trials=body.trials,
        volatility=body.volatility,
        seed=body.seed,
    )
    metrics_reg.observe_mc_simulation()
    result["plan_id"] = plan.id
    result["deterministic_cost_cents"] = plan.optimal_cost_cents
    return result


@app.get("/api/plans/{plan_id}/diagnostics")
def plan_diagnostics(plan_id: str, db: Session = Depends(get_db)) -> dict[str, Any]:
    plan = db.get(OptimizationPlan, plan_id)
    if plan is None:
        raise HTTPException(status_code=404, detail="plan not found")
    hubs, arcs, orders, disruptions, vehicles = _load_solver_inputs(db)
    w_raw = json.loads(plan.weights_json or "{}")
    weights = SolverWeights(
        sla_penalty_multiplier=float(w_raw.get("sla_penalty_multiplier", 1.0)),
        expedite_cost_multiplier=float(w_raw.get("expedite_cost_multiplier", 1.0)),
        churn_penalty_cents=int(w_raw.get("churn_penalty_cents", 18000)),
        allow_expedited_air=bool(w_raw.get("allow_expedited_air", True)),
        time_limit_seconds=3.0,
    )
    diag = compute_relaxation_diagnostics(hubs, arcs, orders, disruptions, vehicles, weights=weights)
    diag["plan_id"] = plan.id
    return diag


@app.post("/api/scenarios/replay-wave")
def replay_wave_scenario(db: Session = Depends(get_db)) -> dict[str, Any]:
    hubs, arcs, orders, _disruptions, vehicles = _load_solver_inputs(db)
    return replay_rolling_horizon_waves(hubs, arcs, orders, vehicles)


@app.get("/api/outbox")
def list_outbox(db: Session = Depends(get_db)) -> dict[str, Any]:
    rows = db.execute(select(DispatchOutbox).order_by(DispatchOutbox.created_at.desc()).limit(100)).scalars().all()
    items = [_serialize_outbox(r) for r in rows]
    return {
        "items": items,
        "pending_count": sum(1 for i in items if i["status"] == "pending"),
        "delivered_count": sum(1 for i in items if i["status"] == "delivered"),
        "dead_letter_count": sum(1 for i in items if i["status"] == "dead_letter"),
        "webhook_configured": bool(settings.dispatch_webhook_url),
    }


@app.post("/api/outbox/{event_id}/deliver", dependencies=[Depends(_require_admin)])
def deliver_outbox(
    event_id: str,
    x_actor_name: str | None = Header(default=None),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    rec = db.get(DispatchOutbox, event_id)
    if rec is None:
        raise HTTPException(status_code=404, detail="outbox event not found")
    return _attempt_outbox_delivery(db, rec, _actor(x_actor_name))


@app.post("/api/outbox/{event_id}/retry", dependencies=[Depends(_require_admin)])
def retry_outbox(
    event_id: str,
    x_actor_name: str | None = Header(default=None),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    rec = db.get(DispatchOutbox, event_id)
    if rec is None:
        raise HTTPException(status_code=404, detail="outbox event not found")
    if rec.status == "delivered":
        return {"event": _serialize_outbox(rec), "already_delivered": True, "mode": "idempotent-noop"}
    rec.status = "pending"
    rec.next_retry_at = ""
    return _attempt_outbox_delivery(db, rec, _actor(x_actor_name))


@app.post("/api/plans/pareto")
def pareto_sweep(body: SolveWeightsBody, db: Session = Depends(get_db)) -> dict[str, Any]:
    hubs, arcs, orders, disruptions, vehicles = _load_solver_inputs(db)
    points = compute_pareto_frontier(
        hubs,
        arcs,
        orders,
        disruptions,
        vehicles=vehicles,
        churn_penalty_cents=body.churn_penalty_cents,
        expedite_cost_multiplier=body.expedite_cost_multiplier,
    )
    return {"points": points, "count": len(points)}


@app.get("/api/evals")
def get_evals() -> dict[str, Any]:
    return run_extraction_eval()


@app.get("/api/audit")
def get_audit(db: Session = Depends(get_db)) -> dict[str, Any]:
    rows = db.execute(select(AuditLog).order_by(AuditLog.created_at.desc()).limit(150)).scalars().all()
    return {
        "items": [
            {"id": r.id, "event_type": r.event_type, "actor": r.actor, "entity_id": r.entity_id, "summary": r.summary, "created_at": r.created_at}
            for r in rows
        ]
    }


@app.get("/api/export/audit.csv")
def export_audit_csv(db: Session = Depends(get_db)) -> StreamingResponse:
    rows = db.execute(select(AuditLog).order_by(AuditLog.created_at.desc()).limit(500)).scalars().all()
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["id", "created_at", "event_type", "actor", "entity_id", "summary"])
    for r in rows:
        writer.writerow([_csv_safe(r.id), _csv_safe(r.created_at), _csv_safe(r.event_type), _csv_safe(r.actor), _csv_safe(r.entity_id), _csv_safe(r.summary)])
    buf.seek(0)
    return StreamingResponse(
        iter([buf.getvalue()]),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": "attachment; filename=replanner_audit.csv"},
    )


def _find_web_dist() -> Path | None:
    for cand in (Path("../web/dist"), Path("web/dist"), Path("/app/web/dist")):
        if cand.is_dir():
            return cand.resolve()
    return None


_WEB_DIST = _find_web_dist()
if _WEB_DIST is not None:
    assets_dir = _WEB_DIST / "assets"
    if assets_dir.is_dir():
        app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

    @app.get("/{full_path:path}")
    def serve_spa(full_path: str) -> Response:
        if full_path.startswith("api/"):
            raise HTTPException(status_code=404, detail="not found")
        target = (_WEB_DIST / full_path).resolve()
        if full_path and str(target).startswith(str(_WEB_DIST) + "/") and target.is_file():
            return FileResponse(str(target))
        return FileResponse(str(_WEB_DIST / "index.html"))
