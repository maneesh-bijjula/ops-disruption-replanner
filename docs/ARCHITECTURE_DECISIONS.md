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
