#!/usr/bin/env python3
"""Load baseline and restore drill (plan item P2.9): measure the care loop under concurrent users, then prove the data
that load produced can be backed up and restored.

    python3 scripts/load_baseline.py --database-url postgresql://postgres:pw@127.0.0.1:5432/postgres \
        [--users 8] [--duration 60] [--api-workers 2] [--pg-exec "docker exec -i -u postgres my-postgres"] \
        [--out docs/perf/baseline-DATE.json]

It creates a throwaway database, migrates it, starts the API (`--api-workers` processes) and `jeevora-worker`, drives each
virtual user through the care loop (intake, review, draft, approve and send, acknowledge, read) for `--duration`
seconds, writes percentiles per operation as JSON, and - when `--pg-exec` is given - runs the restore drill
(`infra/postgres/restore-drill.sh`) on the loaded database. Standard library only (plus `uv`, `git` and `sh`).
The numbers belong to the machine they were measured on: the JSON records it. Treat them as a baseline for comparing
later runs on the same kind of machine, not as a capacity promise.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import secrets
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import suppress
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from rollback_check import PASSWORD, ROOT, Server, admin_sql, run, with_database  # noqa: E402


class Recorder:
    def __init__(self) -> None:
        self.samples: dict[str, list[float]] = {}
        self.errors: dict[str, int] = {}
        self.codes: dict[str, dict[str, int]] = {}
        self.sli: dict[str, list[float]] = {}
        self.lock = threading.Lock()

    def add(self, name: str, seconds: float, ok: bool, code: str = "") -> None:
        with self.lock:
            self.samples.setdefault(name, []).append(seconds)
            if not ok:
                self.errors[name] = self.errors.get(name, 0) + 1
                by = self.codes.setdefault(name, {})
                by[code] = by.get(code, 0) + 1


def percentile(values: list[float], p: float) -> float:
    ordered = sorted(values)
    if not ordered:
        return 0.0
    k = (len(ordered) - 1) * p
    low = int(k)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (k - low)


def timed(rec: Recorder, server: Server, name: str, method: str, path: str, user: str, want: int, body: Any = None) -> Any:
    start = time.perf_counter()
    status, payload = server.call(method, path, user, body)
    code = str(status) if not isinstance(payload, dict) else f"{status} {payload.get('code', '')}".strip()
    rec.add(name, time.perf_counter() - start, status == want, code)
    return payload if status == want else None


def virtual_user(rec: Recorder, server: Server, uid: int, stop_at: float, counter: list[int]) -> None:
    n = 0
    while time.time() < stop_at:
        n += 1
        patient = f"SYN-LOAD-{uid}-{n}"
        created = timed(
            rec, server, "intake: create case", "POST", "/api/v1/cases", "integration1", 201,
            {"syntheticPatientId": patient, "resultCategory": "ACTIONABLE_RESULT_A", "sourceSystem": "LOAD-LAB",
             "externalEventId": f"EVT-{uid}-{n}-{secrets.token_hex(3)}"},
        )  # fmt: skip
        if not created:
            continue
        case_id = created["id"]
        timed(rec, server, "read: case list", "GET", "/api/v1/cases?size=25", "coordinator1", 200)
        draft = timed(rec, server, "draft: create", "POST", f"/api/v1/cases/{case_id}/draft-communication", "coordinator1", 201)
        approved_at = time.perf_counter()
        if draft:
            timed(rec, server, "draft: approve and send", "POST", f"/api/v1/drafts/{draft['id']}/approve", "coordinator1", 200)
        # The send is asynchronous: wait until the case has moved, and record how long that took from approval.
        detail = None
        while time.perf_counter() - approved_at < 30:
            status, payload = server.call("GET", f"/api/v1/cases/{case_id}", "coordinator1")
            if status == 200 and payload["caseView"]["status"] != "NOTIFICATION_PENDING":
                detail = payload
                break
            time.sleep(0.05)
        with rec.lock:
            rec.sli.setdefault("approval to case moved (s)", []).append(time.perf_counter() - approved_at if detail else 30.0)
        if detail:
            timed(
                rec, server, "act: record acknowledgement", "POST", f"/api/v1/cases/{case_id}/actions", "coordinator1", 200,
                {"action": "RECORD_ACKNOWLEDGEMENT", "expectedVersion": detail["caseView"]["version"], "reference": "ack:load-test"},
            )  # fmt: skip
        timed(rec, server, "read: timeline", "GET", f"/api/v1/cases/{case_id}/timeline", "coordinator1", 200)
        timed(rec, server, "read: analytics", "GET", "/api/v1/analytics/summary", "coordinator1", 200)
        counter[0] += 1


def summarise(rec: Recorder, elapsed: float) -> dict[str, Any]:
    ops = {}
    total = failed = 0
    for name, values in sorted(rec.samples.items()):
        errors = rec.errors.get(name, 0)
        total += len(values)
        failed += errors
        ops[name] = {
            "count": len(values), "errors": errors, **({"error_codes": rec.codes[name]} if errors else {}),
            "p50_ms": round(percentile(values, 0.50) * 1000, 1),
            "p95_ms": round(percentile(values, 0.95) * 1000, 1),
            "p99_ms": round(percentile(values, 0.99) * 1000, 1),
            "max_ms": round(max(values) * 1000, 1),
        }  # fmt: skip
    everything = [v for values in rec.samples.values() for v in values]
    return {
        "requests": total, "errors": failed, "error_rate": round(failed / total, 4) if total else 0,
        "requests_per_second": round(total / elapsed, 1),
        "overall": {q: round(percentile(everything, p) * 1000, 1) for q, p in (("p50_ms", 0.5), ("p95_ms", 0.95), ("p99_ms", 0.99))},
        "operations": ops,
        "sli": {
            name: {"count": len(v), "p50_s": round(percentile(v, 0.5), 3), "p95_s": round(percentile(v, 0.95), 3), "max_s": round(max(v), 3)}
            for name, v in rec.sli.items()
        },
    }  # fmt: skip


def machine() -> dict[str, Any]:
    return {
        "platform": platform.platform(), "machine": platform.machine(), "cpu_count": os.cpu_count(),
        "python": platform.python_version(),
    }  # fmt: skip


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--database-url", required=True, help="superuser URL of a PostgreSQL server")
    ap.add_argument("--users", type=int, default=8, help="concurrent virtual users")
    ap.add_argument("--duration", type=int, default=60, help="seconds of load")
    ap.add_argument("--api-workers", type=int, default=2, help="uvicorn worker processes")
    ap.add_argument("--pg-exec", help="prefix that runs PostgreSQL tools, e.g. 'docker exec -i -u postgres NAME'; enables the drill")
    ap.add_argument("--no-inline", action="store_true", help="the API does not send inline: only the worker sends (outbox path alone)")
    ap.add_argument("--out", help="write the JSON result here")
    args = ap.parse_args()

    name = f"load_{secrets.token_hex(4)}"
    url = with_database(args.database_url, name)
    admin_sql(args.database_url, f'CREATE DATABASE "{name}"')
    env = {
        "JEEVORA_ENVIRONMENT": "test", "JEEVORA_DATABASE_URL": url, "JEEVORA_AUTO_MIGRATE": "false",
        "JEEVORA_SEED_ENABLED": "false", "JEEVORA_GAP_ENABLED": "false", "JEEVORA_DEMO_PASSWORD": PASSWORD,
        "JEEVORA_RATE_LIMIT_ENABLED": "false", "JEEVORA_CONSENT_MODE": "off", "JEEVORA_APPLY_DB_GRANTS": "false",
        "JEEVORA_DB_REQUIRE_RESTRICTED_ROLE": "false", "JEEVORA_AI_PROVIDER": "template", "JEEVORA_LOG_LEVEL": "WARNING",
    }  # fmt: skip
    if args.no_inline:
        env["JEEVORA_OUTBOX_INLINE_DISPATCH"] = "false"
    backend = ROOT / "backend"
    worker: subprocess.Popen[bytes] | None = None
    server: Server | None = None
    result: dict[str, Any] = {}
    drill_ok: bool | None = None
    drill_output = ""
    try:
        migrated = run(["uv", "run", "--project", str(backend), "jeevora-migrate"], env=env)
        if migrated.returncode != 0:
            print(migrated.stderr[-600:])
            return 1
        server = Server("load", backend, env, workers=args.api_workers)
        if not server.wait():
            print(server.tail())
            return 1
        worker_log = tempfile.NamedTemporaryFile("w", prefix="load-worker-", suffix=".log", delete=True)
        worker = subprocess.Popen(
            ["uv", "run", "--project", str(backend), "jeevora-worker"], env={**os.environ, **env, "JEEVORA_LOG_LEVEL": "INFO"},
            stdout=worker_log, stderr=subprocess.STDOUT,
        )  # fmt: skip
        server.call("GET", "/api/v1/me", "coordinator1")  # warm up: creates nothing, loads code paths
        print(f"Load: {args.users} users for {args.duration}s against {args.api_workers} API process(es) + 1 worker", flush=True)
        rec, done = Recorder(), [0]
        stop_at = time.time() + args.duration
        started = time.time()
        threads = [threading.Thread(target=virtual_user, args=(rec, server, i, stop_at, done)) for i in range(args.users)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        elapsed = time.time() - started
        summary = summarise(rec, elapsed)
        # Let the worker finish whatever is still queued, then count what the run left behind.
        time.sleep(8)
        counts = run(
            ["uv", "run", "--project", str(backend), "python", "-c",
             "import sys, sqlalchemy as sa\ne = sa.create_engine(sys.argv[1])\nwith e.connect() as c:\n"
             " for t in ('case_record','outbox_event','audit_event','case_event'):\n"
             "  print(t, c.execute(sa.text(f'select count(*) from {t}')).scalar())\n"
             " print('dead_letter', c.execute(sa.text(\"select count(*) from outbox_event where status = 'DEAD_LETTER'\")).scalar())\n"
             " print('pending', c.execute(sa.text(\"select count(*) from outbox_event where status in ('PENDING','PROCESSING')\")).scalar())\n",
             url],
        )  # fmt: skip
        rows = {k: int(v) for k, v in (line.split() for line in counts.stdout.strip().splitlines())} if counts.returncode == 0 else {}
        result = {
            "measured_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "git_commit": run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT).stdout.strip(),
            "config": {"users": args.users, "duration_s": args.duration, "api_processes": args.api_workers, "worker_processes": 1,
                       "database": "postgresql (throwaway container)", "inline_outbox_dispatch": not args.no_inline},
            "machine": machine(), "care_loops_completed": done[0], "elapsed_s": round(elapsed, 1),
            "result": summary, "database_rows_after_run": rows,
        }  # fmt: skip

        if args.pg_exec:
            print("Restore drill on the loaded database", flush=True)
            env_drill = {**os.environ, "SOURCE_DB": name, "PG_EXEC": args.pg_exec, "BACKUP_DIR": tempfile.mkdtemp(prefix="drill-")}
            drill = subprocess.run(["sh", str(ROOT / "infra/postgres/restore-drill.sh")], env=env_drill, capture_output=True, text=True, check=False)
            drill_ok = drill.returncode == 0
            drill_output = (drill.stdout + drill.stderr).strip().splitlines()[-1] if (drill.stdout + drill.stderr).strip() else ""
            print(drill.stdout[-1500:], drill.stderr[-500:])
            result["restore_drill"] = {"passed": drill_ok, "summary": drill_output}
    finally:
        if worker:
            worker.terminate()
            with suppress(subprocess.TimeoutExpired):
                worker.wait(timeout=15)
        if server:
            server.stop()
            Path(server.log.name).unlink(missing_ok=True)
        with suppress(SystemExit):
            admin_sql(args.database_url, f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')

    if not result:
        return 1
    print(json.dumps(result["result"]["overall"] | {"rps": result["result"]["requests_per_second"], "errors": result["result"]["errors"]}))
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(json.dumps(result, indent=2) + "\n")
        print(f"Wrote {args.out}")
    bad = result["result"]["error_rate"] > 0.01 or drill_ok is False or rows_bad(result)
    return 1 if bad else 0


def rows_bad(result: dict[str, Any]) -> bool:
    rows = result.get("database_rows_after_run", {})
    return bool(rows.get("dead_letter", 0))


if __name__ == "__main__":
    sys.exit(main())
