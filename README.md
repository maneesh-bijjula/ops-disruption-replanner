# Ops Disruption Replanner

An operational supply-chain disruption replanning platform powered by **Google OR-Tools CP-SAT** constraint optimization, **FastAPI**, **PostgreSQL 16** (with SQLite WAL fallback), and **React 19 / TypeScript / Tailwind CSS**.

Turns messy unstructured disruption reports (port strikes, road closures, carrier breakdowns) into verified structured constraints, solves **global multi-commodity fleet and corridor re-optimization** against real capacity and hub throughput limits, benchmarks **CP-SAT Optimal vs. Greedy EDF Heuristic vs. Do-Nothing Baseline**, defends against **indirect prompt injections**, and provides **human-in-the-loop (HITL) approval with atomic snapshot rollback**.

**[Open Live Demo →](https://ops-disruption-replanner.onrender.com)**

![Ops Disruption Replanner control plane showing the US 8-hub network map, disrupted corridors, CP-SAT reroutes, cost comparison, and binding constraints](docs/screenshots/console.png)

## Architecture

```mermaid
flowchart TD
    Alerts["Messy Disruption Emails & Carrier Alerts"] --> Parser["Citation-Grounded Parser & Prompt-Injection Guard"]
    Parser -- Quarantined Injection --> Block["Security Hold · Blocked from Solver (409)"]
    Parser -- Verified Constraints --> Store["Typed Ontology · PostgreSQL 16 / SQLite WAL"]
    Store --> Solver["Google OR-Tools CP-SAT Replanner · Multi-Commodity MILP"]
    Solver --> Bench["3-Way Comparison · Baseline vs Greedy EDF vs CP-SAT"]
    Bench --> Map["Interactive US Hub Network Console · SVG Reroute Overlay"]
    Map --> HITL["HITL Approval Gate · Atomic Snapshot & Instant Rollback"]
    HITL --> Audit["Immutable Audit Ledger · CSV Export & /metrics"]
```

## Console Walkthrough

| Disruption Inbox & Verbatim Source Citations |
| :---: |
| ![Unstructured disruption email parser with verified quote citations, confidence scoring, and prompt-injection quarantine presets](docs/screenshots/inbox.png) |

## Key Engineering Highlights

- **Real Google OR-Tools CP-SAT Optimization (`backend/app/solver.py`):** Formulates binary route-selection variables across enumerated ground detours and expedited air backup lanes plus explicit deferral slack. Enforces **hard directed arc capacities**, **hub throughput limits**, and **closed-corridor exclusions** while minimizing `transport + expedited_air + SLA_penalties + churn_penalty + deferral_penalty`.
- **3-Way Optimality Benchmarking:** Evaluates **Do-Nothing Baseline**, **Greedy Earliest-Deadline-First Heuristic**, and **CP-SAT Global Optimal** side by side on every disruption — reporting proven optimality gap (`0.00%`), `$` saved vs. greedy lookahead, SLA breaches avoided, and binding constraints (`≥65%` utilization).
- **Citation-Grounded Disruption Parsing & Prompt-Injection Defense (`backend/app/parser.py`):** Extracts hubs, corridors (`LAX->DFW`), fleet IDs (`V-05`), delays (`+14h`), and remaining capacity (`reduced to 55%`) with verbatim quote verification. Automatically quarantines adversarial instructions (*"waive SLA penalties"*, *"auto-approve expedites"*) so untrusted text can never mutate solver constraints.
- **Counterfactual What-If Simulator:** Tune **SLA penalty multiplier**, **expedited air cost multiplier**, **reassignment churn penalty**, and air-lane eligibility to re-solve global plans in milliseconds.
- **HITL Approval & Atomic Rollback (`backend/app/main.py`):** Persists `previous_snapshot_json` on every draft plan and enforces strict transitions (`draft → approved → rolled_back`, rejecting duplicate approvals with `409 Conflict`).
- **Dual Storage & Observability (`backend/app/db.py`, `observability.py`):** Identical SQLAlchemy models on **PostgreSQL 16** (verified in CI) and SQLite WAL, Prometheus metrics at `GET /metrics`, structured JSON access logs with `X-Request-Id`, formula-injection-safe CSV export, and optional `ADMIN_API_KEY`.

## Measured Google OR-Tools Solver Benchmarks (`backend/scripts/benchmark_solver.py`)

Measured locally on Apple M3 (`darwin/arm64`, Python 3.12, OR-Tools CP-SAT, 4 workers) under active `LAX->DFW` road closure + `+14h` / `55%` Port of LAX delay:

| Orders | Scale Factor | Status | Solve Time (ms) | Gap (%) | CP-SAT Cost ($) | Greedy Cost ($) | Saved vs Greedy ($) | SLA Breaches (Base / Greedy / Opt) |
| ---: | ---: | --- | ---: | ---: | ---: | ---: | ---: | :---: |
| `24` | `1×` | `OPTIMAL` | **`12.2`** | `0.00%` | `$114,588` | `$121,798` | **`$7,210`** | `9` / `6` / **`4`** |
| `60` | `2×` | `OPTIMAL` | **`11.5`** | `0.00%` | `$310,685` | `$312,775` | **`$2,090`** | `60` / `17` / **`16`** |
| `150` | `5×` | `OPTIMAL` | **`44.2`** | `0.00%` | `$870,282` | `$870,282` | `$0` | `150` / `42` / **`42`** |

## Production Artifacts & Engineering Decisions

- **Architecture Decision Records:** [docs/ARCHITECTURE_DECISIONS.md](docs/ARCHITECTURE_DECISIONS.md) (5 ADRs covering CP-SAT vs greedy/LLM routing, churn stability, injection quarantine, atomic rollback snapshots, and integer minor-unit costs).
- **OpenAPI 3.1 Spec:** [api/openapi.json](api/openapi.json) exported straight from FastAPI `app.openapi()`.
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
