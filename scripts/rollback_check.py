#!/usr/bin/env python3
"""Rollback compatibility check (plan item P2.10): does the PREVIOUS release work on the NEW schema?

Rolling back means running the old image against a database the new release has already migrated, so this script does
exactly that, in both directions, against a throwaway PostgreSQL database. Standard library plus `uv` and `git`.

    python3 scripts/rollback_check.py --database-url postgresql://postgres:pw@127.0.0.1:5432/postgres [--previous-ref REF]

Steps (each prints ok or FAIL; the exit status is 1 if any failed):
  1. migrate a new database with the CURRENT code (`jeevora-migrate`)
  2. CURRENT code creates data: a case with an approved draft waiting in the outbox, and a case with an open draft
  3. PREVIOUS code (exported from git, with its own locked dependencies) starts on that database and must: serve
     /health (and /ready when it knows how), read the cases, timeline, drafts and analytics the new code wrote, and
     do its own work (create a case, draft it, approve it, see it delivered)
  4. CURRENT code starts again (the roll-forward) and must read what the old release wrote and send what was queued

`--previous-ref` defaults to the newest `v*` tag, otherwise HEAD~1. The database is dropped afterwards.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from contextlib import suppress
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

ROOT = Path(__file__).resolve().parent.parent
PASSWORD = "rollback-check-password"
failures: list[str] = []


def report(ok: bool, what: str, detail: str = "") -> None:
    print(f"  {'ok  ' if ok else 'FAIL'} {what}{(' - ' + detail) if detail and not ok else ''}", flush=True)
    if not ok:
        failures.append(what)


def run(cmd: list[str], env: dict[str, str] | None = None, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, env={**os.environ, **(env or {})}, cwd=cwd, capture_output=True, text=True, check=False)


def with_database(url: str, name: str) -> str:
    parts = urlsplit(url)
    return urlunsplit(parts._replace(path=f"/{name}"))


def admin_sql(url: str, sql: str) -> None:
    result = run(["uv", "run", "--project", str(ROOT / "backend"), "python", "-c", _SQL, url, sql])
    if result.returncode != 0:
        raise SystemExit(f"database command failed: {result.stderr.strip()}")


_SQL = (
    "import sys, sqlalchemy as sa\n"
    "e = sa.create_engine(sys.argv[1], isolation_level='AUTOCOMMIT')\n"
    "with e.connect() as c: c.execute(sa.text(sys.argv[2]))\n"
)


class Server:
    """One API process of one release, started with that release's own virtual environment."""

    def __init__(self, label: str, project: Path, env: dict[str, str], workers: int = 1) -> None:
        self.label = label
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        self.port = sock.getsockname()[1]
        sock.close()
        self.log = tempfile.NamedTemporaryFile("w+", prefix=f"rollback-{label}-", suffix=".log", delete=False)
        self.proc = subprocess.Popen(
            ["uv", "run", "--project", str(project), "uvicorn", "jeevora.main:create_app", "--factory",
             "--host", "127.0.0.1", "--port", str(self.port), "--workers", str(workers)],
            env={**os.environ, **env}, stdout=self.log, stderr=subprocess.STDOUT,
        )  # fmt: skip
        self.base = f"http://127.0.0.1:{self.port}"

    def wait(self, seconds: float = 120) -> bool:
        deadline = time.time() + seconds
        while time.time() < deadline:
            if self.proc.poll() is not None:
                return False
            with suppress(OSError):
                if urllib.request.urlopen(f"{self.base}/health", timeout=2).status == 200:
                    return True
            time.sleep(0.5)
        return False

    def stop(self) -> None:
        self.proc.terminate()
        with suppress(subprocess.TimeoutExpired):
            self.proc.wait(timeout=15)
        if self.proc.poll() is None:
            self.proc.kill()

    def tail(self) -> str:
        self.log.flush()
        return Path(self.log.name).read_text()[-1500:]

    def call(self, method: str, path: str, user: str | None = None, body: Any = None) -> tuple[int, Any]:
        headers = {"Content-Type": "application/json"}
        if user:
            headers["Authorization"] = "Basic " + base64.b64encode(f"{user}:{PASSWORD}".encode()).decode()
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(self.base + path, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                raw = response.read()
                return response.status, (json.loads(raw) if raw else None)
        except urllib.error.HTTPError as e:
            raw = e.read()
            with suppress(ValueError):
                return e.code, json.loads(raw)
            return e.code, raw.decode(errors="replace")
        except (urllib.error.URLError, ConnectionError, TimeoutError) as e:
            return 0, {"code": f"CONNECTION {type(e).__name__}"}


def check(server: Server, what: str, method: str, path: str, user: str | None, want: int, body: Any = None) -> Any:
    status, payload = server.call(method, path, user, body)
    report(status == want, what, f"{method} {path} answered {status}: {str(payload)[:200]}")
    return payload


def new_case(server: Server, label: str, patient: str) -> str:
    body = {
        "syntheticPatientId": patient, "resultCategory": "ACTIONABLE_RESULT_A",
        "sourceSystem": "ROLLBACK-LAB", "externalEventId": f"EVT-{patient}",
    }  # fmt: skip
    created = check(server, f"{label}: create a case", "POST", "/api/v1/cases", "integration1", 201, body)
    return str((created or {}).get("id"))


def draft_for(server: Server, label: str, case_id: str) -> str:
    draft = check(
        server, f"{label}: draft a notification", "POST", f"/api/v1/cases/{case_id}/draft-communication", "coordinator1", 201
    )
    return str((draft or {}).get("id"))


def case_status(server: Server, case_id: str) -> str:
    status, payload = server.call("GET", f"/api/v1/cases/{case_id}", "coordinator1")
    return str(payload["caseView"]["status"]) if status == 200 else f"HTTP {status}"


def previous_ref(explicit: str | None) -> str:
    if explicit:
        return explicit
    tags = run(["git", "tag", "--list", "v*", "--sort=-v:refname"], cwd=ROOT).stdout.split()
    return tags[0] if tags else "HEAD~1"


def export_previous(ref: str, target: Path) -> Path:
    archive = subprocess.run(["git", "archive", ref, "backend"], cwd=ROOT, capture_output=True, check=False)
    if archive.returncode != 0:
        raise SystemExit(f"cannot export {ref}: {archive.stderr.decode().strip()}")
    subprocess.run(["tar", "-x", "-C", str(target)], input=archive.stdout, check=True)
    return target / "backend"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--database-url", required=True, help="superuser URL of a PostgreSQL server")
    parser.add_argument("--previous-ref", help="git ref of the previous release (default: newest v* tag, else HEAD~1)")
    args = parser.parse_args()

    ref = previous_ref(args.previous_ref)
    sha = run(["git", "rev-parse", "--short", ref], cwd=ROOT).stdout.strip() or ref
    print(f"Previous release: {ref} ({sha}); current code: {ROOT / 'backend'}", flush=True)
    work = Path(tempfile.mkdtemp(prefix="rollback-check-"))
    name = f"rollback_{secrets.token_hex(4)}"
    url = with_database(args.database_url, name)
    admin_sql(args.database_url, f'CREATE DATABASE "{name}"')
    servers: list[Server] = []
    base_env = {
        "JEEVORA_ENVIRONMENT": "test", "JEEVORA_DATABASE_URL": url, "JEEVORA_AUTO_MIGRATE": "false",
        "JEEVORA_SEED_ENABLED": "false", "JEEVORA_GAP_ENABLED": "false", "JEEVORA_DEMO_PASSWORD": PASSWORD,
        "JEEVORA_RATE_LIMIT_ENABLED": "false", "JEEVORA_CONSENT_MODE": "off", "JEEVORA_APPLY_DB_GRANTS": "false",
        "JEEVORA_DB_REQUIRE_RESTRICTED_ROLE": "false", "JEEVORA_AI_PROVIDER": "template",
    }  # fmt: skip
    try:
        previous = export_previous(ref, work)
        has_tolerance = "allow_newer_schema" in (previous / "src/jeevora/config.py").read_text()

        print("1. Migrate with the current code")
        migrated = run(["uv", "run", "--project", str(ROOT / "backend"), "jeevora-migrate"], env=base_env)
        report(migrated.returncode == 0, "jeevora-migrate to head", migrated.stderr[-400:])
        if migrated.returncode != 0:
            return 1

        print("2. The current code writes data (sends stay queued)")
        current = Server("current", ROOT / "backend", {**base_env, "JEEVORA_OUTBOX_INLINE_DISPATCH": "false"})
        servers.append(current)
        if not current.wait():
            report(False, "current API starts", current.tail())
            return 1
        queued_case = new_case(current, "current", "SYN-RB-1")
        queued_draft = draft_for(current, "current", queued_case)
        check(current, "current: approve (queued in the outbox)", "POST", f"/api/v1/drafts/{queued_draft}/approve", "coordinator1", 200)
        open_case = new_case(current, "current", "SYN-RB-2")
        open_draft = draft_for(current, "current", open_case)
        current.stop()

        print(f"3. The previous release ({ref}) runs on the migrated database")
        old = Server("previous", previous, base_env)
        servers.append(old)
        if not old.wait():
            report(False, "previous API starts on the new schema", old.tail())
            return 1
        report(True, "previous API starts on the new schema")
        status, body = old.call("GET", "/ready")
        if has_tolerance:
            report(status == 200, "previous /ready accepts the newer schema", str(body))
        else:
            print(f"  note /ready answered {status}: the previous release predates `allow_newer_schema`, so it cannot")
            print("       report ready on a newer schema; a rollback to it needs its readiness probe relaxed or the")
            print("       migration undone. Not counted as a failure.")
        check(old, "previous: read the case with a queued send", "GET", f"/api/v1/cases/{queued_case}", "coordinator1", 200)
        check(old, "previous: read its timeline", "GET", f"/api/v1/cases/{queued_case}/timeline", "coordinator1", 200)
        check(old, "previous: read its audit trail", "GET", f"/api/v1/cases/{queued_case}/audit", "auditor1", 200)
        listing = check(old, "previous: list cases", "GET", "/api/v1/cases?size=100", "coordinator1", 200)
        ids = {c["id"] for c in (listing or {}).get("items", [])}
        report({queued_case, open_case} <= ids, "previous: lists the cases the current code wrote")
        drafts = check(old, "previous: list pending drafts", "GET", "/api/v1/drafts", "coordinator1", 200)
        report(open_draft in {d["id"] for d in (drafts or {}).get("items", [])}, "previous: sees the open draft")
        check(old, "previous: analytics", "GET", "/api/v1/analytics/summary", "coordinator1", 200)
        own = new_case(old, "previous", "SYN-RB-3")
        own_draft = draft_for(old, "previous", own)
        approved = check(old, "previous: approve", "POST", f"/api/v1/drafts/{own_draft}/approve", "coordinator1", 200)
        report((approved or {}).get("deliveryStatus") == "DELIVERED", "previous: its own send is delivered")
        report(case_status(old, own) == "ACKNOWLEDGEMENT_PENDING", "previous: its case moved on")
        old.stop()

        print("4. Roll forward: the current code on the database the previous release used")
        forward = Server("current-again", ROOT / "backend", {**base_env, "JEEVORA_OUTBOX_INLINE_DISPATCH": "false"})
        servers.append(forward)
        if not forward.wait():
            report(False, "current API starts again", forward.tail())
            return 1
        report(case_status(forward, own) == "ACKNOWLEDGEMENT_PENDING", "current: reads the case the previous release wrote")
        drain = (
            "from jeevora.config import Settings\nfrom jeevora.runtime import build_runtime\n"
            "from jeevora.application.outbox_dispatcher import OutboxDispatcher\n"
            "from jeevora.domain.tenancy import DEFAULT_ORG_ID\n"
            "rt = build_runtime(Settings(_env_file=None))\n"
            "s = OutboxDispatcher(rt).drain(DEFAULT_ORG_ID)\nprint(s.done)\n"
        )
        drained = run(["uv", "run", "--project", str(ROOT / "backend"), "python", "-c", drain], env=base_env)
        report(drained.returncode == 0 and drained.stdout.strip().isdigit(), "current: drains the outbox after the rollback (the case check below proves the queued send went out)", drained.stderr[-300:] + drained.stdout)
        report(case_status(forward, queued_case) == "ACKNOWLEDGEMENT_PENDING", "current: that case moved on")
        forward.stop()
    finally:
        for s in servers:
            s.stop()
        with suppress(SystemExit):
            admin_sql(args.database_url, f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')
        shutil.rmtree(work, ignore_errors=True)
        for s in servers:
            Path(s.log.name).unlink(missing_ok=True)

    print(f"\n{'FAILED: ' + ', '.join(failures) if failures else 'All rollback checks passed.'}")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
