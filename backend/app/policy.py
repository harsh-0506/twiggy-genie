from math import asin, ceil, cos, radians, sin, sqrt

from app.schemas import Diet, normalize_allergens

ALLOWED_TYPES = {
    "jain": {"veg"},
    "veg": {"veg"},
    "eggetarian": {"veg", "egg"},
    "nonveg": {"veg", "egg", "nonveg"},
}


class DietaryPolicy:
    def __init__(
        self,
        diet: Diet,
        allergens: list[str],
        requested: Diet | None = None,
        additional: list[str] | None = None,
    ):
        if diet not in ALLOWED_TYPES or (
            requested is not None and requested not in ALLOWED_TYPES
        ):
            raise ValueError("Unsupported diet")
        self.allowed = ALLOWED_TYPES[diet] & ALLOWED_TYPES[requested or diet]
        self.require_jain = "jain" in (diet, requested)
        self.excluded = set(normalize_allergens(allergens + (additional or [])))

    def allows(self, veg_type: str, jain_friendly: bool, allergens: list[str]) -> bool:
        if veg_type not in self.allowed or (self.require_jain and not jain_friendly):
            return False
        return self.excluded.isdisjoint(normalize_allergens(allergens))


def eta_minutes(
    origin: tuple[float, float], destination: tuple[float, float], prep_minutes: int
) -> int:
    lat1, lon1 = map(radians, origin)
    lat2, lon2 = map(radians, destination)
    a = (
        sin((lat2 - lat1) / 2) ** 2
        + cos(lat1) * cos(lat2) * sin((lon2 - lon1) / 2) ** 2
    )
    distance_km = 2 * 6371 * asin(sqrt(min(1.0, a)))
    return prep_minutes + ceil(distance_km * 60 / 25)
