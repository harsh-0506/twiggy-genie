import argparse
import asyncio
import json
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.config import Settings
from app.core.database import create_engine
from app.models import Dish, Restaurant


class Record(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", str_min_length=1)
    id: str
    name: str
    rating: float = Field(ge=0, le=5)


class RestaurantRecord(Record):
    city: str
    cuisine: str
    description: str
    lat: float = Field(ge=-90, le=90)
    lng: float = Field(ge=-180, le=180)
    open_hours: str
    is_open: bool
    price_band: int = Field(ge=1, le=4)


class DishRecord(Record):
    restaurant_id: str
    veg_type: Literal["veg", "egg", "nonveg"]
    jain_friendly: bool
    spice_level: int = Field(ge=0, le=5)
    allergens: list[str]
    price: int = Field(ge=0)
    prep_minutes: int = Field(ge=0)


class Catalogue(BaseModel):
    model_config = ConfigDict(hide_input_in_errors=True)
    restaurants: list[RestaurantRecord]
    dishes: list[DishRecord]

    @model_validator(mode="after")
    def check_ids(self) -> Catalogue:
        restaurants = {row.id for row in self.restaurants}
        if len(restaurants) != len(self.restaurants):
            raise ValueError("Duplicate restaurant ID")
        if len({row.id for row in self.dishes}) != len(self.dishes):
            raise ValueError("Duplicate dish ID")
        if any(row.restaurant_id not in restaurants for row in self.dishes):
            raise ValueError("Unknown restaurant ID")
        return self


def load_catalogue(directory: Path) -> Catalogue:
    return Catalogue(
        restaurants=json.loads((directory / "restaurants.json").read_bytes()),
        dishes=json.loads((directory / "dishes.json").read_bytes()),
    )


async def seed(engine: AsyncEngine, catalogue: Catalogue) -> None:
    async with engine.begin() as connection:
        for model, records in (
            (Restaurant, catalogue.restaurants),
            (Dish, catalogue.dishes),
        ):
            statement = insert(model)
            updates = {c.name: c for c in statement.excluded if c.name != "id"}
            upsert = statement.on_conflict_do_update(
                index_elements=["id"], set_=updates
            )
            for start in range(0, len(records), 500):
                batch = [row.model_dump() for row in records[start : start + 500]]
                await connection.execute(upsert.values(batch))


async def main() -> None:
    parser = argparse.ArgumentParser(description="Import the Twiggy Genie catalogue")
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    try:
        catalogue = load_catalogue(args.directory)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))

    engine = create_engine(Settings())
    try:
        await seed(engine, catalogue)
    finally:
        await engine.dispose()
    print(
        f"Upserted {len(catalogue.restaurants)} restaurants and {len(catalogue.dishes)} dishes."
    )


if __name__ == "__main__":
    asyncio.run(main())
