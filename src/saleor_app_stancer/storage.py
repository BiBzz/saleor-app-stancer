"""Persistence: the Saleor install token, the replay log for requested actions, and unsettled payments."""

from __future__ import annotations

import json
from typing import Any

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlmodel import Field, SQLModel, select
from sqlmodel.ext.asyncio.session import AsyncSession
from whenever import Instant

from saleor_app_stancer.columns import InstantType
from saleor_app_stancer.config import settings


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


class PendingPayment(SQLModel, table=True):
    """A payment intent whose outcome Saleor has not been told yet."""

    __tablename__ = "pending_payment"

    id: int | None = Field(default=None, primary_key=True)
    payment_intent_id: str = Field(unique=True, index=True)
    transaction_id: str
    amount: float
    auto_capture: bool
    created_at: Instant = Field(default_factory=Instant.now, sa_type=InstantType)
    refusals: int = 0
    retry_at: Instant | None = Field(default=None, sa_type=InstantType)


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


async def track_payment(payment: PendingPayment) -> None:
    async with AsyncSession(get_engine()) as session:
        session.add(payment)
        try:
            await session.commit()
        except IntegrityError:
            await session.rollback()


async def save_payment(payment: PendingPayment) -> None:
    async with AsyncSession(get_engine()) as session:
        session.add(payment)
        await session.commit()


async def pending_payments(created_before: Instant) -> list[PendingPayment]:
    async with AsyncSession(get_engine()) as session:
        rows = await session.exec(select(PendingPayment).where(PendingPayment.created_at <= created_before))
        return list(rows.all())


async def forget_payment(payment_intent_id: str) -> None:
    async with AsyncSession(get_engine()) as session:
        for row in (
            await session.exec(
                select(PendingPayment).where(PendingPayment.payment_intent_id == payment_intent_id)
            )
        ).all():
            await session.delete(row)
        await session.commit()
