import logging
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import Engine

from jeevora.config import load_settings
from jeevora.infrastructure.db import create_db_engine
from jeevora.infrastructure.roles import apply_role_grants
from jeevora.observability.logging import configure_logging

log = logging.getLogger(__name__)


def alembic_config() -> Config:
    cfg = Config()
    cfg.set_main_option("script_location", str(Path(__file__).parent / "migrations"))
    return cfg


def upgrade_schema(engine: Engine) -> None:
    """Applies all Alembic migrations using the given engine."""
    cfg = alembic_config()
    with engine.begin() as connection:
        cfg.attributes["connection"] = connection
        command.upgrade(cfg, "head")


def main() -> None:
    """Release step (`jeevora-migrate`): migrate as the schema owner, re-apply role grants, then exit."""
    settings = load_settings()
    configure_logging(settings.log_level, settings.effective_log_format, settings.environment)
    engine = create_db_engine(settings, settings.migrate_database_url)
    try:
        upgrade_schema(engine)
        if settings.apply_db_grants:
            roles = apply_role_grants(engine, settings)
            if engine.dialect.name == "postgresql":
                log.info("Database grants applied for roles: %s", ", ".join(roles) or "none found")
    finally:
        engine.dispose()
    log.info("Database schema is at head")


if __name__ == "__main__":
    main()
