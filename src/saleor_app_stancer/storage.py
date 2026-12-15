"""Persistence: the Saleor install token, and the replay log for requested actions."""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from sqlalchemy import DateTime
from sqlalchemy.engine import Dialect
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlalchemy.types import TypeDecorator
from sqlmodel import Field, SQLModel, select
from sqlmodel.ext.asyncio.session import AsyncSession
from whenever import Instant, PlainDateTime

from saleor_app_stancer.config import settings


class InstantType(TypeDecorator[Instant]):
    """An Instant stored as a UTC timestamp: the one place it meets a SQL datetime."""

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value: Instant | None, dialect: Dialect) -> datetime | None:
        return None if value is None else value.to_stdlib()

    def process_result_value(self, value: Any, dialect: Dialect) -> Instant | None:
        if value is None:
            return None
        # SQLite keeps no offset: the naive value read back is the UTC one written.
        return Instant(value) if value.tzinfo else PlainDateTime(value).assume_utc()


class AppInstallation(SQLModel, table=True):
    __tablename__ = "app_installation"

    id: int | None = Field(default=None, primary_key=True)
    auth_token: str
    installed_at: Instant = Field(default_factory=Instant.now, sa_type=InstantType)


class ProcessedAction(SQLModel, table=True):
    __tablename__ = "processed_action"

    id: int | None = Field(default=None, primary_key=True)
    idempotency_key: str = Field(unique=True, index=True)
    response: str | None = Field(default=None)
    created_at: Instant = Field(default_factory=Instant.now, sa_type=InstantType)


_engine: AsyncEngine | None = None


def get_engine() -> AsyncEngine:
    global _engine
    if _engine is None:
        _engine = create_async_engine(settings.database_url, echo=False)
    return _engine


async def reset_engine() -> None:
    global _engine
    if _engine is not None:
        await _engine.dispose()
        _engine = None


async def init_db() -> None:
    async with get_engine().begin() as connection:
        await connection.run_sync(SQLModel.metadata.create_all)


async def store_auth_token(token: str) -> None:
    async with AsyncSession(get_engine()) as session:
        for row in (await session.exec(select(AppInstallation))).all():
            await session.delete(row)
        session.add(AppInstallation(auth_token=token))
        await session.commit()


async def read_auth_token() -> str | None:
    async with AsyncSession(get_engine()) as session:
        installation = (await session.exec(select(AppInstallation))).first()
        return installation.auth_token if installation else None


async def replay_action(idempotency_key: str) -> dict[str, Any] | None:
    """The response already sent for this key, or None if there is none yet."""
    async with AsyncSession(get_engine()) as session:
        row = (
            await session.exec(
                select(ProcessedAction).where(ProcessedAction.idempotency_key == idempotency_key)
            )
        ).first()
        if row is None or row.response is None:
            return None
        parsed: dict[str, Any] = json.loads(row.response)
        return parsed


async def claim_action(idempotency_key: str) -> bool:
    """Reserve this key for the current delivery, False if another one has it."""
    async with AsyncSession(get_engine()) as session:
        session.add(ProcessedAction(idempotency_key=idempotency_key))
        try:
            await session.commit()
        except IntegrityError:
            await session.rollback()
            return False
    return True


async def record_action_response(idempotency_key: str, response: dict[str, Any]) -> None:
    async with AsyncSession(get_engine()) as session:
        row = (
            await session.exec(
                select(ProcessedAction).where(ProcessedAction.idempotency_key == idempotency_key)
            )
        ).first()
        if row is None:
            row = ProcessedAction(idempotency_key=idempotency_key)
        row.response = json.dumps(response)
        session.add(row)
        await session.commit()


async def release_action(idempotency_key: str) -> None:
    """Drop an unfinished claim so a later delivery can take it."""
    async with AsyncSession(get_engine()) as session:
        row = (
            await session.exec(
                select(ProcessedAction).where(
                    ProcessedAction.idempotency_key == idempotency_key,
                    ProcessedAction.response == None,  # noqa: E711
                )
            )
        ).first()
        if row is not None:
            await session.delete(row)
            await session.commit()
