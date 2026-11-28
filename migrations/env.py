"""Alembic environment: migrates the SQLite database of the application."""

from logging.config import fileConfig
from pathlib import Path
from typing import Final
from typing import Literal
from typing import Optional

from alembic import context
from alembic.autogenerate.api import AutogenContext
from sqlalchemy import DateTime

from app.config import get_settings
from app.database import create_database_engine
from app.models import Base
from app.models import UtcDateTime

config: Final = context.config
if config.config_file_name is not None and config.attributes.get("configure_logging", True):
    fileConfig(config.config_file_name, disable_existing_loggers=False)


def _database_path() -> Path:
    """Use the path passed in by the caller (tests, the app), or the one from the settings."""
    path: Final[Optional[Path]] = config.attributes.get("database_path")
    return path if path is not None else get_settings().database_path


def _render_item(type_: str, obj: object, _autogen_context: AutogenContext) -> str | Literal[False]:
    """Render application column types as plain SQLAlchemy types, so migrations never import app code."""
    if type_ == "type" and isinstance(obj, UtcDateTime):
        return f"sa.{DateTime()!r}"
    return False


def run_migrations_offline() -> None:
    context.configure(
        url=f"sqlite:///{_database_path()}",
        target_metadata=Base.metadata,
        literal_binds=True,
        render_as_batch=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    engine: Final = create_database_engine(_database_path())
    try:
        with engine.connect() as connection:
            context.configure(
                connection=connection,
                target_metadata=Base.metadata,
                render_as_batch=True,
                render_item=_render_item,
                # Our engine issues `BEGIN` itself, so DDL is transactional in
                # SQLite, too, and a failed migration leaves no half-done schema.
                transactional_ddl=True,
            )
            with context.begin_transaction():
                context.run_migrations()
    finally:
        engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
