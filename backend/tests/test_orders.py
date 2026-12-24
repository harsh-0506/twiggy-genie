import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from alembic import command
from alembic.config import Config
from fastapi import FastAPI
from sqlalchemy import event, insert, select, update
from sqlalchemy.exc import DBAPIError, IntegrityError

from app.main import app, lifespan
from app.models import Order, User
from app.orders import OrderSimulator

START = datetime(2035, 1, 1, tzinfo=UTC)
ORDERS = "/api/orders"
SNAPSHOT = {
    "restaurant_id": "R001",
    "restaurant_name": "Cafe",
    "total": 200,
    "eta_minutes": 18,
    "items": [
        {
            "dish_id": "D0001",
            "name": "Rice",
            "quantity": 2,
            "unit_price": 100,
            "line_total": 200,
            "veg_type": "veg",
            "jain_friendly": True,
            "allergens": [],
            "prep_minutes": 10,
        }
    ],
}
PROFILE = {"city": "Pune", "diet": "veg", "allergens": []}


class Clock:
    now = START

    async def __call__(self, session):
        return self.now


def test_monotonic_and_configurable():
    simulator = OrderSimulator(2)
    order = Order(status="PLACED", placed_at=START)
    simulator.advance(order, START + timedelta(seconds=6))
    assert order.status == "OUT_FOR_DELIVERY"
    simulator.advance(order, START)
    assert order.status == "OUT_FOR_DELIVERY"
    simulator.advance(order, START + timedelta(seconds=8))
    simulator.advance(order, START)
    assert order.status == "DELIVERED"


@pytest.fixture
async def placed(client, isolated_engine):
    clock = Clock()
    app.state.order_simulator.clock = clock
    response = await client.post("/api/eval/token", json=PROFILE)
    client.headers["Authorization"] = "Bearer " + response.json()["token"]
    owner = UUID((await client.get("/api/me")).json()["id"])
    order_id = uuid4()
    async with isolated_engine.begin() as conn:
        await conn.execute(
            insert(Order).values(
                id=order_id,
                user_id=owner,
                revision=1,
                status="PLACED",
                snapshot=SNAPSHOT,
                placed_at=START,
            )
        )
    return clock, f"{ORDERS}/{order_id}"


@pytest.mark.integration
@pytest.mark.anyio
class TestOrders:
    async def test_transitions(self, client, placed, isolated_engine):
        clock, path = placed
        for seconds, status in [
            (0, "PLACED"),
            (29.999999, "PLACED"),
            (30, "ACCEPTED"),
            (59.999999, "ACCEPTED"),
            (60, "PREPARING"),
            (89.999999, "PREPARING"),
            (90, "OUT_FOR_DELIVERY"),
            (119.999999, "OUT_FOR_DELIVERY"),
            (120, "DELIVERED"),
            (300, "DELIVERED"),
        ]:
            clock.now = START + timedelta(seconds=seconds)
            await app.state.order_simulator.tick(app.state.session_factory)
            async with isolated_engine.connect() as conn:
                assert await conn.scalar(select(Order.status)) == status
            result = (await client.get(path)).json()
            assert result["status"] == status and result["can_cancel"] == (seconds < 60)
            assert result["items"] == SNAPSHOT["items"] and result["eta_minutes"] == 18
            assert result["total"] == 200 and result["restaurant_name"] == "Cafe"
        assert (await client.post(path + "/cancel")).status_code == 409

    @pytest.mark.parametrize("seconds", [0, 30, 59.999999])
    async def test_cancel(self, placed, client, seconds):
        clock, path = placed
        clock.now = START + timedelta(seconds=seconds)
        first = (await client.post(path + "/cancel")).json()
        assert first["status"] == "CANCELLED" and not first["can_cancel"]
        assert datetime.fromisoformat(first["cancelled_at"]) == clock.now
        clock.now += timedelta(days=1)
        await app.state.order_simulator.tick(app.state.session_factory)
        assert (await client.post(path + "/cancel")).json() == first
        assert (await client.get(path)).json() == first

    async def test_late_before_tick(self, placed, client):
        clock, path = placed
        clock.now = START + timedelta(seconds=60)
        result = await client.post(path + "/cancel")
        assert result.status_code == 409
        assert result.json()["detail"]["code"] == "cancellation_closed"
        assert (await client.get(path)).json()["status"] == "PREPARING"

    async def test_ownership(self, placed, client):
        _, path = placed
        del client.headers["Authorization"]
        for method, url in [("GET", ORDERS), ("GET", path), ("POST", path + "/cancel")]:
            assert (await client.request(method, url)).status_code == 401
        response = await client.post("/api/eval/token", json=PROFILE)
        client.headers["Authorization"] = "Bearer " + response.json()["token"]
        assert (await client.get(ORDERS)).json() == []
        for method, suffix in [("GET", ""), ("POST", "/cancel")]:
            for url in [path, f"{ORDERS}/{uuid4()}"]:
                result = await client.request(method, url + suffix)
                assert result.status_code == 404 and result.json() == {
                    "detail": "Order not found"
                }
            assert (
                await client.request(method, ORDERS + "/bad" + suffix)
            ).status_code == 422

    async def test_history(self, placed, client, isolated_engine):
        clock, path = placed
        ids = [UUID(int=1), UUID(int=2)]
        async with isolated_engine.begin() as conn:
            user_id = await conn.scalar(select(Order.user_id))
            for i, key in enumerate(ids, 2):
                await conn.execute(
                    insert(Order).values(
                        id=key,
                        user_id=user_id,
                        revision=i,
                        status="PLACED",
                        snapshot=SNAPSHOT,
                        placed_at=START + timedelta(seconds=1),
                    )
                )
        clock.now += timedelta(seconds=30)
        page = (await client.get(ORDERS, params={"limit": 2})).json()
        assert [row["order_id"] for row in page] == [str(i) for i in reversed(ids)]
        assert page[0]["status"] == "PLACED"
        last = (await client.get(ORDERS, params={"offset": 2})).json()
        assert (
            last == [(await client.get(path)).json()]
            and last[0]["status"] == "ACCEPTED"
        )
        for params in [{"limit": 0}, {"limit": 51}, {"offset": -1}, {"offset": 10001}]:
            assert (await client.get(ORDERS, params=params)).status_code == 422

    async def test_cancellation_holds_lock(self, placed, client, isolated_engine):
        clock, path = placed
        locked, release = asyncio.Event(), asyncio.Event()

        async def pause_after_lock(session):
            locked.set()
            await release.wait()
            return START + timedelta(seconds=59)

        app.state.order_simulator.clock = pause_after_lock
        async with asyncio.timeout(5):
            request = asyncio.create_task(client.post(path + "/cancel"))
            await locked.wait()
            clock.now = START + timedelta(seconds=60)
            simulator = OrderSimulator(30, clock)
            await simulator.tick(app.state.session_factory)
            release.set()
            assert (await request).json()["status"] == "CANCELLED"
            await simulator.tick(app.state.session_factory)
        async with isolated_engine.connect() as conn:
            assert await conn.scalar(select(Order.status)) == "CANCELLED"

    async def test_recheck_after_wait(self, placed, client, isolated_engine):
        clock, path = placed
        clock.now = START + timedelta(seconds=59)
        waiting = asyncio.Event()

        def observe(connection, cursor, sql, *args):
            if "FOR UPDATE" in sql and "orders" in sql:
                waiting.set()

        engine = app.state.engine.sync_engine
        event.listen(engine, "before_cursor_execute", observe)
        try:
            async with asyncio.timeout(5):
                async with isolated_engine.begin() as conn:
                    await conn.execute(select(Order.id).with_for_update())
                    request = asyncio.create_task(client.post(path + "/cancel"))
                    await waiting.wait()
                    clock.now = START + timedelta(seconds=60)
                assert (await request).status_code == 409
        finally:
            event.remove(engine, "before_cursor_execute", observe)
        assert (await client.get(path)).json()["status"] == "PREPARING"

    async def test_restart(self, isolated_engine, monkeypatch):
        clock = Clock()
        async with isolated_engine.begin() as conn:
            owner = uuid4()
            await conn.execute(insert(User).values(id=owner, is_evaluation=True))
            await conn.execute(
                insert(Order).values(
                    user_id=owner,
                    revision=1,
                    status="PLACED",
                    snapshot=SNAPSHOT,
                    placed_at=START,
                )
            )
        tick = OrderSimulator.tick
        finished = asyncio.Event()

        async def observe_tick(self, sessions):
            self.clock = clock
            await tick(self, sessions)
            finished.set()

        monkeypatch.setattr(OrderSimulator, "tick", observe_tick)
        for seconds, status in [
            (30, "ACCEPTED"),
            (95, "OUT_FOR_DELIVERY"),
            (500, "DELIVERED"),
        ]:
            finished.clear()
            clock.now = START + timedelta(seconds=seconds)
            async with lifespan(FastAPI()):
                await asyncio.wait_for(finished.wait(), 5)
            async with isolated_engine.connect() as conn:
                assert await conn.scalar(select(Order.status)) == status

    async def test_migration(self, isolated_engine):
        def migrate(connection, direction, target):
            config = Config(str(Path(__file__).resolve().parents[2] / "alembic.ini"))
            config.attributes["connection"] = connection
            direction(config, target)

        owner, key = uuid4(), uuid4()
        values = {
            "id": key,
            "user_id": owner,
            "revision": 1,
            "placed_at": START,
            "status": "PLACED",
            "snapshot": SNAPSHOT,
        }
        async with isolated_engine.begin() as conn:
            await conn.run_sync(migrate, command.downgrade, "19a2de0c0e63")
            await conn.execute(insert(User).values(id=owner, is_evaluation=True))
            await conn.execute(insert(Order).values(**values))
            await conn.run_sync(migrate, command.upgrade, "head")
            row = (await conn.execute(select(Order))).mappings().one()
            assert dict(row) == values | {"cancelled_at": None}
            await conn.execute(update(Order).values(status="ACCEPTED"))
        with pytest.raises(DBAPIError, match="Order snapshots are immutable"):
            async with isolated_engine.begin() as conn:
                await conn.execute(update(Order).values(snapshot={}))
        with pytest.raises(IntegrityError, match="one_order_per_cart_revision"):
            async with isolated_engine.begin() as conn:
                await conn.execute(insert(Order).values(**(values | {"id": uuid4()})))
        with pytest.raises(IntegrityError, match="placed_only"):
            async with isolated_engine.begin() as conn:
                await conn.run_sync(migrate, command.downgrade, "19a2de0c0e63")
        async with isolated_engine.connect() as conn:
            assert await conn.scalar(select(Order.status)) == "ACCEPTED"
