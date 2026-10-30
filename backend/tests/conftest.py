from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from jeevora.application.services import Services
from jeevora.config import Settings
from jeevora.domain.enums import Role
from jeevora.domain.tenancy import DEFAULT_ORG_ID
from jeevora.infrastructure.migrate import upgrade_schema
from jeevora.infrastructure.tenancy import scope_session
from jeevora.main import create_app
from jeevora.runtime import Runtime, build_runtime
from jeevora.security.users import UserDirectory
from tests.support import pg
from tests.support.orgs import ORG_B, add_organization

PASSWORD = "jeevora-test-password"


def make_settings(tmp_path: Path, **overrides: object) -> Settings:
    values: dict[str, object] = {
        "environment": "test",
        "database_url": f"sqlite:///{tmp_path / 'test.db'}",
        "demo_password": PASSWORD,
        "seed_enabled": False,
        "gap_enabled": False,
        "ai_enabled": True,
        "ai_provider": "template",
        "consent_mode": "off",
        "rate_limit_enabled": False,
    }
    if pg.enabled() and "database_url" not in overrides:
        # A database of its own, cloned from the migrated template, reached as the restricted application role.
        values["database_url"] = pg.role_url("jeevora_app", pg.new_database())
        values["db_require_restricted_role"] = True
    values.update(overrides)
    return Settings(_env_file=None, **values)  # type: ignore[arg-type]


@pytest.fixture(scope="session", autouse=True)
def _postgres_template() -> Iterator[None]:
    if pg.enabled():
        pg.build_template()
    yield
    if pg.enabled():
        pg.drop_all()


@pytest.fixture(autouse=True)
def _drop_postgres_databases() -> Iterator[None]:
    before = pg.created_count()
    yield
    if pg.enabled():
        pg.drop_created_since(before)


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line("markers", "postgres: needs JEEVORA_TEST_POSTGRES_URL (a PostgreSQL superuser URL)")


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    if pg.enabled():
        return
    skip = pytest.mark.skip(reason="set JEEVORA_TEST_POSTGRES_URL to run PostgreSQL tests")
    for item in items:
        if "postgres" in item.keywords:
            item.add_marker(skip)


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return make_settings(tmp_path)


@pytest.fixture
def rt(settings: Settings) -> Iterator[Runtime]:
    runtime = build_runtime(settings)
    upgrade_schema(runtime.engine)
    with scope_session(runtime.session_factory(), DEFAULT_ORG_ID) as s:
        UserDirectory(s).ensure_demo_users(runtime.clock.now())
        s.commit()
    yield runtime
    runtime.clock.reset()
    runtime.engine.dispose()


@pytest.fixture
def two_orgs(rt: Runtime) -> Runtime:
    """The default organisation plus a second one with a coordinator, a clinician and an integration identity."""
    add_organization(rt, ORG_B, "org-b", "Organisation B (synthetic)")
    now = rt.clock.now()
    with rt.session_factory() as s:
        users = UserDirectory(s)
        users.upsert("orgb-coord", "Org B Coordinator", frozenset({Role.COORDINATOR}), now, ORG_B)
        users.upsert("orgb-clin", "Org B Clinician", frozenset({Role.CLINICIAN}), now, ORG_B)
        users.upsert("orgb-integration", "Org B Integration", frozenset({Role.INTEGRATION}), now, ORG_B)
        s.commit()
    return rt


@pytest.fixture
def client(rt: Runtime) -> Iterator[TestClient]:
    with TestClient(create_app(runtime=rt)) as c:
        yield c


@contextmanager
def uow(rt: Runtime) -> Iterator[Services]:
    """A service-level unit of work (one transaction), mirroring one API request."""
    with scope_session(rt.session_factory(), DEFAULT_ORG_ID) as session:
        try:
            yield Services(session, rt)
            session.commit()
        except Exception:
            session.rollback()
            raise
