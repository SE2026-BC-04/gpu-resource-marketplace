"""Shared by the Phase 2B tests whose path reads the incident fence."""

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy.engine import Engine


@pytest.fixture(autouse=True)
def at_fenced_head(r2_database: Engine, alembic_config: Config) -> None:
    """These files were written against revision 0007; the fence columns they now read are from 0013."""
    command.upgrade(alembic_config, "head")
