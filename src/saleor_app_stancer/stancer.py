"""The Stancer client, built from this app's settings, and how its statuses read for Saleor."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from aiostancer import Stancer, StancerSettings
from aiostancer.types import PaymentIntentStatus, RefundStatus

from saleor_app_stancer.config import settings

PENDING_INTENT_STATUSES = frozenset(
    {
        PaymentIntentStatus.REQUIRE_PAYMENT_METHOD,
        PaymentIntentStatus.REQUIRE_AUTHENTICATION,
        PaymentIntentStatus.REQUIRE_AUTHORIZATION,
    }
)
SUCCESSFUL_INTENT_STATUSES = frozenset(
    {PaymentIntentStatus.AUTHORIZED, PaymentIntentStatus.PROCESSING, PaymentIntentStatus.CAPTURED}
)
FAILED_REFUND_STATUSES = frozenset(
    {RefundStatus.NOT_HONORED, RefundStatus.PAYMENT_CANCELED, RefundStatus.FAILED}
)


def intent_result(status: PaymentIntentStatus, *, auto_capture: bool) -> str:
    """The Saleor result a payment intent in this status stands for."""
    flow = "CHARGE" if auto_capture else "AUTHORIZATION"
    if status == PaymentIntentStatus.AUTHORIZED:
        return f"{flow}_SUCCESS"
    if status in SUCCESSFUL_INTENT_STATUSES:
        return "CHARGE_SUCCESS"
    if status in PENDING_INTENT_STATUSES:
        return f"{flow}_ACTION_REQUIRED"
    return f"{flow}_FAILURE"


def to_minor_units(amount: float) -> int:
    return round(float(amount) * 100)


@asynccontextmanager
async def connect() -> AsyncIterator[Stancer]:
    """A client whose whole exchange, retries included, ends within STANCER_TIMEOUT_SECONDS."""
    client = Stancer(
        secret_key=settings.stancer_secret_key,
        api_url=settings.stancer_api_url,
        settings=StancerSettings(
            timeout=settings.stancer_timeout_seconds, retry_timeout=settings.stancer_timeout_seconds
        ),
    )
    async with asyncio.timeout(settings.stancer_timeout_seconds), client:
        yield client
