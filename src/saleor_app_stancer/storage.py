"""Persistence: the Saleor install token, and the replay log for requested actions."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from functools import lru_cache
from typing import Any

from sqlalchemy import Engine
from sqlalchemy.exc import IntegrityError
from sqlmodel import Field, Session, SQLModel, create_engine, select

from saleor_app_stancer.config import settings


class AppInstallation(SQLModel, table=True):
    __tablename__ = "app_installation"

    id: int | None = Field(default=None, primary_key=True)
    auth_token: str
    installed_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class ProcessedAction(SQLModel, table=True):
    __tablename__ = "processed_action"

    id: int | None = Field(default=None, primary_key=True)
    idempotency_key: str = Field(unique=True, index=True)
    response: str | None = Field(default=None)
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


@lru_cache(maxsize=1)
def get_engine() -> Engine:
    return create_engine(settings.database_url, echo=False)


def reset_engine() -> None:
    get_engine.cache_clear()


def init_db() -> None:
    SQLModel.metadata.create_all(get_engine())


def store_auth_token(token: str) -> None:
    with Session(get_engine()) as session:
        for row in session.exec(select(AppInstallation)).all():
            session.delete(row)
        session.add(AppInstallation(auth_token=token))
        session.commit()


def read_auth_token() -> str | None:
    with Session(get_engine()) as session:
        installation = session.exec(select(AppInstallation)).first()
        return installation.auth_token if installation else None


def replay_action(idempotency_key: str) -> dict[str, Any] | None:
    """The response already sent for this key, or None if there is none yet."""
    with Session(get_engine()) as session:
        row = session.exec(
            select(ProcessedAction).where(ProcessedAction.idempotency_key == idempotency_key)
        ).first()
        if row is None or row.response is None:
            return None
        parsed: dict[str, Any] = json.loads(row.response)
        return parsed


def claim_action(idempotency_key: str) -> bool:
    """Reserve this key for the current delivery, False if another one has it."""
    with Session(get_engine()) as session:
        session.add(ProcessedAction(idempotency_key=idempotency_key))
        try:
            session.commit()
        except IntegrityError:
            session.rollback()
            return False
    return True


def record_action_response(idempotency_key: str, response: dict[str, Any]) -> None:
    with Session(get_engine()) as session:
        row = session.exec(
            select(ProcessedAction).where(ProcessedAction.idempotency_key == idempotency_key)
        ).first()
        if row is None:
            row = ProcessedAction(idempotency_key=idempotency_key)
        row.response = json.dumps(response)
        session.add(row)
        session.commit()


def release_action(idempotency_key: str) -> None:
    """Drop an unfinished claim so a later delivery can take it."""
    with Session(get_engine()) as session:
        row = session.exec(
            select(ProcessedAction).where(
                ProcessedAction.idempotency_key == idempotency_key,
                ProcessedAction.response == None,  # noqa: E711
            )
        ).first()
        if row is not None:
            session.delete(row)
            session.commit()
