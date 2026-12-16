"""Payments the customer never came back from are settled by polling Stancer."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

import pytest
from fastapi import status
from httpx2 import AsyncClient, MockTransport, Request, Response
from whenever import Instant, TimeDelta

from saleor_app_stancer import handlers, reconcile, storage
from tests.conftest import FakeStancer
from tests.test_handlers import session_payload

NOW = Instant.from_utc(2026, 12, 16, 12)


class FakeSaleor:
    """Saleor's GraphQL endpoint, answering transactionEventReport."""

    def __init__(self) -> None:
        self.errors: list[dict[str, Any]] = []
        self.requests: list[Request] = []

    def _handle(self, request: Request) -> Response:
        self.requests.append(request)
        report = {"alreadyProcessed": False, "errors": self.errors}
        return Response(status.HTTP_200_OK, json={"data": {"transactionEventReport": report}})

    @property
    def reports(self) -> list[dict[str, Any]]:
        return [json.loads(request.content)["variables"] for request in self.requests]


@pytest.fixture
def saleor() -> FakeSaleor:
    return FakeSaleor()


@pytest.fixture
async def http(saleor: FakeSaleor) -> AsyncIterator[AsyncClient]:
    """A client to the fake Saleor, once the app is installed there."""
    await storage.store_auth_token("app-token")
    async with AsyncClient(transport=MockTransport(saleor._handle)) as client:
        yield client


async def track(age: TimeDelta, *, auto_capture: bool = True) -> None:
    await storage.track_payment(
        storage.PendingPayment(
            payment_intent_id="pi_1",
            transaction_id="VHJhbnM6MQ==",
            amount=42.5,
            auto_capture=auto_capture,
            created_at=NOW - age,
        )
    )


async def tracked() -> list[str]:
    return [payment.payment_intent_id for payment in await storage.pending_payments(created_before=NOW)]


async def test_initialize_tracks_the_new_intent(stancer_api: FakeStancer) -> None:
    await handlers.handle_transaction_initialize_session(session_payload())

    [payment] = await storage.pending_payments(created_before=Instant.now())
    assert (payment.payment_intent_id, payment.transaction_id) == ("pi_1", "VHJhbnM6MQ==")
    assert (payment.amount, payment.auto_capture) == (42.5, True)


@pytest.mark.parametrize(
    ("intent_status", "auto_capture", "event"),
    [
        ("captured", True, "CHARGE_SUCCESS"),
        ("authorized", False, "AUTHORIZATION_SUCCESS"),
        ("unpaid", True, "CHARGE_FAILURE"),
    ],
)
async def test_a_settled_intent_is_reported_to_saleor_once(
    stancer_api: FakeStancer,
    saleor: FakeSaleor,
    http: AsyncClient,
    intent_status: str,
    auto_capture: bool,
    event: str,
) -> None:
    stancer_api.intent_status = intent_status
    stancer_api.auto_capture = auto_capture
    await track(TimeDelta(hours=1), auto_capture=auto_capture)

    await reconcile.reconcile_payments(http, NOW)
    await reconcile.reconcile_payments(http, NOW)

    [report] = saleor.reports
    assert report["id"] == "VHJhbnM6MQ=="
    assert (report["pspReference"], report["type"], report["amount"]) == ("pi_1", event, 42.5)
    assert saleor.requests[0].headers["Authorization"] == "Bearer app-token"
    assert await tracked() == []


async def test_a_recent_intent_is_left_to_the_customer(
    stancer_api: FakeStancer, saleor: FakeSaleor, http: AsyncClient
) -> None:
    await track(TimeDelta(minutes=5))

    await reconcile.reconcile_payments(http, NOW)

    assert stancer_api.calls == []
    assert await tracked() == ["pi_1"]


async def test_an_intent_still_awaiting_payment_is_kept(
    stancer_api: FakeStancer, saleor: FakeSaleor, http: AsyncClient
) -> None:
    stancer_api.intent_status = "require_authentication"
    await track(TimeDelta(hours=1))

    await reconcile.reconcile_payments(http, NOW)

    assert saleor.requests == []
    assert await tracked() == ["pi_1"]


async def test_an_abandoned_intent_is_canceled_then_reported_failed(
    stancer_api: FakeStancer, saleor: FakeSaleor, http: AsyncClient
) -> None:
    stancer_api.intent_status = "require_payment_method"
    await track(TimeDelta(hours=48))

    await reconcile.reconcile_payments(http, NOW)

    assert stancer_api.calls == [("GET", "/v2/payment_intents/pi_1"), ("DELETE", "/v2/payment_intents/pi_1")]
    assert [report["type"] for report in saleor.reports] == ["CHARGE_FAILURE"]
    assert await tracked() == []


async def test_a_refused_report_is_retried_on_the_next_run(
    stancer_api: FakeStancer, saleor: FakeSaleor, http: AsyncClient
) -> None:
    saleor.errors = [{"field": "id", "code": "NOT_FOUND", "message": "Couldn't resolve id"}]
    await track(TimeDelta(hours=1))

    await reconcile.reconcile_payments(http, NOW)

    assert await tracked() == ["pi_1"]


async def test_a_stancer_error_is_retried_on_the_next_run(
    stancer_api: FakeStancer, saleor: FakeSaleor, http: AsyncClient
) -> None:
    stancer_api.errors[("GET", "/v2/payment_intents/pi_1")] = Response(
        status.HTTP_500_INTERNAL_SERVER_ERROR, json={}
    )
    await track(TimeDelta(hours=1))

    await reconcile.reconcile_payments(http, NOW)

    assert saleor.requests == []
    assert await tracked() == ["pi_1"]


async def test_nothing_is_reported_before_the_app_is_installed(
    stancer_api: FakeStancer, saleor: FakeSaleor
) -> None:
    await track(TimeDelta(hours=1))

    async with AsyncClient(transport=MockTransport(saleor._handle)) as http:
        await reconcile.reconcile_payments(http, NOW)

    assert stancer_api.calls == []
    assert saleor.requests == []


@pytest.mark.parametrize(("intent_status", "kept"), [("captured", []), ("require_payment_method", ["pi_1"])])
async def test_the_customer_return_settles_the_intent_first(
    stancer_api: FakeStancer, intent_status: str, kept: list[str]
) -> None:
    stancer_api.intent_status = intent_status
    await track(TimeDelta(hours=1))

    await handlers.handle_transaction_process_session(session_payload())

    assert await tracked() == kept


async def test_a_canceled_intent_is_no_longer_tracked(stancer_api: FakeStancer) -> None:
    await track(TimeDelta(hours=1))

    await handlers.handle_transaction_cancelation_requested(session_payload())

    assert await tracked() == []
