import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Literal
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import Select, and_, func, or_, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import load_only

from app.commerce import CommerceError
from app.commerce_schemas import Line
from app.models import Order, User

STAGES = ("PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED")
CANCELLABLE = {"PLACED", "ACCEPTED"}
logger = logging.getLogger(__name__)


class TrackedOrder(BaseModel):
    order_id: UUID
    status: Literal[
        "PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED", "CANCELLED"
    ]
    restaurant_id: str
    restaurant_name: str
    items: list[Line]
    total: int
    placed_at: datetime
    eta_minutes: int
    can_cancel: bool
    cancelled_at: datetime | None

    @classmethod
    def from_order(cls, order: Order) -> TrackedOrder:
        snapshot = order.snapshot
        return cls(
            order_id=order.id,
            status=order.status,
            restaurant_id=snapshot["restaurant_id"],
            restaurant_name=snapshot["restaurant_name"],
            items=snapshot["items"],
            total=snapshot["total"],
            placed_at=order.placed_at.astimezone(UTC),
            eta_minutes=snapshot["eta_minutes"],
            can_cancel=order.status in CANCELLABLE,
            cancelled_at=order.cancelled_at.astimezone(UTC)
            if order.cancelled_at
            else None,
        )


async def database_time(session: AsyncSession) -> datetime:
    # PostgreSQL now() would give the start of the authentication transaction.
    return await session.scalar(select(func.clock_timestamp()))


class OrderSimulator:
    def __init__(
        self,
        step_seconds: int,
        clock: Callable[[AsyncSession], Awaitable[datetime]] = database_time,
    ):
        self.step = timedelta(seconds=step_seconds)
        self.clock = clock
        self.idle_seconds = 0
        self.wakeup = asyncio.Event()

    def advance(self, order: Order, now: datetime) -> None:
        if order.status in ("DELIVERED", "CANCELLED"):
            return
        elapsed_steps = (now - order.placed_at) // self.step
        if elapsed_steps > STAGES.index(order.status):
            order.status = STAGES[min(elapsed_steps, len(STAGES) - 1)]

    async def tick(self, sessions: async_sessionmaker[AsyncSession]) -> bool:
        async with sessions.begin() as session:
            now = await self.clock(session)
            due = or_(
                *(
                    and_(Order.status == status, Order.placed_at <= now - self.step * i)
                    for i, status in enumerate(STAGES[:-1], 1)
                )
            )
            rows = await session.scalars(
                select(Order)
                .options(load_only(Order.status, Order.placed_at))
                .where(due)
                .order_by(Order.placed_at, Order.id)
                .limit(500)
                .with_for_update(skip_locked=True)
            )
            for order in rows:
                self.advance(order, now)
            if not self.idle_seconds:
                return True
            return bool(
                await session.scalar(
                    select(Order.id).where(Order.status.in_(STAGES[:-1])).limit(1)
                )
            )

    async def run(
        self, sessions: async_sessionmaker[AsyncSession], poll_seconds: int
    ) -> None:
        while True:
            try:
                self.wakeup.clear()
                active = await self.tick(sessions)
            except SQLAlchemyError, OSError:
                logger.warning("Order simulation tick failed. Retrying next poll.")
                active = True
            delay = poll_seconds if active else max(poll_seconds, self.idle_seconds)
            try:
                async with asyncio.timeout(delay):
                    await self.wakeup.wait()
            except TimeoutError:
                pass


class OrderService:
    def __init__(self, session: AsyncSession, user: User, simulator: OrderSimulator):
        self.session = session
        self.user_id = user.id
        self.simulator = simulator

    async def list_orders(self, limit: int = 25, offset: int = 0) -> list[TrackedOrder]:
        if not 1 <= limit <= 50 or not 0 <= offset <= 10000:
            raise ValueError("Invalid order pagination")
        # PostgreSQL also locks skipped rows when OFFSET and FOR UPDATE share a query.
        newest = (Order.placed_at.desc(), Order.id.desc())
        page = (
            select(Order.id)
            .where(Order.user_id == self.user_id)
            .order_by(*newest)
            .limit(limit)
            .offset(offset)
        )
        statement = select(Order).where(Order.id.in_(page)).order_by(*newest)
        return await self._refresh(statement)

    async def track_order(self, order_id: UUID) -> TrackedOrder | None:
        return await self._one(order_id, cancel=False)

    async def cancel_order(self, order_id: UUID) -> TrackedOrder | None:
        return await self._one(order_id, cancel=True)

    async def _one(self, order_id: UUID, *, cancel: bool) -> TrackedOrder | None:
        statement = select(Order).where(
            Order.user_id == self.user_id, Order.id == order_id
        )
        results = await self._refresh(statement, cancel=cancel)
        if not results:
            return None
        result = results[0]
        if cancel and result.status != "CANCELLED":
            raise CommerceError(
                "cancellation_closed",
                "Cancellation is only available before preparation starts.",
            )
        return result

    async def _refresh(
        self, statement: Select[tuple[Order]], *, cancel: bool = False
    ) -> list[TrackedOrder]:
        # Reuse the auth transaction. Sample time only after acquiring row locks.
        try:
            orders = (
                await self.session.scalars(
                    statement.with_for_update().execution_options(
                        populate_existing=True
                    )
                )
            ).all()
            now = await self.simulator.clock(self.session)
            results = []
            for order in orders:
                self.simulator.advance(order, now)
                if cancel and order.status in CANCELLABLE:
                    order.status = "CANCELLED"
                    order.cancelled_at = now
                results.append(TrackedOrder.from_order(order))
            await self.session.commit()
            return results
        except BaseException:
            await self.session.rollback()
            raise
