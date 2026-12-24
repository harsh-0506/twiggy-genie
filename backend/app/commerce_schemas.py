from datetime import datetime
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, Field, SecretStr

from app.schemas import AllergenList, Budget, Diet, RequestBody

MAX_QUANTITY = 20
DishId = Annotated[str, Field(min_length=1, max_length=120, pattern=r"^[^\x00]+$")]


class Restrictions(RequestBody):
    diet: Diet | None = None
    exclude_allergens: AllergenList = Field(default_factory=list)
    max_total: Budget | None = None


class Quantity(Restrictions):
    quantity: int = Field(strict=True, ge=1, le=MAX_QUANTITY)


class AddItem(Quantity):
    dish_id: DishId


class Swap(AddItem):
    remove_dish_id: DishId


class Placement(RequestBody):
    confirmation_id: SecretStr = Field(min_length=1, max_length=128)
    challenge_id: SecretStr | None = Field(default=None, min_length=1, max_length=128)


class Line(BaseModel):
    dish_id: str
    name: str | None
    quantity: int
    unit_price: int | None
    line_total: int | None
    veg_type: str | None
    jain_friendly: bool | None
    allergens: list[str]
    prep_minutes: int | None


class Destination(BaseModel):
    address: str | None
    city: str
    latitude: float
    longitude: float


class Issue(BaseModel):
    code: str
    message: str


class CartView(BaseModel):
    revision: int
    restaurant_id: str | None
    restaurant_name: str | None
    items: list[Line]
    total: int | None
    limit: int
    diet: Diet
    excluded_allergens: list[str]
    requires_extra_confirmation: bool
    issue: Issue | None


class Quote(CartView):
    destination: Destination
    eta_minutes: int


class Preview(Quote):
    confirmation_id: str = Field(repr=False)
    expires_at: datetime


class Challenge(BaseModel):
    status: Literal["SECOND_CONFIRMATION_REQUIRED"] = "SECOND_CONFIRMATION_REQUIRED"
    challenge_id: str = Field(repr=False)
    expires_at: datetime
    total: int


class Placed(BaseModel):
    status: Literal["PLACED"] = "PLACED"
    order_id: UUID
    order: Quote
