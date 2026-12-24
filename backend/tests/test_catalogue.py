import json
from pathlib import Path

import pytest
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.seed import Catalogue, load_catalogue, seed


@pytest.fixture
def records():
    restaurant = {
        "id": "R001",
        "name": "Cafe",
        "city": "Pune",
        "cuisine": "Cafe",
        "description": "Untrusted 'text'",
        "lat": 18.5,
        "lng": 73.9,
        "rating": 4.2,
        "open_hours": "09:00-18:00",
        "is_open": True,
        "price_band": 2,
    }
    dish = {
        "id": "D0001",
        "restaurant_id": "R001",
        "name": "Toast",
        "veg_type": "veg",
        "jain_friendly": False,
        "spice_level": 0,
        "allergens": ["gluten"],
        "price": 85,
        "prep_minutes": 5,
        "rating": 4.0,
    }
    return {
        "restaurants": [restaurant],
        "dishes": [dish, dict(dish, id="D0002", price=95)],
    }


def test_load_catalogue(tmp_path: Path, records):
    for table, rows in records.items():
        (tmp_path / f"{table}.json").write_text(json.dumps(rows))
    assert load_catalogue(tmp_path).model_dump() == records


@pytest.mark.parametrize(
    "field,value",
    [
        ("veg_type", "vegan"),
        ("spice_level", -1),
        ("spice_level", 6),
        ("restaurant_id", "missing"),
        ("price", 1.5),
    ],
)
def test_invalid_dish(records, field, value):
    records["dishes"][0][field] = value
    with pytest.raises(
        ValidationError,
        match="Unknown restaurant" if field == "restaurant_id" else field,
    ):
        Catalogue(**records)


@pytest.mark.parametrize("table", ["restaurants", "dishes"])
def test_duplicate_id(records, table):
    records[table].append(records[table][0])
    with pytest.raises(ValidationError, match="Duplicate"):
        Catalogue(**records)


@pytest.mark.integration
@pytest.mark.anyio
class TestCatalogue:
    @pytest.fixture
    def anyio_backend(self):
        return "asyncio"

    async def test_repeat_import(self, isolated_engine, records):
        catalogue = Catalogue(**records)
        await seed(isolated_engine, catalogue)
        await seed(isolated_engine, catalogue)
        async with isolated_engine.connect() as connection:
            for table in ("restaurants", "dishes"):
                rows = await connection.execute(
                    text(f"SELECT * FROM {table} ORDER BY id")
                )
                assert rows.mappings().all() == records[table]

    async def test_rollback(self, isolated_engine, records):
        async with isolated_engine.begin() as connection:
            await connection.execute(text("ALTER TABLE dishes ADD CHECK (price < 90)"))
        with pytest.raises(IntegrityError):
            await seed(isolated_engine, Catalogue(**records))
        async with isolated_engine.connect() as connection:
            for table in ("restaurants", "dishes"):
                assert (
                    await connection.scalar(text(f"SELECT count(*) FROM {table}")) == 0
                )

    async def test_constraints(self, isolated_engine, records):
        await seed(isolated_engine, Catalogue(**records))
        for assignment in (
            "veg_type='invalid'",
            "spice_level=6",
            "spice_level=-1",
            "restaurant_id='missing'",
            "price=-1",
            "name=NULL",
        ):
            with pytest.raises(IntegrityError):
                async with isolated_engine.begin() as connection:
                    await connection.execute(text(f"UPDATE dishes SET {assignment}"))

    async def test_partial_update(self, isolated_engine, records):
        await seed(isolated_engine, Catalogue(**records))
        records["dishes"].pop()
        records["dishes"][0]["price"] = 100
        await seed(isolated_engine, Catalogue(**records))
        async with isolated_engine.connect() as connection:
            prices = await connection.execute(
                text("SELECT id, price FROM dishes ORDER BY id")
            )
            assert prices.all() == [("D0001", 100), ("D0002", 95)]
