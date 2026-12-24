from collections.abc import AsyncIterator
from unittest.mock import patch

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.exc import SQLAlchemyError

from app.main import app, lifespan

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
def local_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("POSTGRES_USER", "test")
    monkeypatch.setenv("POSTGRES_PASSWORD", "test")
    monkeypatch.setenv("POSTGRES_DB", "test")


@pytest.fixture
async def client() -> AsyncIterator[AsyncClient]:
    # The connectivity check uses the configured database and must stay read-only.
    with patch("app.main.OrderSimulator.run"):
        async with (
            lifespan(app),
            AsyncClient(
                transport=ASGITransport(app=app), base_url="http://test"
            ) as client,
        ):
            yield client


@pytest.mark.usefixtures("local_settings")
class TestHealth:
    async def test_health(self, client: AsyncClient) -> None:
        response = await client.get("/health")
        assert response.status_code == 200
        assert response.json() == {"status": "ok"}

    async def test_ready(self, client: AsyncClient) -> None:
        with patch("app.main.check_database") as check:
            response = await client.get("/ready")
        check.assert_awaited_once()
        assert response.status_code == 200
        assert response.json() == {"status": "ok", "database": "connected"}

    async def test_database_unavailable(self, client: AsyncClient) -> None:
        error = SQLAlchemyError("sensitive connection details")
        with patch("app.main.check_database", side_effect=error):
            response = await client.get("/ready")
        assert response.status_code == 503
        assert response.json() == {"detail": "Database unavailable"}


@pytest.mark.integration
async def test_postgres_connectivity(client: AsyncClient) -> None:
    response = await client.get("/ready")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "database": "connected"}
