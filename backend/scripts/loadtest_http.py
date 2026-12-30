"""Live HTTP concurrency benchmark against a real uvicorn Ops Disruption Replanner server."""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def pct(vals: list[float], p: float) -> float:
    if not vals:
        return 0.0
    s = sorted(vals)
    idx = min(len(s) - 1, max(0, int((p / 100.0) * (len(s) - 1))))
    return s[idx]


def bench(base_url: str, method: str, path: str, body: dict | None, total: int, conc: int) -> tuple[float, float, float, float, int]:
    client = httpx.Client(base_url=base_url, timeout=15.0, limits=httpx.Limits(max_connections=32, max_keepalive_connections=32))
    for _ in range(4):
        client.request(method, path, json=body)
    lats: list[float] = []
    errs = 0

    def hit(_: int) -> tuple[float, bool]:
        t0 = time.perf_counter()
        try:
            r = client.request(method, path, json=body)
            return (time.perf_counter() - t0) * 1000.0, r.status_code != 200
        except Exception:
            return (time.perf_counter() - t0) * 1000.0, True

    t_start = time.perf_counter()
    with ThreadPoolExecutor(max_workers=conc) as pool:
        for ms, failed in pool.map(hit, range(total)):
            lats.append(ms)
            if failed:
                errs += 1
    elapsed = time.perf_counter() - t_start
    client.close()
    return total / elapsed, pct(lats, 50), pct(lats, 95), pct(lats, 99), errs


def main() -> None:
    port = free_port()
    base_url = f"http://127.0.0.1:{port}"
    with tempfile.TemporaryDirectory(prefix="ops-lt-") as td:
        env = os.environ.copy()
        env["DATABASE_URL"] = f"sqlite:///{Path(td) / 'load.db'}"
        env["SEED_ON_STARTUP"] = "true"
        proc = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(port), "--log-level", "warning"],
            cwd=str(ROOT), env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        try:
            for _ in range(60):
                try:
                    if httpx.get(f"{base_url}/healthz", timeout=1.0).status_code == 200:
                        break
                except Exception:
                    time.sleep(0.15)
            else:
                raise RuntimeError("uvicorn did not become healthy")

            plan_id = httpx.get(f"{base_url}/api/network", timeout=5.0).json()["latest_plan"]["id"]
            cases = [
                ("GET", "/healthz", None, 240, 12),
                ("GET", "/api/network", None, 240, 12),
                ("GET", "/api/evals", None, 240, 12),
                ("GET", "/api/outbox", None, 240, 12),
                ("POST", "/api/plans/solve", {"sla_penalty_multiplier": 1.0, "expedite_cost_multiplier": 1.0, "churn_penalty_cents": 18000, "allow_expedited_air": True}, 48, 4),
                ("POST", "/api/plans/pareto", {"sla_penalty_multiplier": 1.0, "expedite_cost_multiplier": 1.0, "churn_penalty_cents": 18000, "allow_expedited_air": True}, 24, 4),
                ("POST", f"/api/plans/{plan_id}/simulate", {"trials": 500, "volatility": "normal", "seed": 42}, 48, 4),
                ("GET", f"/api/plans/{plan_id}/diagnostics", None, 24, 4),
                ("GET", "/metrics", None, 240, 12),
            ]
            print("| Endpoint | Concurrency | RPS | p50 (ms) | p95 (ms) | p99 (ms) | Errors |")
            print("| --- | ---: | ---: | ---: | ---: | ---: | ---: |")
            for method, path, body, total, conc in cases:
                rps, p50, p95, p99, errs = bench(base_url, method, path, body, total, conc)
                print(f"| `{method} {path}` | `c={conc}` | **{rps:.0f}** | {p50:.2f} | {p95:.2f} | {p99:.2f} | {errs} |")
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()


if __name__ == "__main__":
    main()
