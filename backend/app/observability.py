from __future__ import annotations

import json
import logging
import re
import threading
import time
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models import DispatchOutbox, DisruptionEvent, OptimizationPlan

_HTTP_BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0)
_SOLVE_BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0)
_ID_RE = re.compile(r"/(?:pln|dis|aud|ORD)-[a-zA-Z0-9]+")

logger = logging.getLogger("replanner.access")
if not logger.handlers:
    handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter("%(message)s"))
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    logger.propagate = False


class MetricsRegistry:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._http_total: dict[tuple[str, str, int], int] = {}
        self._http_buckets = dict.fromkeys(_HTTP_BUCKETS, 0)
        self._http_sum = 0.0
        self._http_count = 0
        self._solves: dict[str, int] = {}
        self._solve_buckets = dict.fromkeys(_SOLVE_BUCKETS, 0)
        self._solve_sum = 0.0
        self._solve_count = 0
        self._mc_simulations = 0

    def observe_mc_simulation(self) -> None:
        with self._lock:
            self._mc_simulations += 1

    def observe_http(self, method: str, path: str, status: int, duration_s: float) -> None:
        norm = "/assets/*" if path.startswith("/assets/") else _ID_RE.sub("/:id", path)
        key = (method.upper(), norm, int(status))
        with self._lock:
            self._http_total[key] = self._http_total.get(key, 0) + 1
            for b in _HTTP_BUCKETS:
                if duration_s <= b:
                    self._http_buckets[b] += 1
            self._http_sum += duration_s
            self._http_count += 1

    def observe_solve(self, solver_status: str, duration_s: float) -> None:
        with self._lock:
            self._solves[solver_status] = self._solves.get(solver_status, 0) + 1
            for b in _SOLVE_BUCKETS:
                if duration_s <= b:
                    self._solve_buckets[b] += 1
            self._solve_sum += duration_s
            self._solve_count += 1

    def render_prometheus(self, db: Session) -> str:
        lines = [
            "# HELP replanner_http_requests_total Total HTTP requests handled.",
            "# TYPE replanner_http_requests_total counter",
        ]
        with self._lock:
            for (m, p, s), c in sorted(self._http_total.items()):
                lines.append(f'replanner_http_requests_total{{method="{m}",path="{p}",status="{s}"}} {c}')
            lines.append("# HELP replanner_http_duration_seconds HTTP request latency histogram.")
            lines.append("# TYPE replanner_http_duration_seconds histogram")
            for b in _HTTP_BUCKETS:
                lines.append(f'replanner_http_duration_seconds_bucket{{le="{b}"}} {self._http_buckets[b]}')
            lines.append(f'replanner_http_duration_seconds_bucket{{le="+Inf"}} {self._http_count}')
            lines.append(f"replanner_http_duration_seconds_sum {self._http_sum:.6f}")
            lines.append(f"replanner_http_duration_seconds_count {self._http_count}")
            lines.append("# HELP replanner_solves_total Total OR-Tools CP-SAT solves by status.")
            lines.append("# TYPE replanner_solves_total counter")
            for st, c in sorted(self._solves.items()):
                lines.append(f'replanner_solves_total{{status="{st}"}} {c}')
            lines.append("# HELP replanner_solve_duration_seconds CP-SAT solver duration histogram.")
            lines.append("# TYPE replanner_solve_duration_seconds histogram")
            for b in _SOLVE_BUCKETS:
                lines.append(f'replanner_solve_duration_seconds_bucket{{le="{b}"}} {self._solve_buckets[b]}')
            lines.append(f'replanner_solve_duration_seconds_bucket{{le="+Inf"}} {self._solve_count}')
            lines.append(f"replanner_solve_duration_seconds_sum {self._solve_sum:.6f}")
            lines.append(f"replanner_solve_duration_seconds_count {self._solve_count}")

        active_dis = db.execute(select(func.count(DisruptionEvent.id)).where(DisruptionEvent.active.is_(True), DisruptionEvent.prompt_injection_flagged.is_(False))).scalar_one()
        flagged = db.execute(select(func.count(DisruptionEvent.id)).where(DisruptionEvent.prompt_injection_flagged.is_(True))).scalar_one()
        outbox_pending = db.execute(select(func.count(DispatchOutbox.id)).where(DispatchOutbox.status == "pending")).scalar_one()
        outbox_delivered = db.execute(select(func.count(DispatchOutbox.id)).where(DispatchOutbox.status == "delivered")).scalar_one()
        latest = db.execute(select(OptimizationPlan).order_by(OptimizationPlan.created_at.desc()).limit(1)).scalar_one_or_none()
        saved_usd = (latest.savings_vs_baseline_cents / 100.0) if latest else 0.0

        with self._lock:
            mc_sims = self._mc_simulations

        lines.append("# HELP replanner_active_disruptions Currently active operational disruptions.")
        lines.append("# TYPE replanner_active_disruptions gauge")
        lines.append(f"replanner_active_disruptions {active_dis}")
        lines.append("# HELP replanner_injections_quarantined Prompt-injection disruption alerts quarantined.")
        lines.append("# TYPE replanner_injections_quarantined gauge")
        lines.append(f"replanner_injections_quarantined {flagged}")
        lines.append("# HELP replanner_outbox_pending Pending transactional dispatch outbox events.")
        lines.append("# TYPE replanner_outbox_pending gauge")
        lines.append(f"replanner_outbox_pending {outbox_pending}")
        lines.append("# HELP replanner_outbox_delivered Delivered transactional dispatch outbox events.")
        lines.append("# TYPE replanner_outbox_delivered gauge")
        lines.append(f"replanner_outbox_delivered {outbox_delivered}")
        lines.append("# HELP replanner_mc_simulations_total Total Monte Carlo CVaR robustness simulations executed.")
        lines.append("# TYPE replanner_mc_simulations_total counter")
        lines.append(f"replanner_mc_simulations_total {mc_sims}")
        lines.append("# HELP replanner_latest_plan_savings_usd Dollars saved vs do-nothing baseline on latest plan.")
        lines.append("# TYPE replanner_latest_plan_savings_usd gauge")
        lines.append(f"replanner_latest_plan_savings_usd {saved_usd:.2f}")
        return "\n".join(lines) + "\n"


def log_access(req_id: str, method: str, path: str, status: int, duration_ms: float) -> None:
    payload: dict[str, Any] = {
        "ts": datetime.now(UTC).isoformat(),
        "level": "INFO" if status < 400 else ("WARNING" if status < 500 else "ERROR"),
        "request_id": req_id,
        "method": method,
        "path": path,
        "status": status,
        "duration_ms": round(duration_ms, 2),
    }
    logger.info(json.dumps(payload, separators=(",", ":")))


def elapsed_s(t0: float) -> float:
    return time.perf_counter() - t0
