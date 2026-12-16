from alembic import context
from sqlalchemy import engine_from_config, pool

import gpu_marketplace.domain  # noqa: F401  (registers every mapping on Base.metadata)
from gpu_marketplace.common.config import Settings
from gpu_marketplace.domain.base import Base

config = context.config
settings = Settings()
target_metadata = Base.metadata


def run_migrations_offline() -> None:
    context.configure(
        url=settings.database_url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    section = config.get_section(config.config_ini_section) or {}
    section["sqlalchemy.url"] = settings.database_url
    connectable = engine_from_config(
        section,
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            compare_type=True,
        )
        try:
            with context.begin_transaction():
                context.run_migrations()
        except Exception as exc:
            _log_failure(connectable, exc)
            raise


def _log_failure(connectable, exc: Exception) -> None:  # noqa: ANN001
    """TEMPORARY diagnostic: the exception type and a sanitized head of its message, to the server log."""
    safe = "".join(ch for ch in f"{type(exc).__name__} {exc}" if ch.isalnum() or ch in " _:,.()[]-")[:900]
    try:
        with connectable.connect() as logger:
            logger.exec_driver_sql(f"DO $log$ BEGIN RAISE WARNING 'migration failed {safe}'; END $log$")
            logger.commit()
    except Exception:  # noqa: BLE001
        pass


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
