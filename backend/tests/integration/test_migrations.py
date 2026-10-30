from pathlib import Path

import sqlalchemy as sa
from alembic import command
from sqlalchemy import Engine, create_engine

from jeevora.infrastructure.migrate import alembic_config

DEFAULT_ORG = "00000000000000000000000000000001"
V1_DEFINITION = "000000000000000000000000000000a1"


def _run(engine: Engine, action: str, revision: str) -> None:
    cfg = alembic_config()
    with engine.begin() as connection:
        cfg.attributes["connection"] = connection
        getattr(command, action)(cfg, revision)


def _legacy_database(tmp_path: Path) -> Engine:
    engine = create_engine(f"sqlite:///{tmp_path / 'legacy.db'}")
    _run(engine, "upgrade", "0001")
    with engine.begin() as c:
        c.execute(sa.text("insert into app_user values ('u', 'U', '[]', 1, '2026-01-01', '2026-01-01')"))
        c.execute(
            sa.text(
                "insert into case_record (id, synthetic_patient_id, source_system, external_event_id, received_at,"
                " status, closure_status, version, created_at, updated_at) values"
                " ('00000000000000000000000000000009', 'SYN-1', 'S', 'E', '2026-01-01', 'RESULT_RECEIVED', 'OPEN', 1,"
                " '2026-01-01', '2026-01-01')"
            )
        )
    return engine


def test_upgrade_backfills_existing_rows_to_the_default_organisation_and_definition(tmp_path: Path) -> None:
    engine = _legacy_database(tmp_path)
    _run(engine, "upgrade", "head")
    with engine.connect() as c:
        assert c.execute(sa.text("select org_id, workflow_definition_id from case_record")).one() == (
            DEFAULT_ORG,
            V1_DEFINITION,
        )
        assert c.execute(sa.text("select org_id from app_user")).scalar() == DEFAULT_ORG
        v1_stages = "select count(*) from workflow_stage where definition_id = :id"
        v1_edges = "select count(*) from workflow_transition where definition_id = :id"
        assert c.execute(sa.text(v1_stages), {"id": V1_DEFINITION}).scalar() == 19
        assert c.execute(sa.text(v1_edges), {"id": V1_DEFINITION}).scalar() == 33
        assert c.execute(sa.text("select count(*) from workflow_definition")).scalar() == 2


def test_all_migrations_are_reversible_and_repeatable(tmp_path: Path) -> None:
    engine = _legacy_database(tmp_path)
    _run(engine, "upgrade", "head")
    _run(engine, "downgrade", "0001")
    with engine.connect() as c:
        tables = {r[0] for r in c.execute(sa.text("select name from sqlite_master where type = 'table'"))}
        assert "organization" not in tables and "workflow_stage" not in tables
        columns = {r[1] for r in c.execute(sa.text("pragma table_info(case_record)"))}
        assert "org_id" not in columns and "workflow_definition_id" not in columns
        assert c.execute(sa.text("select count(*) from case_record")).scalar() == 1
    _run(engine, "upgrade", "head")
