from datetime import UTC, datetime
from time import monotonic
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, Response
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app import auth
from app.catalogue import CatalogueFilters, RestaurantResult, catalogue
from app.commerce import Commerce
from app.commerce_schemas import (
    AddItem,
    CartView,
    Challenge,
    DishId,
    Placed,
    Placement,
    Preview,
    Quantity,
    Restrictions,
    Swap,
)
from app.core.database import get_session
from app.models import AuthToken, User
from app.orders import OrderService, TrackedOrder
from app.schemas import Account, Evaluation, Login, ProfilePatch, Signup, TokenResponse

router = APIRouter(prefix="/api")
Session = Annotated[AsyncSession, Depends(get_session)]
Bearer = Annotated[
    HTTPAuthorizationCredentials | None, Depends(HTTPBearer(auto_error=False))
]


async def current_token(session: Session, bearer: Bearer) -> AuthToken:
    token = await auth.authenticate(session, bearer.credentials) if bearer else None
    if token is None:
        raise HTTPException(
            401, "Invalid authentication", headers={"WWW-Authenticate": "Bearer"}
        )
    return token


def get_current_user(token: Annotated[AuthToken, Depends(current_token)]) -> User:
    return token.user


CurrentUser = Annotated[User, Depends(get_current_user)]


@router.post("/auth/signup", status_code=201)
async def signup(data: Signup, session: Session) -> Account:
    try:
        async with session.begin():
            user = await auth.register(session, data)
    except IntegrityError as exc:
        if getattr(exc.orig, "sqlstate", None) == "23505":
            raise HTTPException(409, "Account already registered") from None
        raise
    return Account.model_validate(user)


async def grant(
    session: AsyncSession, user: User, request: Request, response: Response
) -> TokenResponse:
    raw = auth.issue_token(session, user, request.app.state.settings.token_ttl_minutes)
    await session.commit()
    response.headers["Cache-Control"] = "no-store"
    return TokenResponse(token=raw)


@router.post("/auth/login")
async def login(
    data: Login, session: Session, request: Request, response: Response
) -> TokenResponse:
    user = await auth.verify_login(session, data)
    if user is None:
        raise HTTPException(401, "Invalid email or password")
    return await grant(session, user, request, response)


@router.post("/eval/token")
async def evaluate(
    data: Evaluation, session: Session, request: Request, response: Response
) -> TokenResponse:
    times = request.app.state.evaluation_times
    now = monotonic()
    while times and times[0] <= now - 60:
        times.popleft()
    if len(times) >= request.app.state.settings.eval_requests_per_minute:
        raise HTTPException(
            429, "Evaluation rate limit reached", headers={"Retry-After": "60"}
        )
    times.append(now)
    return await grant(session, auth.evaluation_user(data), request, response)


@router.post("/auth/logout", status_code=204)
async def logout(
    request: Request,
    session: Session,
    token: Annotated[AuthToken, Depends(current_token)],
) -> None:
    request.app.state.chats.invalidate(token.user_id)
    token.revoked_at = datetime.now(UTC)
    await session.commit()


@router.get("/me")
async def me(user: CurrentUser) -> Account:
    return Account.model_validate(user)


@router.patch("/me")
async def patch_me(
    request: Request, data: ProfilePatch, user: CurrentUser, session: Session
) -> Account:
    auth.update_profile(user, data)
    request.app.state.chats.invalidate(user.id)
    await session.commit()
    return Account.model_validate(user)


Filters = Annotated[CatalogueFilters, Query()]


@router.get("/restaurants")
async def restaurants(
    session: Session, user: CurrentUser, filters: Filters
) -> list[RestaurantResult]:
    return await catalogue(session, user.profile, filters)


@router.get("/restaurants/{restaurant_id}/menu")
async def menu(
    restaurant_id: Annotated[str, Path(max_length=120, pattern=r"^[^\x00]+$")],
    session: Session,
    user: CurrentUser,
    filters: Filters,
) -> RestaurantResult:
    results = await catalogue(session, user.profile, filters, restaurant_id)
    if not results:
        raise HTTPException(404, "Restaurant not found")
    return results[0]


async def commerce(session: Session, user: CurrentUser) -> Commerce:
    return Commerce(session, user)


Shop = Annotated[Commerce, Depends(commerce)]


@router.get("/cart")
async def view_cart(shop: Shop) -> CartView:
    return await shop.view_cart()


@router.post("/cart/items")
async def add_to_cart(data: AddItem, shop: Shop) -> CartView:
    return await shop.add_to_cart(data)


@router.patch("/cart/items/{dish_id}")
async def set_quantity(dish_id: DishId, data: Quantity, shop: Shop) -> CartView:
    return await shop.set_quantity(dish_id, data)


@router.delete("/cart/items/{dish_id}")
async def remove_item(dish_id: DishId, shop: Shop) -> CartView:
    return await shop.remove_item(dish_id)


@router.delete("/cart")
async def clear_cart(shop: Shop) -> CartView:
    return await shop.clear_cart()


@router.post("/cart/swap")
async def swap(data: Swap, shop: Shop) -> CartView:
    return await shop.swap(data)


@router.post("/orders/preview")
async def preview_order(
    shop: Shop, response: Response, data: Restrictions | None = None
) -> Preview:
    response.headers["Cache-Control"] = "no-store"
    return await shop.preview_order(data or Restrictions())


@router.post("/orders/place")
async def place_order(
    shop: Shop, response: Response, data: Placement
) -> Challenge | Placed:
    response.headers["Cache-Control"] = "no-store"
    return await shop.place_order(data)


async def order_service(
    request: Request, session: Session, user: CurrentUser
) -> OrderService:
    return OrderService(session, user, request.app.state.order_simulator)


Orders = Annotated[OrderService, Depends(order_service)]


@router.get("/orders")
async def list_orders(
    orders: Orders,
    limit: Annotated[int, Query(ge=1, le=50)] = 25,
    offset: Annotated[int, Query(ge=0, le=10000)] = 0,
) -> list[TrackedOrder]:
    return await orders.list_orders(limit, offset)


@router.get("/orders/{order_id}")
async def track_order(order_id: UUID, orders: Orders) -> TrackedOrder:
    result = await orders.track_order(order_id)
    if result is None:
        raise HTTPException(404, "Order not found")
    return result


@router.post("/orders/{order_id}/cancel")
async def cancel_order(order_id: UUID, orders: Orders) -> TrackedOrder:
    result = await orders.cancel_order(order_id)
    if result is None:
        raise HTTPException(404, "Order not found")
    return result
