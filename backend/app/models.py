from __future__ import annotations

from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


class Restaurant(Base):
    __tablename__ = "restaurants"
    __table_args__ = (
        CheckConstraint("lat BETWEEN -90 AND 90", name="restaurant_lat"),
        CheckConstraint("lng BETWEEN -180 AND 180", name="restaurant_lng"),
        CheckConstraint("rating BETWEEN 0 AND 5", name="restaurant_rating"),
        CheckConstraint("price_band BETWEEN 1 AND 4", name="restaurant_price_band"),
    )

    id: Mapped[str] = mapped_column(primary_key=True)
    name: Mapped[str]
    city: Mapped[str] = mapped_column(index=True)
    cuisine: Mapped[str]
    description: Mapped[str] = mapped_column(Text)
    lat: Mapped[float]
    lng: Mapped[float]
    rating: Mapped[float]
    open_hours: Mapped[str]
    is_open: Mapped[bool]
    price_band: Mapped[int]
    dishes: Mapped[list[Dish]] = relationship(back_populates="restaurant")


class Dish(Base):
    __tablename__ = "dishes"
    __table_args__ = (
        CheckConstraint("veg_type IN ('veg', 'egg', 'nonveg')", name="dish_veg_type"),
        CheckConstraint("spice_level BETWEEN 0 AND 5", name="dish_spice_level"),
        CheckConstraint("price >= 0", name="dish_price"),
        CheckConstraint("prep_minutes >= 0", name="dish_prep_minutes"),
        CheckConstraint("rating BETWEEN 0 AND 5", name="dish_rating"),
    )

    id: Mapped[str] = mapped_column(primary_key=True)
    restaurant_id: Mapped[str] = mapped_column(ForeignKey("restaurants.id"), index=True)
    name: Mapped[str]
    veg_type: Mapped[str]
    jain_friendly: Mapped[bool]
    spice_level: Mapped[int]
    allergens: Mapped[list[str]] = mapped_column(ARRAY(Text))
    price: Mapped[int]
    prep_minutes: Mapped[int]
    rating: Mapped[float]
    restaurant: Mapped[Restaurant] = relationship(back_populates="dishes")


class User(Base):
    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint(
            "(is_evaluation AND email IS NULL AND password_hash IS NULL) OR "
            "(NOT is_evaluation AND email IS NOT NULL AND password_hash IS NOT NULL "
            "AND email = lower(btrim(email)))",
            name="user_credentials",
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    email: Mapped[str | None] = mapped_column(unique=True)
    password_hash: Mapped[str | None]
    is_evaluation: Mapped[bool] = mapped_column(default=False)
    is_active: Mapped[bool] = mapped_column(default=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    profile: Mapped[UserProfile] = relationship(back_populates="user")


class UserProfile(Base):
    __tablename__ = "user_profiles"
    __table_args__ = (
        CheckConstraint("budget > 0", name="profile_budget"),
        CheckConstraint(
            "diet IN ('veg','jain','eggetarian','nonveg')", name="profile_diet"
        ),
        CheckConstraint(
            "(latitude IS NULL) = (longitude IS NULL) AND latitude BETWEEN -90 AND 90 AND longitude BETWEEN -180 AND 180",
            name="profile_coordinates",
        ),
    )

    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"), primary_key=True)
    user: Mapped[User] = relationship(back_populates="profile")
    address: Mapped[str | None]
    city: Mapped[str]
    latitude: Mapped[float | None]
    longitude: Mapped[float | None]
    diet: Mapped[str]
    allergens: Mapped[list[str]] = mapped_column(ARRAY(Text))
    budget: Mapped[int]


class AuthToken(Base):
    __tablename__ = "auth_tokens"

    digest: Mapped[bytes] = mapped_column(primary_key=True)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"), index=True)
    user: Mapped[User] = relationship()
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Cart(Base):
    __tablename__ = "carts"
    __table_args__ = (
        CheckConstraint("revision >= 0", name="cart_revision"),
        CheckConstraint("jsonb_typeof(quantities) = 'object'", name="cart_quantities"),
        CheckConstraint("max_total IS NULL OR max_total > 0", name="cart_limit"),
    )

    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"), primary_key=True)
    revision: Mapped[int]
    restaurant_id: Mapped[str | None]
    quantities: Mapped[dict[str, int]] = mapped_column(JSONB)
    diet: Mapped[str | None]
    exclusions: Mapped[list[str]] = mapped_column(ARRAY(Text))
    max_total: Mapped[int | None]


class Confirmation(Base):
    __tablename__ = "confirmations"

    user_id: Mapped[UUID] = mapped_column(ForeignKey("carts.user_id"), primary_key=True)
    revision: Mapped[int]
    digest: Mapped[bytes] = mapped_column(unique=True)
    fingerprint: Mapped[bytes]
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    challenge_digest: Mapped[bytes | None]


class Order(Base):
    __tablename__ = "orders"
    __table_args__ = (
        UniqueConstraint("user_id", "revision", name="one_order_per_cart_revision"),
        CheckConstraint(
            "status IN ('PLACED', 'ACCEPTED', 'PREPARING', 'OUT_FOR_DELIVERY', 'DELIVERED', 'CANCELLED')",
            name="order_status",
        ),
        CheckConstraint(
            "(status = 'CANCELLED') = (cancelled_at IS NOT NULL)",
            name="order_cancellation_time",
        ),
        Index("ix_orders_history", "user_id", "placed_at", "id"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id"))
    revision: Mapped[int]
    status: Mapped[str]
    snapshot: Mapped[dict] = mapped_column(JSONB)
    placed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
