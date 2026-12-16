"""Payments the customer never came back from are settled by polling Stancer."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Any

import pytest
from fastapi import status
from httpx2 import AsyncClient, MockTransport, Request, Response
from whenever import Instant, TimeDelta

from saleor_app_stancer import handlers, reconcile, storage
from saleor_app_stancer.app import app, lifespan
from saleor_app_stancer.config import settings
from tests.conftest import FakeStancer
from tests.test_handlers import session_payload

NOW = Instant.from_utc(2026, 12, 16, 12)


class FakeSaleor:
    """Saleor's GraphQL endpoint, answering transactionEventReport."""

    def __init__(self) -> None:
        self.errors: list[dict[str, Any]] = []
        self.already_processed = False
        self.denied = False
        self.requests: list[Request] = []

    def _handle(self, request: Request) -> Response:
        self.requests.append(request)
        if self.denied:
            body = {
                "data": {"transactionEventReport": None},
                "errors": [{"message": "You need one of the following permissions: HANDLE_PAYMENTS"}],
            }
            return Response(status.HTTP_200_OK, json=body)
        report = {"alreadyProcessed": self.already_processed, "errors": self.errors}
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
        ("authorized", True, "AUTHORIZATION_SUCCESS"),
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


async def test_a_refused_report_is_retried_later_and_later_then_dropped(
    stancer_api: FakeStancer, saleor: FakeSaleor, http: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "reconcile_max_refusals", 3)
    saleor.errors = [{"field": "amount", "code": "INCORRECT_DETAILS", "message": "Amount differs"}]
    await track(TimeDelta(hours=1))

    await reconcile.reconcile_payments(http, NOW)
    await reconcile.reconcile_payments(http, NOW + TimeDelta(minutes=9))
    assert len(saleor.requests) == 1
    [payment] = await storage.pending_payments(created_before=NOW)
    assert (payment.refusals, payment.retry_at) == (1, NOW + TimeDelta(minutes=10))

    await reconcile.reconcile_payments(http, NOW + TimeDelta(minutes=10))
    assert len(saleor.requests) == 2
    assert await tracked() == ["pi_1"]

    await reconcile.reconcile_payments(http, NOW + TimeDelta(minutes=30))
    assert len(saleor.requests) == 3
    assert await tracked() == []


async def test_a_report_saleor_already_has_is_forgotten(
    stancer_api: FakeStancer, saleor: FakeSaleor, http: AsyncClient
) -> None:
    saleor.already_processed = True
    await track(TimeDelta(hours=1))

    await reconcile.reconcile_payments(http, NOW)

    assert len(saleor.requests) == 1
    assert await tracked() == []


async def test_a_denied_report_is_retried_on_every_run(
    stancer_api: FakeStancer, saleor: FakeSaleor, http: AsyncClient
) -> None:
    saleor.denied = True
    await track(TimeDelta(hours=1))

    await reconcile.reconcile_payments(http, NOW)
    await reconcile.reconcile_payments(http, NOW)

    assert len(saleor.requests) == 2
    [payment] = await storage.pending_payments(created_before=NOW)
    assert (payment.refusals, payment.retry_at) == (0, None)


async def test_an_intent_stancer_does_not_know_is_forgotten(
    stancer_api: FakeStancer, saleor: FakeSaleor, http: AsyncClient
) -> None:
    stancer_api.errors[("GET", "/v2/payment_intents/pi_1")] = Response(status.HTTP_404_NOT_FOUND, json={})
    await track(TimeDelta(hours=1))

    await reconcile.reconcile_payments(http, NOW)

    assert saleor.requests == []
    assert await tracked() == []


async def test_a_capture_under_way_is_neither_reported_nor_canceled(
    stancer_api: FakeStancer, saleor: FakeSaleor, http: AsyncClient
) -> None:
    stancer_api.intent_status = "processing"
    await track(TimeDelta(hours=48))

    await reconcile.reconcile_payments(http, NOW)

    assert stancer_api.calls == [("GET", "/v2/payment_intents/pi_1")]
    assert saleor.requests == []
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


@pytest.mark.parametrize("intent_status", ["captured", "require_payment_method"])
async def test_the_customer_return_leaves_the_intent_to_the_reconciliation(
    stancer_api: FakeStancer, intent_status: str
) -> None:
    stancer_api.intent_status = intent_status
    await track(TimeDelta(hours=1))

    await handlers.handle_transaction_process_session(session_payload())

    assert await tracked() == ["pi_1"]


async def test_initialize_does_not_track_an_intent_without_a_transaction(stancer_api: FakeStancer) -> None:
    await handlers.handle_transaction_initialize_session(session_payload(transaction={"id": None}))

    assert await storage.pending_payments(created_before=Instant.now()) == []


async def test_initialize_does_not_track_an_intent_without_an_amount(stancer_api: FakeStancer) -> None:
    await handlers.handle_transaction_initialize_session(
        session_payload(action={"actionType": "CHARGE", "currency": "EUR"})
    )

    assert await storage.pending_payments(created_before=Instant.now()) == []


async def test_a_capture_stancer_has_not_executed_yet_stays_pending(
    stancer_api: FakeStancer, saleor: FakeSaleor, http: AsyncClient
) -> None:
    stancer_api.intent_status = "authorized"
    stancer_api.capture_status = "processing"

    response = await handlers.handle_transaction_charge_requested(session_payload())

    assert "result" not in response
    assert response["pspReference"] == "pi_1"
    [payment] = await storage.pending_payments(created_before=Instant.now())
    assert (payment.transaction_id, payment.amount) == ("VHJhbnM6MQ==", 42.5)

    stancer_api.intent_status = "captured"
    await reconcile.reconcile_payments(http, Instant.now() + TimeDelta(hours=1))

    assert [report["type"] for report in saleor.reports] == ["CHARGE_SUCCESS"]
    assert await tracked() == []


async def test_a_canceled_intent_is_no_longer_tracked(stancer_api: FakeStancer) -> None:
    await track(TimeDelta(hours=1))

    await handlers.handle_transaction_cancelation_requested(session_payload())

    assert await tracked() == []


async def test_the_loop_outlives_a_failed_run_until_canceled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "reconcile_interval_seconds", 0)
    runs: list[Instant] = []
    second_run = asyncio.Event()

    async def flaky(_http: AsyncClient, now: Instant) -> None:
        runs.append(now)
        if len(runs) == 1:
            raise RuntimeError("Saleor is down")
        second_run.set()

    monkeypatch.setattr(reconcile, "reconcile_payments", flaky)
    loop = asyncio.create_task(reconcile.run_forever())

    await asyncio.wait_for(second_run.wait(), timeout=5)
    loop.cancel()

    with pytest.raises(asyncio.CancelledError):
        await loop
    assert len(runs) >= 2


async def test_the_app_stops_the_loop_on_shutdown(monkeypatch: pytest.MonkeyPatch) -> None:
    started = asyncio.Event()
    stopped = asyncio.Event()

    async def run_forever() -> None:
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            stopped.set()

    monkeypatch.setattr(reconcile, "run_forever", run_forever)

    async with lifespan(app):
        await asyncio.wait_for(started.wait(), timeout=5)

    assert stopped.is_set()
