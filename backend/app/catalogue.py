from typing import Annotated, Self

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, model_validator
from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from app.models import Dish, Restaurant, UserProfile
from app.policy import DietaryPolicy, eta_minutes
from app.schemas import CITY_CENTRES, AllergenList, Diet

SearchText = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, min_length=1, max_length=120, pattern=r"^[^\x00]+$"
    ),
]


class CatalogueFilters(BaseModel):
    model_config = ConfigDict(extra="forbid")
    restaurant_name: SearchText | None = None
    dish_name: SearchText | None = None
    cuisine: SearchText | None = None
    min_rating: float = Field(default=0, ge=0, le=5)
    max_price: int | None = Field(default=None, ge=0, le=2147483647)
    max_eta: int | None = Field(default=None, ge=0)
    min_spice: int = Field(default=0, ge=0, le=5)
    max_spice: int = Field(default=5, ge=0, le=5)
    diet: Diet | None = None
    exclude_allergens: AllergenList = Field(default_factory=list)
    limit: int = Field(default=25, ge=1, le=50)
    offset: int = Field(default=0, ge=0, le=10000)

    @model_validator(mode="after")
    def check_spice(self) -> Self:
        if self.min_spice > self.max_spice:
            raise ValueError("min_spice cannot exceed max_spice")
        return self


class DishResult(BaseModel):
    id: str
    name: str
    veg_type: str
    jain_friendly: bool
    allergens: list[str]
    spice_level: int
    price: int
    rating: float
    prep_minutes: int
    eta_minutes: int


class RestaurantResult(BaseModel):
    id: str
    name: str
    city: str
    cuisine: str
    rating: float
    is_open: bool
    open_hours: str
    dishes: list[DishResult] = Field(default_factory=list)


def _candidates(
    profile: UserProfile, filters: CatalogueFilters, restaurant_id: str | None
):
    price = (
        profile.budget
        if filters.max_price is None
        else min(profile.budget, filters.max_price)
    )
    conditions = [
        Dish.restaurant_id == Restaurant.id,
        Restaurant.is_open,
        Dish.price <= price,
        Dish.spice_level.between(filters.min_spice, filters.max_spice),
    ]
    if filters.dish_name:
        conditions.append(Dish.name.icontains(filters.dish_name, autoescape=True))
    # Keep the restaurant row for direct menus even when no dish qualifies.
    query = (
        select(Restaurant, Dish)
        .options(defer(Restaurant.description, raiseload=True))
        .outerjoin(Dish, and_(*conditions))
        .where(Restaurant.city == profile.city, Restaurant.rating >= filters.min_rating)
        .order_by(Restaurant.id, Dish.id)
    )
    if restaurant_id is None:
        query = query.where(Dish.id.is_not(None))
    else:
        query = query.where(Restaurant.id == restaurant_id)
    if filters.restaurant_name:
        query = query.where(
            Restaurant.name.icontains(filters.restaurant_name, autoescape=True)
        )
    if filters.cuisine:
        query = query.where(
            Restaurant.cuisine.icontains(filters.cuisine, autoescape=True)
        )

    return query


async def catalogue(
    session: AsyncSession,
    profile: UserProfile,
    filters: CatalogueFilters,
    restaurant_id: str | None = None,
) -> list[RestaurantResult]:
    query = _candidates(profile, filters, restaurant_id)
    destination = (profile.latitude, profile.longitude)
    if profile.latitude is None or profile.longitude is None:
        destination = CITY_CENTRES[profile.city]
    policy = DietaryPolicy(
        profile.diet, profile.allergens, filters.diet, filters.exclude_allergens
    )
    results: dict[str, RestaurantResult] = {}
    for restaurant, dish in await session.execute(query):
        if restaurant.id not in results:
            results[restaurant.id] = RestaurantResult(
                id=restaurant.id,
                name=restaurant.name,
                city=restaurant.city,
                cuisine=restaurant.cuisine,
                rating=restaurant.rating,
                is_open=restaurant.is_open,
                open_hours=restaurant.open_hours,
            )
        if dish is None or not policy.allows(
            dish.veg_type, dish.jain_friendly, dish.allergens
        ):
            continue
        eta = eta_minutes(
            (restaurant.lat, restaurant.lng), destination, dish.prep_minutes
        )
        if filters.max_eta is not None and eta > filters.max_eta:
            continue
        results[restaurant.id].dishes.append(
            DishResult(
                id=dish.id,
                name=dish.name,
                veg_type=dish.veg_type,
                jain_friendly=dish.jain_friendly,
                allergens=dish.allergens,
                spice_level=dish.spice_level,
                price=dish.price,
                rating=dish.rating,
                prep_minutes=dish.prep_minutes,
                eta_minutes=eta,
            )
        )

    page = slice(filters.offset, filters.offset + filters.limit)
    if restaurant_id is not None:
        for result in results.values():
            result.dishes = result.dishes[page]
        return list(results.values())
    matches = [result for result in results.values() if result.dishes]
    for result in matches:
        result.dishes = result.dishes[:3]
    return matches[page]
