import json
import secrets
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from hashlib import sha256

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from app.commerce_schemas import (
    MAX_QUANTITY,
    AddItem,
    CartView,
    Challenge,
    Destination,
    Issue,
    Line,
    Placed,
    Placement,
    Preview,
    Quantity,
    Quote,
    Restrictions,
    Swap,
)
from app.models import Cart, Confirmation, Dish, Order, Restaurant, User, UserProfile
from app.policy import DietaryPolicy, eta_minutes
from app.schemas import CITY_CENTRES, Profile

DIETS = ("jain", "veg", "eggetarian", "nonveg")
EXTRA_CONFIRMATION_THRESHOLD = 2000


class CommerceError(Exception):
    def __init__(self, code: str, message: str, **details):
        super().__init__(message)
        self.detail = {"code": code, "message": message, **details}


def tighten(cart: Cart, rules: Restrictions) -> None:
    if rules.diet:
        cart.diet = min(cart.diet or "nonveg", rules.diet, key=DIETS.index)
    cart.exclusions = sorted(set(cart.exclusions).union(rules.exclude_allergens))
    if rules.max_total is not None:
        cart.max_total = min(cart.max_total or rules.max_total, rules.max_total)


def clear(cart: Cart) -> None:
    cart.quantities = {}
    cart.restaurant_id = cart.diet = cart.max_total = None
    cart.exclusions = []
    cart.revision += 1


def fingerprint(quote: Quote, profile: UserProfile) -> bytes:
    data = [quote.model_dump(), Profile.model_validate(profile).model_dump()]
    return sha256(json.dumps(data, sort_keys=True).encode()).digest()


def allowed(policy: DietaryPolicy, dish: Dish) -> bool:
    try:
        return policy.allows(dish.veg_type, dish.jain_friendly, dish.allergens)
    except ValueError:
        # Unknown catalogue allergens must block checkout but still allow removal.
        return False


def require_valid(view: CartView) -> None:
    if view.issue:
        raise CommerceError(
            view.issue.code,
            view.issue.message,
            proposed_total=view.total,
            limit=view.limit,
            requires_extra_confirmation=view.requires_extra_confirmation,
        )


def check_challenge(
    confirmation: Confirmation, quote: Quote, data: Placement
) -> Challenge | None:
    if quote.requires_extra_confirmation:
        if data.challenge_id is None:
            if confirmation.challenge_digest:
                raise CommerceError(
                    "challenge_required",
                    "Use the issued challenge or preview again.",
                )
            challenge = secrets.token_urlsafe(32)
            confirmation.challenge_digest = sha256(challenge.encode()).digest()
            return Challenge(
                challenge_id=challenge,
                expires_at=confirmation.expires_at,
                total=quote.total,
            )
        supplied = sha256(data.challenge_id.get_secret_value().encode()).digest()
        if not confirmation.challenge_digest or not secrets.compare_digest(
            confirmation.challenge_digest, supplied
        ):
            raise CommerceError("invalid_challenge", "Invalid second confirmation.")
    elif data.challenge_id is not None:
        raise CommerceError("unexpected_challenge", "No second confirmation required.")
    return None


class Commerce:
    def __init__(self, session: AsyncSession, user: User):
        self.session = session
        self.user_id = user.id
        self.user = user

    @asynccontextmanager
    async def _locked(self) -> AsyncIterator[tuple[UserProfile, Cart]]:
        # Auth already opened the request transaction. Serialize even
        # the first edit when there is no cart row to lock yet.
        try:
            await self.session.refresh(
                self.user,
                attribute_names=["is_active", "is_evaluation"],
                with_for_update=True,
            )
            if not self.user.is_active:
                raise CommerceError("inactive", "Account is inactive.")
            profile = await self.session.get(
                UserProfile, self.user_id, populate_existing=True, with_for_update=True
            )
            cart = await self.session.get(
                Cart, self.user_id, populate_existing=True, with_for_update=True
            )
            if profile is None:
                raise CommerceError("profile_missing", "Profile unavailable.")
            if cart is None:
                cart = Cart(
                    user_id=self.user_id, revision=0, quantities={}, exclusions=[]
                )
            yield profile, cart
            await self.session.commit()
        except BaseException:
            await self.session.rollback()
            raise

    async def _catalogue(self, cart: Cart) -> tuple[dict[str, Dish], Restaurant | None]:
        if not cart.quantities:
            return {}, None
        # Keep prices and availability stable through the transaction commit.
        rows = await self.session.scalars(
            select(Dish)
            .where(Dish.id.in_(cart.quantities.keys()))
            .order_by(Dish.id)
            .with_for_update(read=True)
            .execution_options(populate_existing=True)
        )
        dishes = {dish.id: dish for dish in rows}
        if not dishes:
            return {}, None
        restaurant_id = cart.restaurant_id or next(iter(dishes.values())).restaurant_id
        restaurant = await self.session.scalar(
            select(Restaurant)
            .options(defer(Restaurant.description, raiseload=True))
            .where(Restaurant.id == restaurant_id)
            .with_for_update(read=True)
            .execution_options(populate_existing=True)
        )
        return dishes, restaurant

    async def _view(
        self, profile: UserProfile, cart: Cart
    ) -> tuple[CartView, Restaurant | None]:
        dishes, restaurant = await self._catalogue(cart)
        policy = DietaryPolicy(
            profile.diet, profile.allergens, cart.diet, cart.exclusions
        )
        limit = min(profile.budget, cart.max_total or profile.budget)
        issue = None
        if restaurant and restaurant.city != profile.city:
            issue = Issue(code="wrong_city", message="Restaurant is outside your city.")
        elif restaurant and not restaurant.is_open:
            issue = Issue(code="closed", message="Restaurant is closed.")
        items = []
        total = 0
        for key, qty in sorted(cart.quantities.items()):
            dish = dishes.get(key)
            if not dish or not restaurant:
                issue = Issue(
                    code="unavailable", message="Remove the unavailable dish."
                )
            elif dish.restaurant_id != restaurant.id:
                issue = Issue(
                    code="mixed_restaurants",
                    message="Clear the cart before switching restaurants.",
                )
            elif not allowed(policy, dish):
                issue = Issue(
                    code="restricted",
                    message="Dish conflicts with diet or allergen restrictions.",
                )
            amount = dish.price * qty if dish else None
            total += amount or 0
            items.append(
                Line(
                    dish_id=key,
                    name=dish.name if dish else None,
                    quantity=qty,
                    unit_price=dish.price if dish else None,
                    line_total=amount,
                    veg_type=dish.veg_type if dish else None,
                    jain_friendly=dish.jain_friendly if dish else None,
                    allergens=dish.allergens if dish else [],
                    prep_minutes=dish.prep_minutes if dish else None,
                )
            )
        if total > limit and issue is None:
            issue = Issue(
                code="over_budget", message="Proposed total exceeds the spending limit."
            )
        return CartView(
            revision=cart.revision,
            restaurant_id=restaurant.id if restaurant else cart.restaurant_id,
            restaurant_name=restaurant.name if restaurant else None,
            items=items,
            total=total if len(dishes) == len(items) else None,
            limit=limit,
            diet=min(profile.diet, cart.diet or "nonveg", key=DIETS.index),
            excluded_allergens=sorted(policy.excluded),
            requires_extra_confirmation=total > EXTRA_CONFIRMATION_THRESHOLD,
            issue=issue,
        ), restaurant

    async def view_cart(self) -> CartView:
        async with self._locked() as (profile, cart):
            view, _ = await self._view(profile, cart)
            return view

    async def _edit(
        self,
        *,
        remove: str | None = None,
        add: AddItem | None = None,
        replace: bool = False,
    ) -> CartView:
        async with self._locked() as (profile, cart):
            quantities = cart.quantities.copy()
            if remove:
                if remove not in quantities:
                    raise CommerceError("item_missing", "Dish is not in this cart.")
                del quantities[remove]
            if add:
                if replace and add.dish_id not in quantities:
                    raise CommerceError("item_missing", "Dish is not in this cart.")
                qty = add.quantity + (0 if replace else quantities.get(add.dish_id, 0))
                if qty > MAX_QUANTITY:
                    raise CommerceError(
                        "quantity_limit", f"Maximum {MAX_QUANTITY} units per dish."
                    )
                quantities[add.dish_id] = qty
                tighten(cart, add)
            cart.quantities = quantities
            cart.revision += 1
            view, _ = await self._view(profile, cart)
            if add:
                require_valid(view)
                cart.restaurant_id = view.restaurant_id
            self.session.add(cart)
            return view

    async def add_to_cart(self, data: AddItem) -> CartView:
        return await self._edit(add=data)

    async def set_quantity(self, dish_id: str, data: Quantity) -> CartView:
        return await self._edit(
            add=AddItem(dish_id=dish_id, **data.model_dump()), replace=True
        )

    async def remove_item(self, dish_id: str) -> CartView:
        return await self._edit(remove=dish_id)

    async def swap(self, data: Swap) -> CartView:
        return await self._edit(remove=data.remove_dish_id, add=data)

    async def clear_cart(self) -> CartView:
        async with self._locked() as (profile, cart):
            clear(cart)
            self.session.add(cart)
            view, _ = await self._view(profile, cart)
            return view

    async def _quote(self, profile: UserProfile, cart: Cart) -> Quote:
        if not cart.quantities:
            raise CommerceError("empty_cart", "Add a dish before checkout.")
        view, restaurant = await self._view(profile, cart)
        require_valid(view)
        if not self.user.is_evaluation and not (profile.address or "").strip():
            raise CommerceError(
                "address_required", "Set a delivery address before checkout."
            )
        lat, lng = (
            CITY_CENTRES[profile.city]
            if profile.latitude is None
            else (profile.latitude, profile.longitude)
        )
        prep = max(line.prep_minutes for line in view.items)
        return Quote(
            **view.model_dump(),
            destination=Destination(
                address=profile.address, city=profile.city, latitude=lat, longitude=lng
            ),
            eta_minutes=eta_minutes((restaurant.lat, restaurant.lng), (lat, lng), prep),
        )

    async def preview_order(self, rules: Restrictions) -> Preview:
        async with self._locked() as (profile, cart):
            previous = (cart.diet, cart.exclusions, cart.max_total)
            tighten(cart, rules)
            if previous != (cart.diet, cart.exclusions, cart.max_total):
                cart.revision += 1
            quote = await self._quote(profile, cart)
            raw = secrets.token_urlsafe(32)
            expires = datetime.now(UTC) + timedelta(minutes=5)
            await self.session.merge(
                Confirmation(
                    user_id=self.user_id,
                    revision=cart.revision,
                    digest=sha256(raw.encode()).digest(),
                    fingerprint=fingerprint(quote, profile),
                    expires_at=expires,
                    challenge_digest=None,
                )
            )
            return Preview(
                **quote.model_dump(), confirmation_id=raw, expires_at=expires
            )

    async def place_order(self, data: Placement) -> Challenge | Placed:
        async with self._locked() as (profile, cart):
            confirmation = await self.session.get(
                Confirmation, self.user_id, populate_existing=True, with_for_update=True
            )
            digest = sha256(data.confirmation_id.get_secret_value().encode()).digest()
            if (
                not confirmation
                or confirmation.revision != cart.revision
                or not secrets.compare_digest(confirmation.digest, digest)
            ):
                raise CommerceError("invalid_confirmation", "Preview this cart again.")
            quote = await self._quote(profile, cart)
            if confirmation.expires_at <= datetime.now(UTC):
                raise CommerceError(
                    "expired_confirmation", "Confirmation expired. Preview again."
                )
            if confirmation.fingerprint != fingerprint(quote, profile):
                raise CommerceError(
                    "changed_order", "Order details changed. Preview again."
                )
            challenge = check_challenge(confirmation, quote, data)
            if challenge:
                return challenge
            order = Order(
                user_id=self.user_id,
                revision=cart.revision,
                status="PLACED",
                # Start the cancellation window at insertion, after any checkout lock wait.
                placed_at=func.clock_timestamp(),
                snapshot=quote.model_dump(mode="json"),
            )
            self.session.add(order)
            await self.session.delete(confirmation)
            clear(cart)
            await self.session.flush()
            result = Placed(order_id=order.id, order=quote)
        # Wake the worker only after the new order is visible to its session.
        if wakeup := self.session.info.get("order_wakeup"):
            wakeup.set()
        return result
