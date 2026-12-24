import asyncio
import re
import secrets
from datetime import UTC, datetime, timedelta
from hashlib import sha256

from argon2 import PasswordHasher, Type
from argon2.exceptions import InvalidHashError, VerificationError
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload

from app.models import AuthToken, User, UserProfile
from app.schemas import CITY_CENTRES, Evaluation, Login, ProfilePatch, Signup

hasher = PasswordHasher(type=Type.ID, memory_cost=19456, time_cost=2, parallelism=1)
# Keep the verification cost similar for unknown and registered emails.
_dummy_hash = hasher.hash(secrets.token_urlsafe(32))


async def register(session: AsyncSession, data: Signup) -> User:
    password_hash = await asyncio.to_thread(
        hasher.hash, data.password.get_secret_value()
    )
    user = User(
        email=data.email,
        password_hash=password_hash,
        profile=UserProfile(**data.profile.model_dump()),
    )
    session.add(user)
    await session.flush()
    return user


async def verify_login(session: AsyncSession, data: Login) -> User | None:
    user = await session.scalar(
        select(User).where(
            User.email == data.email, User.is_active, ~User.is_evaluation
        )
    )
    try:
        await asyncio.to_thread(
            hasher.verify,
            user.password_hash if user else _dummy_hash,
            data.password.get_secret_value(),
        )
    except VerificationError, InvalidHashError:
        return None
    return user


def evaluation_user(data: Evaluation) -> User:
    lat, lng = CITY_CENTRES[data.city]
    profile = UserProfile(**data.model_dump(), latitude=lat, longitude=lng)
    return User(is_evaluation=True, profile=profile)


def update_profile(user: User, patch: ProfilePatch) -> None:
    profile = user.profile
    changes = patch.model_dump(exclude_unset=True)
    if "city" in changes and changes["city"] != profile.city:
        changes.setdefault("address", None)
        if "latitude" not in changes:
            changes["latitude"], changes["longitude"] = (
                CITY_CENTRES[changes["city"]] if user.is_evaluation else (None, None)
            )
    for key, value in changes.items():
        setattr(profile, key, value)


def issue_token(session: AsyncSession, user: User, ttl_minutes: int) -> str:
    raw = secrets.token_urlsafe(32)
    session.add(
        AuthToken(
            user=user,
            digest=sha256(raw.encode()).digest(),
            expires_at=datetime.now(UTC) + timedelta(minutes=ttl_minutes),
        )
    )
    return raw


async def authenticate(session: AsyncSession, raw: str) -> AuthToken | None:
    if not re.fullmatch(r"[a-zA-Z0-9_-]{43}", raw):
        return None
    return await session.scalar(
        select(AuthToken)
        .join(AuthToken.user)
        .options(joinedload(AuthToken.user).joinedload(User.profile))
        .where(
            AuthToken.digest == sha256(raw.encode()).digest(),
            AuthToken.revoked_at.is_(None),
            AuthToken.expires_at > func.now(),
            User.is_active,
        )
    )
