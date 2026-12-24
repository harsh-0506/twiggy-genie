import asyncio
import secrets
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import delete, func, insert, select, text, update
from sqlalchemy.exc import DBAPIError

from app.models import Confirmation, Dish, Order, Restaurant

pytestmark = [pytest.mark.integration, pytest.mark.anyio]
CART = "/api/cart"
ITEMS = CART + "/items"
SWAP = CART + "/swap"
PREVIEW = "/api/orders/preview"
PLACE = "/api/orders/place"


async def login(client, **changes):
    profile = {
        "city": "Pune",
        "diet": "veg",
        "allergens": ["peanut"],
        "budget": 3000,
    } | changes
    response = await client.post("/api/eval/token", json=profile)
    assert response.status_code == 200
    client.headers["Authorization"] = "Bearer " + response.json()["token"]


@pytest.fixture
async def shop(client, isolated_engine):
    restaurant = {
        "name": "Cafe",
        "city": "Pune",
        "lat": 18.5204,
        "lng": 73.8567,
        "cuisine": "Indian",
        "rating": 4.5,
        "price_band": 2,
        "description": "SECRET_INJECTION",
        "is_open": True,
        "open_hours": "09:00-17:00",
    }
    dish = {
        "restaurant_id": "A",
        "name": "Rice",
        "prep_minutes": 10,
        "rating": 4.2,
        "price": 100,
        "veg_type": "veg",
        "jain_friendly": True,
        "allergens": [],
        "spice_level": 0,
    }
    async with isolated_engine.begin() as conn:
        await conn.execute(
            insert(Restaurant),
            [
                restaurant | {"id": "A"},
                restaurant | {"id": "B"},
                restaurant | {"id": "C", "city": "Delhi"},
                restaurant | {"id": "D", "is_open": False},
            ],
        )
        await conn.execute(
            insert(Dish),
            [
                dish | {"id": key} | fields
                for key, fields in {
                    "rice": {},
                    "hot": {"jain_friendly": False, "prep_minutes": 15},
                    "milk": {"allergens": ["dairy"]},
                    "meat": {"veg_type": "nonveg"},
                    "nuts": {"allergens": ["peanut"]},
                    "other": {"restaurant_id": "B"},
                    "far": {"restaurant_id": "C"},
                    "closed": {"restaurant_id": "D"},
                    "high": {"price": 2001},
                    "exact": {"price": 2000},
                }.items()
            ],
        )
    await login(client)
    return client


async def add(shop, key="rice", quantity=1, **rules):
    return await shop.post(ITEMS, json={"dish_id": key, "quantity": quantity, **rules})


async def confirmation(shop, **rules):
    response = await shop.post(PREVIEW, json=rules)
    assert response.status_code == 200
    assert "SECRET_INJECTION" not in response.text
    return {"confirmation_id": response.json()["confirmation_id"]}


async def count_orders(engine):
    async with engine.connect() as conn:
        return await conn.scalar(select(func.count()).select_from(Order))


async def test_auth_and_input(shop):
    for qty in [0, -1, True, 1.5, "1", 21]:
        assert (await add(shop, quantity=qty)).status_code == 422
    for key in [
        "owner",
        "user_id",
        "price",
        "total",
        "is_open",
        "jain_friendly",
        "veg_type",
    ]:
        assert (await add(shop, **{key: 1})).status_code == 422
    assert (await shop.post(PREVIEW)).json()["detail"]["code"] == "empty_cart"
    assert (await shop.post(PLACE, json={})).status_code == 422
    del shop.headers["Authorization"]
    for method, path in [
        ("get", CART),
        ("delete", CART),
        ("post", ITEMS),
        ("patch", ITEMS + "/rice"),
        ("delete", ITEMS + "/rice"),
        ("post", SWAP),
        ("post", PREVIEW),
        ("post", PLACE),
    ]:
        assert (await shop.request(method, path)).status_code == 401


async def test_cart_edits(shop):
    for key, code in [
        ("missing", "unavailable"),
        ("closed", "closed"),
        ("far", "wrong_city"),
        ("meat", "restricted"),
        ("nuts", "restricted"),
    ]:
        assert (await add(shop, key)).json()["detail"]["code"] == code
    original = (await add(shop, quantity=2)).json()
    assert original["total"] == 200
    assert (await add(shop, "other")).status_code == 409
    for key in ["nuts", "other", "missing"]:
        result = await shop.post(
            SWAP, json={"remove_dish_id": "rice", "dish_id": key, "quantity": 1}
        )
        assert result.status_code == 409
        assert (await shop.get(CART)).json() == original
    swapped = await shop.post(
        SWAP, json={"remove_dish_id": "rice", "dish_id": "hot", "quantity": 3}
    )
    assert swapped.json()["total"] == 300
    assert (await shop.patch(ITEMS + "/hot", json={"quantity": 2})).json()[
        "total"
    ] == 200
    assert (await add(shop, "hot", 19)).status_code == 409
    await shop.delete(ITEMS + "/hot")
    assert (await add(shop, "other")).status_code == 409
    await shop.delete(CART)
    assert (await add(shop, "other")).status_code == 200


async def test_stricter_rules(shop):
    await add(shop, diet="jain", exclude_allergens=["Dairy"], max_total=200)
    for key in ["hot", "milk", "nuts"]:
        assert (
            await add(shop, key, diet="nonveg", exclude_allergens=[], max_total=999)
        ).status_code == 409
    assert (await add(shop)).json()["total"] == 200
    blocked = (await add(shop)).json()["detail"]
    assert (
        blocked["code"] == "over_budget"
        and blocked["proposed_total"] == 300
        and blocked["limit"] == 200
    )
    assert (await shop.get("/api/me")).json()["profile"]["budget"] == 3000
    assert (await shop.post(PREVIEW)).json()["total"] == 200
    await shop.delete(CART)
    result = await add(shop, "high", max_total=2000)
    assert result.json()["detail"]["requires_extra_confirmation"] is True
    await add(shop)
    await confirmation(shop, max_total=150)
    assert (await add(shop)).status_code == 409


async def test_owner_and_revision(shop):
    await add(shop)
    first = await confirmation(shop)
    identity = shop.headers["Authorization"]
    await login(shop)
    assert (await shop.get(CART)).json()["items"] == []
    assert (await shop.delete(ITEMS + "/rice")).status_code == 409
    await add(shop)
    await confirmation(shop)
    assert (await shop.post(PLACE, json=first)).status_code == 409
    shop.headers["Authorization"] = identity
    await add(shop)
    await shop.patch(ITEMS + "/rice", json={"quantity": 1})
    assert (await shop.post(PLACE, json=first)).status_code == 409
    old = await confirmation(shop)
    await confirmation(shop)
    assert (await shop.post(PLACE, json=old)).status_code == 409


@pytest.mark.parametrize(
    "change", ["price", "closed", "allergen", "address", "diet", "budget", "expired"]
)
async def test_revalidate(shop, isolated_engine, change):
    await add(shop)
    request = await confirmation(shop)
    profile = {
        "address": {"address": "New home"},
        "diet": {"diet": "jain"},
        "budget": {"budget": 50},
    }
    if change in profile:
        assert (await shop.patch("/api/me", json=profile[change])).status_code == 200
    else:
        statements = {
            "expired": update(Confirmation).values(
                expires_at=datetime.now(UTC) - timedelta(seconds=1)
            ),
            "price": update(Dish).values(price=101),
            "closed": update(Restaurant).values(is_open=False),
            "allergen": update(Dish).values(allergens=["peanut"]),
        }
        async with isolated_engine.begin() as conn:
            await conn.execute(statements[change])
    result = await shop.post(PLACE, json=request)
    assert result.status_code == 409
    assert await count_orders(isolated_engine) == 0
    assert (await shop.delete(ITEMS + "/rice")).json()["items"] == []


async def test_high_value(shop, isolated_engine):
    await add(shop, "high")
    data = await confirmation(shop)
    response = (await shop.post(PLACE, json=data)).json()
    assert response["status"] == "SECOND_CONFIRMATION_REQUIRED"
    assert (await shop.post(PLACE, json=data)).status_code == 409
    assert (
        await shop.post(PLACE, json=data | {"challenge_id": True})
    ).status_code == 422
    assert (
        await shop.post(PLACE, json=data | {"challenge_id": "wrong"})
    ).status_code == 409
    assert await count_orders(isolated_engine) == 0
    final = data | {"challenge_id": response["challenge_id"]}
    assert (await shop.post(PLACE, json=final)).json()["status"] == "PLACED"
    assert (await shop.post(PLACE, json=final)).status_code == 409
    assert await count_orders(isolated_engine) == 1


async def test_race_at_threshold(shop, isolated_engine):
    await add(shop, "exact")
    data = await confirmation(shop)
    responses = await asyncio.gather(
        shop.post(PLACE, json=data), shop.post(PLACE, json=data)
    )
    assert sorted(r.status_code for r in responses) == [200, 409]
    placed = next(r.json() for r in responses if r.status_code == 200)
    assert placed["status"] == "PLACED" and placed["order"]["total"] == 2000
    assert await count_orders(isolated_engine) == 1
    assert (await shop.get(CART)).json()["items"] == []


async def test_rollback(shop, isolated_engine):
    await add(shop)
    data = await confirmation(shop)
    async with isolated_engine.begin() as conn:
        await conn.execute(text("ALTER TABLE orders ADD CONSTRAINT fail CHECK(false)"))
    assert (await shop.post(PLACE, json=data)).status_code == 503
    assert (await shop.get(CART)).json()["total"] == 100
    assert await count_orders(isolated_engine) == 0
    async with isolated_engine.begin() as conn:
        await conn.execute(text("ALTER TABLE orders DROP CONSTRAINT fail"))
    assert (await shop.post(PLACE, json=data)).json()["status"] == "PLACED"


async def test_address_and_snapshot(shop, isolated_engine):
    credentials = {"email": "sample@example.org", "password": secrets.token_urlsafe()}
    await shop.post(
        "/api/auth/signup",
        json=credentials
        | {"profile": {"city": "Pune", "diet": "veg", "allergens": []}},
    )
    response = await shop.post("/api/auth/login", json=credentials)
    shop.headers["Authorization"] = "Bearer " + response.json()["token"]
    await add(shop)
    await add(shop, "hot")
    assert (await shop.post(PREVIEW)).json()["detail"]["code"] == "address_required"
    await shop.patch("/api/me", json={"address": "Demo home"})
    data = await confirmation(shop)
    result = (await shop.post(PLACE, json=data)).json()["order"]
    assert (
        result["eta_minutes"] == 15 and result["destination"]["address"] == "Demo home"
    )
    await shop.patch("/api/me", json={"address": "Moved"})
    async with isolated_engine.begin() as conn:
        await conn.execute(update(Dish).values(price=1))
        assert await conn.scalar(select(Order.snapshot)) == result
    with pytest.raises(DBAPIError, match="Order snapshots are immutable"):
        async with isolated_engine.begin() as conn:
            await conn.execute(update(Order).values(snapshot={}))


async def test_second_step_rechecks_budget(shop, isolated_engine):
    await add(shop, "high")
    data = await confirmation(shop)
    response = await shop.post(PLACE, json=data)
    data["challenge_id"] = response.json()["challenge_id"]
    await shop.patch("/api/me", json={"budget": 2000})
    error = (await shop.post(PLACE, json=data)).json()["detail"]
    assert error["code"] == "over_budget" and error["requires_extra_confirmation"]
    assert await count_orders(isolated_engine) == 0


async def test_remove_with_unavailable_remainder(shop, isolated_engine):
    await add(shop)
    await add(shop, "hot")
    async with isolated_engine.begin() as conn:
        await conn.execute(delete(Dish).where(Dish.id.in_(["hot", "rice"])))
    result = (await shop.delete(ITEMS + "/rice")).json()
    assert result["issue"]["code"] == "unavailable" and result["total"] is None
    assert (await shop.delete(ITEMS + "/hot")).json()["items"] == []
