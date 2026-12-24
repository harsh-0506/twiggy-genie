from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    EmailStr,
    Field,
    SecretStr,
    model_validator,
)

CITY_CENTRES = {
    "Bengaluru": (12.9716, 77.5946),
    "Mumbai": (19.0760, 72.8777),
    "Delhi": (28.6139, 77.2090),
    "Hyderabad": (17.3850, 78.4867),
    "Chennai": (13.0827, 80.2707),
    "Pune": (18.5204, 73.8567),
}
ALLERGENS = {"dairy", "egg", "gluten", "peanut", "shellfish", "soy", "tree_nut"}
ALIASES = {"peanuts": "peanut", "eggs": "egg", "tree_nuts": "tree_nut"}


def normalize_city(value: str) -> str:
    city = value.strip().title()
    if city == "Bangalore":
        return "Bengaluru"
    if city not in CITY_CENTRES:
        raise ValueError("Unsupported city")
    return city


def normalize_allergens(values: list[str]) -> list[str]:
    result = []
    for value in values:
        key = "_".join(value.lower().replace("-", " ").split())
        key = ALIASES.get(key, key)
        if key not in ALLERGENS:
            raise ValueError(
                "Unsupported allergen. Choose from " + ", ".join(sorted(ALLERGENS))
            )
        if key not in result:
            result.append(key)
    return result


Diet = Literal["veg", "jain", "eggetarian", "nonveg"]
City = Annotated[str, AfterValidator(normalize_city)]
AllergenList = Annotated[
    list[str], Field(max_length=64), AfterValidator(normalize_allergens)
]
Budget = Annotated[int, Field(strict=True, gt=0, le=2147483647)]
Latitude = Annotated[float, Field(strict=True, ge=-90, le=90)]
Longitude = Annotated[float, Field(strict=True, ge=-180, le=180)]
Address = Annotated[str, Field(max_length=500, pattern=r"^[^\x00]*$")]


class RequestBody(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)


class Evaluation(RequestBody):
    city: City
    diet: Diet
    allergens: AllergenList
    budget: Budget = 500


class Location(RequestBody):
    address: Address | None = None
    latitude: Latitude | None = None
    longitude: Longitude | None = None

    @model_validator(mode="after")
    def coordinate_pair(self) -> Self:
        if (self.latitude is None) != (self.longitude is None) or (
            ("latitude" in self.model_fields_set)
            != ("longitude" in self.model_fields_set)
        ):
            raise ValueError("Supply latitude and longitude together")
        return self


class Profile(Location, Evaluation):
    model_config = ConfigDict(from_attributes=True)


class ProfilePatch(Location):
    city: City | None = None
    diet: Diet | None = None
    allergens: AllergenList | None = None
    budget: Budget | None = None

    @model_validator(mode="after")
    def require_values(self) -> Self:
        for key in self.model_fields_set & {"city", "diet", "allergens", "budget"}:
            if getattr(self, key) is None:
                raise ValueError(f"{key} cannot be null")
        return self


class Login(RequestBody):
    email: Annotated[EmailStr, AfterValidator(str.lower)]
    password: SecretStr = Field(min_length=1, max_length=128)


class Signup(Login):
    password: SecretStr = Field(min_length=12, max_length=128)
    profile: Profile

    @model_validator(mode="after")
    def check_password(self) -> Self:
        if not self.password.get_secret_value().strip():
            raise ValueError("Password cannot be blank")
        return self


class Account(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: UUID
    email: str | None
    is_evaluation: bool
    profile: Profile


class TokenResponse(BaseModel):
    token: str
