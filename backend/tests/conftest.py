from collections.abc import AsyncIterator
from functools import partial
from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from httpx import ASGITransport, AsyncClient
from sqlalchemy import Connection, func, select, text
from sqlalchemy.ext.asyncio import AsyncEngine
from sqlalchemy.schema import CreateSchema, DropSchema

from app.core.config import Settings
from app.core.database import create_engine
from app.main import app, lifespan

# Explicit init values override both process variables and the root dotenv file.
local_settings = partial(
    Settings, groq_api_key=None, database_url=None, postgres_host="127.0.0.1"
)


@pytest.fixture(autouse=True)
def local_database(monkeypatch):
    for key in ("PGHOSTADDR", "PGSERVICE", "PGSERVICEFILE", "PGOPTIONS"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr("app.main.Settings", local_settings)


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
    engine = create_engine(local_settings())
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


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
async def client(isolated_engine):
    async with isolated_engine.connect() as scratch:
        schema = await scratch.scalar(select(func.current_schema()))
    async with (
        lifespan(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
    ):
        async with app.state.engine.connect() as connection:
            assert await connection.scalar(select(func.current_schema())) == schema
        yield client
