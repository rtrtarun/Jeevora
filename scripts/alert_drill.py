#!/usr/bin/env python3
"""Live alert drill (plan item P2.5): induce real failures and watch the real alerts fire and clear.

    python3 scripts/alert_drill.py --database-url postgresql://postgres:pw@127.0.0.1:5432/postgres

Starts an OpenTelemetry Collector and a Prometheus (Docker), a throwaway database, the API and `jeevora-worker` with
telemetry on, then:

  0. generates traffic and checks that nothing alerts while everything is healthy
  1. freezes the worker (SIGSTOP)            -> JeevoraWorkerStalled must fire, and clear when it resumes
  2. dead-letters an outbox event            -> JeevoraDeadLetters must fire, and clear when it is put back
  3. corrupts the audit chain head           -> JeevoraAuditChainBroken must fire, and clear when it is restored

It uses the rules in infra/monitoring/alerts.yml with only the waiting times shortened (every `for:` becomes 10 s and
the worker-stall window 5 m becomes 30 s), so the drill takes minutes instead of an hour. The unit tests in
alerts.test.yml (`just alerts-test`) check the real thresholds and windows. Exit status 0 only if every step behaved.
Standard library, `uv`, `docker`.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import signal
import subprocess
import sys
import tempfile
import time
import urllib.request
from contextlib import suppress
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from rollback_check import PASSWORD, ROOT, Server, admin_sql, draft_for, new_case, run, with_database  # noqa: E402

NETWORK = "jeevora-drill"
MONITORING = ROOT / "infra" / "monitoring"
PROM = "http://127.0.0.1:9099"
results: list[tuple[str, bool, str]] = []


def sh(*cmd: str) -> subprocess.CompletedProcess[str]:
    return run(list(cmd))


def alerts() -> dict[str, str]:
    """alertname -> state (pending or firing) for everything Prometheus currently holds."""
    try:
        with urllib.request.urlopen(f"{PROM}/api/v1/alerts", timeout=5) as r:
            data = json.load(r)["data"]["alerts"]
    except OSError:
        return {}
    return {a["labels"]["alertname"]: a["state"] for a in data}


def wait_for(name: str, state: str | None, timeout: float) -> float | None:
    """Seconds until `name` is firing (state='firing') or gone (state=None); None on timeout."""
    start = time.time()
    while time.time() - start < timeout:
        current = alerts().get(name)
        if (state is None and current is None) or (state is not None and current == state):
            return time.time() - start
        time.sleep(2)
    return None


def step(label: str, ok: bool, detail: str = "") -> None:
    results.append((label, ok, detail))
    print(f"  {'ok  ' if ok else 'FAIL'} {label}{(' - ' + detail) if detail else ''}", flush=True)


def drill_rules(source: str) -> str:
    shortened = re.sub(r"for: \d+[smh]", "for: 10s", source)
    return shortened.replace(
        'increase(jeevora_worker_ticks_total{service_name="jeevora-worker"}[5m])',
        'increase(jeevora_worker_ticks_total{service_name="jeevora-worker"}[30s])',
    )


def sql(url: str, statement: str) -> None:
    admin_sql(url, statement)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--database-url", required=True, help="superuser URL of a PostgreSQL server")
    args = ap.parse_args()

    work = Path(tempfile.mkdtemp(prefix="alert-drill-"))
    (work / "alerts.yml").write_text(drill_rules((MONITORING / "alerts.yml").read_text()))
    (work / "prometheus.yml").write_text(
        "global:\n  scrape_interval: 5s\n  evaluation_interval: 5s\nrule_files:\n  - /etc/prometheus/alerts.yml\n"
        "scrape_configs:\n  - job_name: otel-collector\n    honor_labels: true\n    static_configs:\n"
        '      - targets: ["collector:8889"]\n'
    )
    name = f"drill_{secrets.token_hex(4)}"
    url = with_database(args.database_url, name)
    admin_sql(args.database_url, f'CREATE DATABASE "{name}"')
    containers = ["jeevora-drill-collector", "jeevora-drill-prometheus"]
    server: Server | None = None
    worker: subprocess.Popen[bytes] | None = None
    try:
        sh("docker", "network", "create", NETWORK)
        for c in containers:
            sh("docker", "rm", "-f", c)
        started = sh(
            "docker", "run", "-d", "--rm", "--name", containers[0], "--network", NETWORK, "--network-alias", "collector",
            "-p", "127.0.0.1:4318:4318", "-v", f"{MONITORING / 'otel-collector.yaml'}:/etc/otelcol-contrib/config.yaml:ro",
            "otel/opentelemetry-collector-contrib:0.116.1",
        )  # fmt: skip
        started2 = sh(
            "docker", "run", "-d", "--rm", "--name", containers[1], "--network", NETWORK, "-p", "127.0.0.1:9099:9090",
            "-v", f"{work}:/etc/prometheus:ro", "prom/prometheus:v2.55.1", "--config.file=/etc/prometheus/prometheus.yml",
            "--storage.tsdb.path=/tmp/prom",
        )  # fmt: skip
        if started.returncode or started2.returncode:
            print(started.stderr, started2.stderr)
            return 1

        env = {
            "JEEVORA_ENVIRONMENT": "test", "JEEVORA_DATABASE_URL": url, "JEEVORA_AUTO_MIGRATE": "false",
            "JEEVORA_SEED_ENABLED": "false", "JEEVORA_GAP_ENABLED": "false", "JEEVORA_DEMO_PASSWORD": PASSWORD,
            "JEEVORA_RATE_LIMIT_ENABLED": "false", "JEEVORA_CONSENT_MODE": "off", "JEEVORA_APPLY_DB_GRANTS": "false",
            "JEEVORA_DB_REQUIRE_RESTRICTED_ROLE": "false", "JEEVORA_OTEL_ENABLED": "true",
            "JEEVORA_OTEL_ENDPOINT": "http://127.0.0.1:4318", "JEEVORA_OTEL_METRIC_INTERVAL_SECONDS": "3",
            "JEEVORA_METRICS_COLLECT_SECONDS": "3", "JEEVORA_AUDIT_VERIFY_INTERVAL_SECONDS": "10",
            "JEEVORA_OUTBOX_INLINE_DISPATCH": "false", "JEEVORA_LOG_LEVEL": "WARNING",
        }  # fmt: skip
        backend = ROOT / "backend"
        if run(["uv", "run", "--project", str(backend), "jeevora-migrate"], env=env).returncode:
            print("migration failed")
            return 1
        server = Server("drill", backend, env)
        if not server.wait():
            print(server.tail())
            return 1
        worker_bin = backend / ".venv" / "bin" / "jeevora-worker"
        worker = subprocess.Popen([str(worker_bin)], env={**os.environ, **env}, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        print("0. Healthy system: traffic, no alerts")
        for i in range(4):
            cid = new_case(server, "drill", f"SYN-DRILL-{i}")
            server.call("POST", f"/api/v1/drafts/{draft_for(server, 'drill', cid)}/approve", "coordinator1", None)
        time.sleep(35)
        firing = {n: s for n, s in alerts().items() if s == "firing"}
        step("nothing fires while healthy", not firing, str(firing))

        print("1. Freeze the worker")
        assert worker is not None
        os.kill(worker.pid, signal.SIGSTOP)
        took = wait_for("JeevoraWorkerStalled", "firing", 120)
        step("JeevoraWorkerStalled fires", took is not None, f"after {took:.0f}s" if took else "timed out")
        os.kill(worker.pid, signal.SIGCONT)
        cleared = wait_for("JeevoraWorkerStalled", None, 120)
        step("JeevoraWorkerStalled clears when the worker resumes", cleared is not None, f"after {cleared:.0f}s" if cleared else "timed out")

        print("2. Dead-letter an outbox event")
        sql(url, "UPDATE outbox_event SET status = 'DEAD_LETTER' WHERE id = (SELECT id FROM outbox_event LIMIT 1)")
        took = wait_for("JeevoraDeadLetters", "firing", 90)
        step("JeevoraDeadLetters fires", took is not None, f"after {took:.0f}s" if took else "timed out")
        sql(url, "UPDATE outbox_event SET status = 'DONE' WHERE status = 'DEAD_LETTER'")
        cleared = wait_for("JeevoraDeadLetters", None, 90)
        step("JeevoraDeadLetters clears once the event is handled", cleared is not None, f"after {cleared:.0f}s" if cleared else "timed out")

        print("3. Corrupt the audit chain")
        sql(url, "CREATE TABLE drill_backup AS SELECT * FROM audit_chain_head")
        sql(url, "UPDATE audit_chain_head SET last_hash = repeat('f', 64)")
        took = wait_for("JeevoraAuditChainBroken", "firing", 90)
        step("JeevoraAuditChainBroken fires", took is not None, f"after {took:.0f}s" if took else "timed out")
        sql(url, "UPDATE audit_chain_head h SET last_hash = b.last_hash FROM drill_backup b WHERE h.org_id = b.org_id")
        cleared = wait_for("JeevoraAuditChainBroken", None, 90)
        step("JeevoraAuditChainBroken clears once the chain verifies again", cleared is not None, f"after {cleared:.0f}s" if cleared else "timed out")
    finally:
        if worker is not None:
            with suppress(OSError):
                os.kill(worker.pid, signal.SIGCONT)
            worker.terminate()
            with suppress(subprocess.TimeoutExpired):
                worker.wait(timeout=15)
        if server is not None:
            server.stop()
            Path(server.log.name).unlink(missing_ok=True)
        for c in containers:
            sh("docker", "rm", "-f", c)
        sh("docker", "network", "rm", NETWORK)
        with suppress(SystemExit):
            admin_sql(args.database_url, f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')

    failed = [label for label, ok, _ in results if not ok]
    print("\n" + ("FAILED: " + "; ".join(failed) if failed else "All alert drill steps passed."))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
