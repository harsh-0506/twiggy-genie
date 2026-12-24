from collections.abc import AsyncIterator
from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import Connection, text
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlalchemy.schema import CreateSchema, DropSchema

from app.core.config import Settings
from app.core.database import create_engine


def migrate(connection: Connection):
    config = Config(str(Path(__file__).resolve().parents[2] / "alembic.ini"))
    config.attributes["connection"] = connection
    command.upgrade(config, "head")


@pytest.fixture
async def isolated_engine(
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[AsyncEngine]:
    schema = f"test_{uuid4().hex}"
    # Every pooled connection must exclude public, even if a table is missing.
    monkeypatch.setenv("PGOPTIONS", f"-c search_path={schema}")
    engine = create_engine(Settings())
    try:
        async with engine.begin() as connection:
            await connection.execute(CreateSchema(schema))
            if await connection.scalar(text("SELECT current_schemas(false)")) != [
                schema
            ]:
                raise RuntimeError("Unsafe test search path")
            await connection.run_sync(migrate)
        try:
            yield engine
        finally:
            async with engine.begin() as connection:
                await connection.execute(DropSchema(schema, cascade=True))
    finally:
        await engine.dispose()
