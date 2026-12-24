import asyncio
import secrets
from datetime import UTC, datetime, timedelta
from hashlib import sha256

import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import ValidationError
from sqlalchemy import func, select, update

from app.main import app, lifespan
from app.models import AuthToken, User
from app.schemas import CITY_CENTRES, Evaluation, Profile

PROFILE = {"city": "Bengaluru", "diet": "veg", "allergens": ["peanut"]}


def headers(token):
    return {"Authorization": f"Bearer {token}"}


@pytest.mark.parametrize("diet", ["veg", "jain", "eggetarian", "nonveg"])
def test_diets(diet):
    assert Evaluation(**(PROFILE | {"diet": diet})).diet == diet


@pytest.mark.parametrize(
    "changes",
    [
        {"diet": "egg"},
        {"allergens": ["peanut", "unknown"]},
        {"city": "London"},
        {"budget": 0},
        {"budget": -10},
        {"budget": 1.2},
        {"budget": True},
        {"latitude": 91, "longitude": 0},
        {"latitude": 0, "longitude": -181},
        {"latitude": 1},
    ],
)
def test_invalid_profile(changes):
    with pytest.raises(ValidationError):
        Profile(**(PROFILE | changes))


def test_allergens():
    data = Evaluation(
        city=" bangalore ",
        diet="veg",
        allergens=[
            " Peanuts ",
            "EGGS",
            "tree nuts",
            "tree nut",
            "tree-nuts",
            "peanut",
            "soy",
            "dairy",
            "gluten",
            "shellfish",
        ],
    )
    assert data.city == "Bengaluru"
    assert data.allergens == [
        "peanut",
        "egg",
        "tree_nut",
        "soy",
        "dairy",
        "gluten",
        "shellfish",
    ]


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


@pytest.fixture
def credentials():
    return {"email": " Alice@Example.org ", "password": secrets.token_urlsafe(24)}


@pytest.mark.integration
@pytest.mark.anyio
class TestAuth:
    async def test_regular(self, client, credentials):
        data = credentials | {
            "profile": PROFILE | {"address": "Home", "latitude": 12, "longitude": 77}
        }
        result = await client.post("/api/auth/signup", json=data)
        assert result.status_code == 201
        assert result.json()["email"] == "alice@example.org"
        assert set(result.json()) == {"id", "email", "is_evaluation", "profile"}
        assert credentials["password"] not in result.text
        credentials["email"] = "alice@example.org"
        login = await client.post("/api/auth/login", json=credentials)
        assert login.status_code == 200
        raw = login.json()["token"]
        auth = headers(raw)
        async with app.state.session_factory() as session:
            user = await session.scalar(select(User))
            assert user.password_hash.startswith("$argon2id$")
            assert user.password_hash != credentials["password"]
            assert (
                await session.scalar(select(AuthToken.digest))
                == sha256(raw.encode()).digest()
            )
        assert (await client.get("/api/me", headers=auth)).json() == result.json()
        patch = await client.patch(
            "/api/me",
            headers=auth,
            json={"city": " pune ", "allergens": [], "budget": 300},
        )
        assert patch.status_code == 200
        profile = patch.json()["profile"]
        assert profile["city"] == "Pune" and profile["budget"] == 300
        assert profile["address"] is None
        assert profile["latitude"] is profile["longitude"] is None
        assert profile["allergens"] == []
        saved = await client.get("/api/me", headers=auth)
        assert saved.json()["profile"] == profile
        second = (await client.post("/api/auth/login", json=credentials)).json()[
            "token"
        ]
        assert (await client.post("/api/auth/logout", headers=auth)).status_code == 204
        assert (await client.get("/api/me", headers=auth)).status_code == 401
        assert (await client.get("/api/me", headers=headers(second))).status_code == 200

    async def test_eval_location_updates(self, client):
        response = await client.post("/api/eval/token", json=PROFILE)
        auth = headers(response.json()["token"])

        async def edit(**changes):
            patch = await client.patch("/api/me", headers=auth, json=changes)
            assert patch.status_code == 200
            saved = await client.get("/api/me", headers=auth)
            assert saved.json() == patch.json()
            return saved.json()["profile"]

        await edit(address="Home, Bengaluru", latitude=12.95, longitude=77.6)
        same = await edit(city=" bangalore ", budget=700)
        assert same["address"] == "Home, Bengaluru"
        assert (same["latitude"], same["longitude"]) == (12.95, 77.6)

        moved = await edit(city="Delhi", latitude=28.6, longitude=77.2)
        assert moved["address"] is None
        assert (moved["latitude"], moved["longitude"]) == (28.6, 77.2)

        replaced = await edit(city="Pune", address="Demo Lane, Pune")
        assert replaced["address"] == "Demo Lane, Pune"
        assert (replaced["latitude"], replaced["longitude"]) == CITY_CENTRES["Pune"]

        cleared = await edit(city="Delhi")
        assert cleared["address"] is None
        assert (cleared["latitude"], cleared["longitude"]) == CITY_CENTRES["Delhi"]

    async def test_concurrent_registration(self, client, credentials):
        data = credentials | {"profile": PROFILE}
        results = await asyncio.gather(
            *(
                client.post("/api/auth/signup", json=data | {"email": email})
                for email in [credentials["email"], "alice@example.org"]
            )
        )
        assert sorted(r.status_code for r in results) == [201, 409]
        for email in ["alice@example.org", "missing@example.org"]:
            response = await client.post(
                "/api/auth/login",
                json={"email": email, "password": secrets.token_hex(12)},
            )
            assert response.status_code == 401
            assert response.json() == {"detail": "Invalid email or password"}
        short = secrets.token_hex(4)
        response = await client.post(
            "/api/auth/signup", json=data | {"password": short}
        )
        assert response.status_code == 422 and short not in response.text

    async def test_eval_isolation(self, client, credentials):
        regular = await client.post(
            "/api/auth/signup", json=credentials | {"profile": PROFILE}
        )
        for extra in [
            {"email": credentials["email"]},
            {"user_id": regular.json()["id"]},
        ]:
            assert (
                await client.post("/api/eval/token", json=PROFILE | extra)
            ).status_code == 422
        users = []
        for _ in range(2):
            response = await client.post("/api/eval/token", json=PROFILE)
            assert response.status_code == 200 and set(response.json()) == {"token"}
            auth = headers(response.json()["token"])
            account = (await client.get("/api/me", headers=auth)).json()
            assert account["email"] is None and account["is_evaluation"]
            assert account["profile"] == PROFILE | {
                "address": None,
                "latitude": 12.9716,
                "longitude": 77.5946,
                "budget": 500,
            }
            users.append((auth, account))
        (a, first), (b, second) = users
        assert len({first["id"], second["id"], regular.json()["id"]}) == 3
        for key in [
            "user_id",
            "id",
            "email",
            "password_hash",
            "is_evaluation",
            "is_active",
            "token",
        ]:
            assert (
                await client.patch("/api/me", headers=a, json={key: second["id"]})
            ).status_code == 422
        assert (
            await client.patch(
                "/api/me", headers=a, json={"budget": 999, "city": "Mumbai"}
            )
        ).status_code == 200
        assert (await client.get("/api/me", headers=b)).json() == second
        own = (
            await client.get("/api/me", headers=a, params={"user_id": second["id"]})
        ).json()
        assert own["profile"]["budget"] == 999 and own["id"] == first["id"]
        assert own["profile"]["latitude"] == 19.076
        async with app.state.session_factory() as session:
            hashes = await session.scalars(
                select(User.password_hash).where(User.is_evaluation)
            )
            assert hashes.all() == [None, None]

    async def test_bad_tokens(self, client):
        for value in [
            "",
            "Basic xyz",
            "Bearer invalid",
            "Bearer " + secrets.token_urlsafe(32),
        ]:
            assert (
                await client.get(
                    "/api/me", headers={"Authorization": value} if value else {}
                )
            ).status_code == 401
        auth = headers(
            (await client.post("/api/eval/token", json=PROFILE)).json()["token"]
        )
        async with app.state.session_factory() as session:
            await session.execute(
                update(AuthToken).values(
                    expires_at=datetime.now(UTC) - timedelta(seconds=1)
                )
            )
            await session.commit()
        assert (await client.get("/api/me", headers=auth)).status_code == 401

    async def test_cities_and_limit(self, client):
        app.state.settings.eval_requests_per_minute = 6
        for city, coords in CITY_CENTRES.items():
            response = await client.post(
                "/api/eval/token", json=PROFILE | {"city": city.upper(), "budget": 750}
            )
            auth = headers(response.json()["token"])
            profile = (await client.get("/api/me", headers=auth)).json()["profile"]
            assert (profile["latitude"], profile["longitude"]) == coords
            assert profile["budget"] == 750
        assert (await client.post("/api/eval/token", json=PROFILE)).status_code == 429

    async def test_inactive_user(self, client, credentials):
        await client.post("/api/auth/signup", json=credentials | {"profile": PROFILE})
        response = await client.post("/api/auth/login", json=credentials)
        auth = headers(response.json()["token"])
        async with app.state.session_factory() as session:
            await session.execute(update(User).values(is_active=False))
            await session.commit()
        assert (await client.get("/api/me", headers=auth)).status_code == 401
        assert (
            await client.post("/api/auth/login", json=credentials)
        ).status_code == 401

    async def test_unsupported_allergen(self, client):
        result = await client.post(
            "/api/eval/token", json=PROFILE | {"allergens": ["unknown"]}
        )
        assert result.status_code == 422
        assert "Unsupported allergen" in result.text
        async with app.state.session_factory() as session:
            assert await session.scalar(select(func.count()).select_from(User)) == 0
