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
# PAYMENT_CANCELED is not a failure: a refund before settlement cancels the payment, nothing is charged.
FAILED_REFUND_STATUSES = frozenset({RefundStatus.NOT_HONORED, RefundStatus.FAILED})
# Saleor results that a later read of the intent can still change.
UNSETTLED_RESULT_SUFFIXES = ("_ACTION_REQUIRED", "_REQUEST")


def intent_result(status: PaymentIntentStatus, *, auto_capture: bool) -> str:
    """The Saleor result a payment intent in this status stands for."""
    flow = "CHARGE" if auto_capture else "AUTHORIZATION"
    if status == PaymentIntentStatus.CAPTURED:
        return "CHARGE_SUCCESS"
    # Stancer captures an authorized intent only when asked, even one created with capture=true.
    if status == PaymentIntentStatus.AUTHORIZED:
        return "AUTHORIZATION_SUCCESS"
    if status == PaymentIntentStatus.PROCESSING:
        return "CHARGE_REQUEST"
    if status in PENDING_INTENT_STATUSES:
        return f"{flow}_ACTION_REQUIRED"
    return f"{flow}_FAILURE"


def is_settled(result: str) -> bool:
    return not result.endswith(UNSETTLED_RESULT_SUFFIXES)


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
