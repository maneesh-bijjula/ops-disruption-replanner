from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import Boolean, Float, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


def utc_now_iso() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


class Hub(Base):
    __tablename__ = "hubs"

    code: Mapped[str] = mapped_column(String(8), primary_key=True)
    name: Mapped[str] = mapped_column(String(80), nullable=False)
    region: Mapped[str] = mapped_column(String(24), nullable=False)
    lat: Mapped[float] = mapped_column(Float, nullable=False)
    lon: Mapped[float] = mapped_column(Float, nullable=False)
    throughput_capacity: Mapped[int] = mapped_column(Integer, nullable=False, default=120)
    congestion_delay_hours: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class RouteArc(Base):
    __tablename__ = "route_arcs"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    origin: Mapped[str] = mapped_column(String(8), nullable=False, index=True)
    dest: Mapped[str] = mapped_column(String(8), nullable=False, index=True)
    mode: Mapped[str] = mapped_column(String(16), nullable=False, default="ground")  # ground, air
    carrier: Mapped[str] = mapped_column(String(40), nullable=False)
    transit_hours: Mapped[int] = mapped_column(Integer, nullable=False)
    cost_usd_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    capacity_units: Mapped[int] = mapped_column(Integer, nullable=False)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    extra_delay_hours: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class Vehicle(Base):
    __tablename__ = "vehicles"

    id: Mapped[str] = mapped_column(String(16), primary_key=True)
    carrier: Mapped[str] = mapped_column(String(40), nullable=False)
    home_hub: Mapped[str] = mapped_column(String(8), nullable=False)
    mode: Mapped[str] = mapped_column(String(16), nullable=False, default="ground")
    capacity_units: Mapped[int] = mapped_column(Integer, nullable=False)
    max_shift_hours: Mapped[int] = mapped_column(Integer, nullable=False, default=48)
    available: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    reefer: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)


class ShipmentOrder(Base):
    __tablename__ = "shipment_orders"

    id: Mapped[str] = mapped_column(String(24), primary_key=True)
    customer: Mapped[str] = mapped_column(String(80), nullable=False)
    origin: Mapped[str] = mapped_column(String(8), nullable=False)
    dest: Mapped[str] = mapped_column(String(8), nullable=False)
    units: Mapped[int] = mapped_column(Integer, nullable=False)
    priority: Mapped[str] = mapped_column(String(16), nullable=False)  # CRITICAL, HIGH, STANDARD
    revenue_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    sla_deadline_hours: Mapped[int] = mapped_column(Integer, nullable=False)
    late_penalty_per_hr_cents: Mapped[int] = mapped_column(Integer, nullable=False)
    cold_chain: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    assigned_path_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    assigned_arc_ids_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    assigned_mode: Mapped[str] = mapped_column(String(16), nullable=False, default="ground")
    assigned_eta_hours: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    assigned_vehicle_id: Mapped[str] = mapped_column(String(16), nullable=False, default="")


class DisruptionEvent(Base):
    __tablename__ = "disruption_events"

    id: Mapped[str] = mapped_column(String(24), primary_key=True)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)  # PORT_DELAY, ROAD_CLOSURE, CARRIER_OUTAGE, HUB_CONGESTION, CAPACITY_DROP
    severity: Mapped[str] = mapped_column(String(16), nullable=False)  # critical, high, medium
    title: Mapped[str] = mapped_column(String(120), nullable=False)
    source_text: Mapped[str] = mapped_column(Text, nullable=False)
    affected_hub: Mapped[str] = mapped_column(String(16), nullable=False, default="")
    affected_arc_id: Mapped[str] = mapped_column(String(32), nullable=False, default="")
    affected_vehicle_id: Mapped[str] = mapped_column(String(16), nullable=False, default="")
    delay_hours: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    capacity_pct_remaining: Mapped[int] = mapped_column(Integer, nullable=False, default=100)
    citations_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    confidence: Mapped[float] = mapped_column(Float, nullable=False, default=0.95)
    prompt_injection_flagged: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[str] = mapped_column(String(32), nullable=False, default=utc_now_iso)


class OptimizationPlan(Base):
    __tablename__ = "optimization_plans"

    id: Mapped[str] = mapped_column(String(24), primary_key=True)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="draft")  # draft, approved, rejected, rolled_back
    solver_status: Mapped[str] = mapped_column(String(24), nullable=False)  # OPTIMAL, FEASIBLE, INFEASIBLE
    solve_time_ms: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    optimality_gap_pct: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    baseline_cost_cents: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    greedy_cost_cents: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    optimal_cost_cents: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    savings_vs_baseline_cents: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    savings_vs_greedy_cents: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    sla_breaches_baseline: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    sla_breaches_greedy: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    sla_breaches_optimal: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    orders_rerouted: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    orders_dropped: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    weights_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    assignments_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    previous_snapshot_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    binding_constraints_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    created_by: Mapped[str] = mapped_column(String(64), nullable=False, default="ops-planner")
    approved_by: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    created_at: Mapped[str] = mapped_column(String(32), nullable=False, default=utc_now_iso)


class AuditLog(Base):
    __tablename__ = "audit_logs"

    id: Mapped[str] = mapped_column(String(24), primary_key=True)
    event_type: Mapped[str] = mapped_column(String(40), nullable=False)
    actor: Mapped[str] = mapped_column(String(64), nullable=False)
    entity_id: Mapped[str] = mapped_column(String(32), nullable=False, default="")
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[str] = mapped_column(String(32), nullable=False, default=utc_now_iso)


class DispatchOutbox(Base):
    __tablename__ = "dispatch_outbox"

    id: Mapped[str] = mapped_column(String(24), primary_key=True)
    plan_id: Mapped[str] = mapped_column(String(24), nullable=False, index=True)
    idempotency_key: Mapped[str] = mapped_column(String(80), nullable=False, unique=True)
    event_type: Mapped[str] = mapped_column(String(40), nullable=False)  # dispatch.plan_approved | dispatch.plan_rolled_back
    payload_json: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="pending")  # pending | delivered | dead_letter
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_error: Mapped[str] = mapped_column(Text, nullable=False, default="")
    signature_sha256: Mapped[str] = mapped_column(String(80), nullable=False, default="")
    next_retry_at: Mapped[str] = mapped_column(String(32), nullable=False, default="")
    created_at: Mapped[str] = mapped_column(String(32), nullable=False, default=utc_now_iso)
    delivered_at: Mapped[str] = mapped_column(String(32), nullable=False, default="")
