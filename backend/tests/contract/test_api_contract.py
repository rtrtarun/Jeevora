import re
from pathlib import Path

from alembic.autogenerate import compare_metadata
from alembic.runtime.migration import MigrationContext
from fastapi.testclient import TestClient

from jeevora.infrastructure.models import Base
from jeevora.runtime import Runtime

FRONTEND_TYPES = Path(__file__).parents[3] / "frontend" / "src" / "api" / "types.ts"
FRONTEND_CLIENT = Path(__file__).parents[3] / "frontend" / "src" / "api" / "client.ts"


def test_routes_used_by_the_frontend_exist(client: TestClient) -> None:
    paths = client.get("/openapi.json").json()["paths"]
    used = set(re.findall(r"`/api/v1(/[^`?$]*)", FRONTEND_CLIENT.read_text())) | set(
        re.findall(r"'(/[a-z/-]+)'", FRONTEND_CLIENT.read_text())
    )
    normalised = {re.sub(r"\$\{[^}]+\}", "{x}", p) for p in used}
    api_paths = {re.sub(r"\{[^}]+\}", "{x}", p.removeprefix("/api/v1")) for p in paths if p.startswith("/api/")}
    missing = {p for p in normalised if p.rstrip("/") not in {a.rstrip("/") for a in api_paths} and p != "/"}
    assert not missing, missing


def test_openapi_documents_only_the_versioned_api(client: TestClient) -> None:
    paths = client.get("/openapi.json").json()["paths"]
    api_paths = [p for p in paths if p.startswith("/api")]
    assert api_paths
    assert all(p.startswith("/api/v1/") for p in api_paths), api_paths


def test_case_view_exposes_every_field_the_frontend_reads(client: TestClient) -> None:
    schema = client.get("/openapi.json").json()["components"]["schemas"]["CaseView"]["properties"]
    ts = FRONTEND_TYPES.read_text()
    block = re.search(r"export interface CaseView \{(.*?)\n\}", ts, re.S)
    assert block
    fields = re.findall(r"^\s+(\w+)\??:", block.group(1), re.M)
    assert set(fields) <= set(schema), set(fields) - set(schema)


def test_migrations_match_the_orm_models(rt: Runtime) -> None:
    with rt.engine.connect() as conn:
        diff = compare_metadata(MigrationContext.configure(conn), Base.metadata)
    assert diff == [], diff


def test_openapi_is_disabled_in_production_like_settings(tmp_path: Path) -> None:
    from jeevora.main import create_app
    from jeevora.runtime import build_runtime
    from tests.conftest import make_settings

    rt = build_runtime(make_settings(tmp_path, docs_enabled=False))
    with TestClient(create_app(runtime=rt)) as c:
        assert c.get("/docs").status_code == 404
        assert c.get("/openapi.json").status_code == 404
