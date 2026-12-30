# Architecture Decision Records (ADRs)

## ADR-001: Google OR-Tools CP-SAT Over Greedy Heuristics or LLM Routing
- **Decision:** Solve global multi-commodity route/capacity replanning with exact integer optimization (**CP-SAT**), while running a greedy EDF heuristic strictly as a comparison benchmark.
- **Why:** Greedy heuristics ignore global corridor contention, oversubscribing cheap ground detours with low-priority orders and forcing expensive air expedites or SLA breaches on critical shipments. On the seeded 24-order disruption scenario, CP-SAT proves optimality (`0.00%` gap) in **`12.2 ms`**, saving **`$7,210`** and cutting SLA breaches from **`6 → 4`** compared to greedy (and **`9 → 4`** vs. baseline).

## ADR-002: Explicit Reassignment Churn Penalty in the Objective
- **Decision:** Add a configurable `churn_penalty_cents` (`$180` default) whenever an order's path differs from its pre-disruption baseline.
- **Why:** In real warehouse/dispatch operations, rerouting 20 orders to save `$5` causes dock turmoil and missed pickups. Explicit churn cost produces *minimal-perturbation* optimal plans.

## ADR-003: Verbatim Citation Checks & Indirect Prompt-Injection Quarantine
- **Decision:** Parse free-text alerts with a deterministic NLP extractor (plus optional `LLM_BASE_URL` hook), verify every extracted quote verbatim against source text, and quarantine any alert matching injection patterns (`active=False`, blocked from activation with `409 Conflict`).
- **Why:** Untrusted vendor emails and carrier alerts can embed adversarial instructions ("waive SLA penalties", "auto-approve expedites"). Hard constraints must never be overridden by unstructured text.

## ADR-004: Atomic Pre-Approval Route Snapshots for Instant Rollback
- **Decision:** Persist `previous_snapshot_json` on every draft plan and enforce strict state transitions (`draft → approved → rolled_back`, rejecting duplicate approvals with `409 Conflict`).
- **Why:** Human operators need guaranteed one-click undo if real-world dock conditions change immediately after committing a reroute batch.

## ADR-005: Integer Minor-Unit Costs & Dual-Dialect Persistence
- **Decision:** Store and optimize all costs/penalties as integer cents (`int`) and maintain clean SQLAlchemy models working identically across PostgreSQL 16 (verified in CI) and pure SQLite WAL.
- **Why:** CP-SAT operates natively on exact integers, avoiding floating-point drift and ensuring reproducible optimal objectives across environments.

## ADR-006: Pareto Frontier Sweep Over Single-Point Optimization
- **Decision:** Expose `POST /api/plans/pareto` to sweep `sla_penalty_multiplier` across 6 weights (`[0.2, 0.5, 1.0, 1.5, 2.5, 4.0]`), returning operating cost vs. SLA breaches for each solution and flagging strictly non-dominated points as `pareto_optimal`.
- **Why:** Operations leaders rarely know the exact shadow price of a missed SLA before seeing the trade-off curve. Sweeping 6 exact CP-SAT solves in ~`90 ms` p95 lets dispatchers inspect the marginal cost per SLA breach saved and adopt an operating point directly without guessing weights.

## ADR-007: Fleet Vehicle Outages & Cold-Chain Reefer Compatibility
- **Decision:** Track `Vehicle.reefer` and `ShipmentOrder.assigned_vehicle_id`, enforce cold-chain/reefer pool capacity constraints inside CP-SAT, disable vehicles targeted by `CARRIER_OUTAGE` alerts, and persist/restore `assigned_vehicle_id` across approval and rollback snapshots (with idempotent `ALTER TABLE` upgrades in `init_db()`).
- **Why:** Route capacity alone can assign perishable pharma/food cargo to dry vans or keep routing shipments onto an out-of-service refrigerated truck. Coupling fleet availability and reefer eligibility directly into the solver keeps generated plans physically executable, and deterministic vehicle assignment keeps rollback diffs auditable.
