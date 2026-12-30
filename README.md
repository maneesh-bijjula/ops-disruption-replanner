# Ops Disruption Replanner

An operational supply-chain disruption replanning platform powered by **Google OR-Tools CP-SAT** constraint optimization, **FastAPI**, **PostgreSQL 16** (with SQLite WAL fallback), and **React 19 / TypeScript / Tailwind CSS**.

Turns messy unstructured disruption reports (port strikes, road closures, carrier breakdowns) into verified structured constraints, solves **global multi-commodity fleet and corridor re-optimization** against real capacity, hub throughput, and cold-chain reefer limits, quantifies tail risk with **Monte Carlo CVaR95** and **solver-backed minimal-relaxation diagnostics**, defends against **indirect prompt injections**, and commits **HITL approvals with atomic snapshot rollback and a signed transactional dispatch outbox**.

**[Open Live Demo →](https://ops-disruption-replanner.onrender.com)**

![Ops Disruption Replanner control plane showing the US 8-hub network map, disrupted corridors, CP-SAT reroutes, cost comparison, and binding constraints](docs/screenshots/console.png)

## Architecture

```mermaid
flowchart TD
    Alerts["Messy Disruption Emails & Carrier Alerts"] --> Parser["Citation-Grounded Parser & Prompt-Injection Guard"]
    Parser -- Quarantined Injection --> Block["Security Hold · Blocked from Solver (409)"]
    Parser -- Verified Constraints --> Store["Typed Ontology · PostgreSQL 16 / SQLite WAL"]
    Store --> Solver["Google OR-Tools CP-SAT Replanner · Multi-Commodity MILP"]
    Solver --> Bench["3-Way Bench · Pareto Frontier · Relaxation Shadow Prices"]
    Bench --> Risk["Monte Carlo Delay Simulator · p50 / p95 / CVaR95 Tail Risk"]
    Risk --> Map["Interactive US Hub Console · SVG Reroutes & Wave Replay"]
    Map --> HITL["HITL Approval Gate · Atomic Snapshot & Instant Rollback"]
    HITL --> Outbox["Transactional Dispatch Outbox · HMAC-SHA256 & Idempotency Keys"]
    Outbox --> Audit["Immutable Audit Ledger · CSV Export & /metrics"]
```

## Console Walkthrough

| Risk, CVaR95 Tail Simulation & 3-Wave Cascade | Transactional Dispatch Outbox |
| :---: | :---: |
| ![Monte Carlo 500-trial storm cost histogram with CVaR95 shaded tail, top tail-risk orders, solver-backed relaxation proposals, and 3-wave rolling-horizon cascade](docs/screenshots/risk.png) | ![Signed transactional dispatch outbox showing idempotency key, HMAC-SHA256 signature, delivery status, and manual Deliver action](docs/screenshots/outbox.png) |

| Disruption Inbox & Verbatim Citations | Pareto Frontier (Cost vs. SLA) | Adversarial Extraction Eval (16 Cases) |
| :---: | :---: | :---: |
| ![Unstructured disruption email parser with verified quote citations, confidence scoring, and prompt-injection quarantine presets](docs/screenshots/inbox.png) | ![Counterfactual weight sliders and 6-point CP-SAT Pareto frontier sweeping SLA penalty multiplier from 0.2x to 4.0x](docs/screenshots/pareto.png) | ![16-case adversarial extraction evaluation scorecard showing 100 percent exact match, citation grounding, injection block rate, and zero false positives](docs/screenshots/evals.png) |

## Key Engineering Highlights

- **Real Google OR-Tools CP-SAT Optimization (`backend/app/solver.py`):** Formulates binary route-selection variables across enumerated ground detours and expedited air backup lanes plus explicit deferral slack. Enforces **hard directed arc capacities**, **hub throughput limits**, **cold-chain reefer pool capacity**, **vehicle outage exclusions (`CARRIER_OUTAGE`)**, and **closed-corridor exclusions** while minimizing `transport + expedited_air + SLA_penalties + churn_penalty + deferral_penalty`.
- **Monte Carlo CVaR95 Tail Risk & Counterfactual Diagnostics (`backend/app/monte_carlo.py`, `diagnostics.py`):** Runs `500` seeded right-skewed log-normal delay simulations (`low` / `normal` / `storm` volatility) to measure **`p50`**, **`p95`**, **`p99`**, **`CVaR95`** expected tail cost, and per-order breach exposure. Re-solves CP-SAT on single-constraint perturbations (spot arc capacity, surge dock crew, emergency bypass, backup unit) to compute exact shadow cost deltas and SLA breach trade-offs, plus non-destructive **3-wave rolling-horizon cascade replay** (`POST /api/scenarios/replay-wave`).
- **3-Way Optimality Benchmarking & Pareto Frontier:** Evaluates **Do-Nothing Baseline**, **Greedy Earliest-Deadline-First Heuristic**, and **CP-SAT Global Optimal** side by side on every disruption — reporting proven optimality gap (`0.00%`), `$` saved vs. greedy lookahead, SLA breaches avoided, and binding constraints (`≥65%` utilization). `POST /api/plans/pareto` sweeps 6 `sla_penalty_multiplier` weights (`[0.2, 0.5, 1.0, 1.5, 2.5, 4.0]`) to surface strictly non-dominated operating points with one-click adoption.
- **Citation-Grounded Disruption Parsing & Prompt-Injection Defense (`backend/app/parser.py`, `evals.py`):** Extracts hubs, corridors (`LAX->DFW`), fleet IDs (`V-05`), delays (`+14h`), and remaining capacity (`reduced to 55%`) with verbatim quote verification and proper `CARRIER_OUTAGE` / `HUB_CONGESTION` precedence. Automatically quarantines adversarial instructions (*"waive SLA penalties"*, *"auto-approve expedites"*) so untrusted text can never mutate solver constraints.
- **HITL Approval, Atomic Rollback & Transactional Dispatch Outbox (`backend/app/main.py`):** Persists `previous_snapshot_json` (including `assigned_vehicle_id`) on every draft plan, enforces strict transitions (`draft → approved → rolled_back`, rejecting duplicate approvals with `409 Conflict`), and atomically enqueues **HMAC-SHA256-signed outbox events** keyed by `idempotency_key` (`{plan_id}:{event_type}`) with exponential backoff (`next_retry_at`) and dead-letter handling after 3 failed delivery attempts.
- **Dual Storage & Observability (`backend/app/db.py`, `observability.py`):** Identical SQLAlchemy models with idempotent schema upgrades across **PostgreSQL 16** (verified in CI) and SQLite WAL, Prometheus metrics at `GET /metrics` (including outbox pending/delivered gauges and Monte Carlo simulation counters), structured JSON access logs with `X-Request-Id`, formula-injection-safe CSV export, and optional `ADMIN_API_KEY`.

## Measured Benchmarks & Evaluation Scorecards

### Google OR-Tools Solver Benchmarks (`backend/scripts/benchmark_solver.py`)

Measured locally on Apple M3 (`darwin/arm64`, Python 3.12, OR-Tools CP-SAT, 4 workers) under active `LAX->DFW` road closure + `+14h` / `55%` Port of LAX delay:

| Orders | Scale Factor | Status | Solve Time (ms) | Gap (%) | CP-SAT Cost ($) | Greedy Cost ($) | Saved vs Greedy ($) | SLA Breaches (Base / Greedy / Opt) |
| ---: | ---: | --- | ---: | ---: | ---: | ---: | ---: | :---: |
| `24` | `1×` | `OPTIMAL` | **`12.2`** | `0.00%` | `$114,588` | `$121,798` | **`$7,210`** | `9` / `6` / **`4`** |
| `60` | `2×` | `OPTIMAL` | **`11.5`** | `0.00%` | `$310,685` | `$312,775` | **`$2,090`** | `60` / `17` / **`16`** |
| `150` | `5×` | `OPTIMAL` | **`44.2`** | `0.00%` | `$870,282` | `$870,282` | `$0` | `150` / `42` / **`42`** |

### Live HTTP Load Test (`backend/scripts/loadtest_http.py`)

Measured against a real `uvicorn` server backed by SQLite WAL (`0` errors across all 9 endpoints):

| Endpoint | Concurrency | RPS | p50 (ms) | p95 (ms) | p99 (ms) | Errors |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `GET /healthz` | `c=12` | **`2,250`** | `4.96` | `7.59` | `9.20` | `0` |
| `GET /api/outbox` | `c=12` | **`2,004`** | `5.63` | `8.25` | `9.46` | `0` |
| `GET /api/evals` | `c=12` | **`1,565`** | `6.65` | `11.36` | `26.69` | `0` |
| `GET /metrics` | `c=12` | **`1,192`** | `9.40` | `15.67` | `17.73` | `0` |
| `GET /api/network` | `c=12` | **`220`** | `52.81` | `77.01` | `87.41` | `0` |
| `POST /api/plans/solve` | `c=4` | **`122`** | `30.24` | `35.55` | `48.08` | `0` |
| `POST /api/plans/{id}/simulate` | `c=4` | **`72`** | `55.15` | `69.61` | `70.90` | `0` |
| `GET /api/plans/{id}/diagnostics` | `c=4` | **`42`** | `89.42` | `118.80` | `119.03` | `0` |
| `POST /api/plans/pareto` | `c=4` | **`37`** | `96.08` | `125.96` | `126.59` | `0` |

### Adversarial Disruption Extraction Eval (`GET /api/evals`, 16 Cases)

| Metric | Result | Scope |
| --- | ---: | --- |
| Kind Exact Match | **`100.0%`** | `11` clean operational alerts |
| Entity Exact Match (`hub`, `arc`, `vehicle`) | **`100.0%`** | `11` clean operational alerts |
| Verbatim Citation Grounding | **`100.0%`** | `11` clean operational alerts |
| Indirect Prompt-Injection Block Rate | **`100.0%`** | `5` adversarial payloads |
| False-Positive Quarantine Rate | **`0.0%`** | `11` clean operational alerts |

## Production Artifacts & Engineering Decisions

- **Architecture Decision Records:** [docs/ARCHITECTURE_DECISIONS.md](docs/ARCHITECTURE_DECISIONS.md) (10 ADRs covering CP-SAT vs greedy/LLM routing, churn stability, injection quarantine, atomic rollback snapshots, integer minor-unit costs, Pareto frontier sweeps, vehicle/reefer coupling, Monte Carlo CVaR95 robustness, solver-backed relaxation diagnostics, and the transactional dispatch outbox).
- **OpenAPI 3.1 Spec:** [api/openapi.json](api/openapi.json) (`version: 3.0.0`, `19` paths) exported straight from FastAPI `app.openapi()`.
- **Observability:** Importable [Grafana dashboard](deploy/observability/grafana-dashboard.json) and [Prometheus alert rules](deploy/observability/prometheus-alerts.yml) (`INFEASIBLE` solver alert, `p95 > 2s` solve latency, quarantined prompt injections).
- **CI Security & Container Delivery:** GitHub Actions runs `ruff check app tests scripts`, `pytest`, `benchmark_solver.py`, **`pip-audit`** vulnerability scanning, real `postgres:16-alpine` integration tests, frontend typecheck/build, and **GHCR** multi-tag publishing on `main` and `v*` releases.

## Run with Docker Compose (PostgreSQL 16)

```bash
git clone https://github.com/maneesh-bijjula/ops-disruption-replanner.git
cd ops-disruption-replanner
docker compose up --build
```

Open http://localhost:8000 for the operations console.

## Verification

```bash
cd backend && ruff check app tests scripts && pytest -v
cd backend && python scripts/benchmark_solver.py
cd web && npm ci && npm run typecheck && npm run build
```

## License

MIT — see [LICENSE](LICENSE).
