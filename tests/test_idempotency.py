"""Saleor 3.23 retries a requested action with the same idempotency key."""

from __future__ import annotations

import pytest
from aiostancer import StancerTimeoutError, StancerTransportError
from fastapi import status
from httpx2 import ConnectError, ReadError, ReadTimeout, Response

from saleor_app_stancer import handlers, storage
from tests.conftest import CREATED, FakeStancer, refund
from tests.test_handlers import session_payload


async def test_a_replayed_refund_is_sent_to_stancer_once(stancer_api: FakeStancer) -> None:
    payload = session_payload(idempotencyKey="refund-1")

    first = await handlers.handle_transaction_refund_requested(payload)
    second = await handlers.handle_transaction_refund_requested(payload)

    assert first == second
    assert stancer_api.calls == [("POST", "/v2/payment_intents/pi_1/refund")]


async def test_a_replayed_cancelation_is_sent_to_stancer_once(stancer_api: FakeStancer) -> None:
    payload = session_payload(idempotencyKey="cancel-1")

    first = await handlers.handle_transaction_cancelation_requested(payload)
    second = await handlers.handle_transaction_cancelation_requested(payload)

    assert first == second
    assert stancer_api.calls == [("DELETE", "/v2/payment_intents/pi_1")]


async def test_a_replayed_charge_is_sent_to_stancer_once(stancer_api: FakeStancer) -> None:
    payload = session_payload(idempotencyKey="charge-1")

    first = await handlers.handle_transaction_charge_requested(payload)
    second = await handlers.handle_transaction_charge_requested(payload)

    assert first == second
    assert stancer_api.calls == [("GET", "/v2/payment_intents/pi_1")]


async def test_a_replayed_initialize_creates_one_payment_intent(stancer_api: FakeStancer) -> None:
    payload = session_payload(idempotencyKey="init-1", data={"returnUrl": "https://shop.example.com/r"})

    first = await handlers.handle_transaction_initialize_session(payload)
    second = await handlers.handle_transaction_initialize_session(payload)

    assert first == second
    assert stancer_api.calls == [("POST", "/v2/payment_intents/")]


async def test_a_new_key_runs_the_action_again(stancer_api: FakeStancer) -> None:
    await handlers.handle_transaction_refund_requested(session_payload(idempotencyKey="refund-1"))
    await handlers.handle_transaction_refund_requested(session_payload(idempotencyKey="refund-2"))

    assert len(stancer_api.calls) == 2


async def test_an_event_without_a_key_is_not_deduplicated(stancer_api: FakeStancer) -> None:
    payload = session_payload()
    payload.pop("idempotencyKey")

    await handlers.handle_transaction_refund_requested(payload)
    await handlers.handle_transaction_refund_requested(payload)

    assert len(stancer_api.calls) == 2


async def test_a_refund_stancer_never_received_can_be_retried(stancer_api: FakeStancer) -> None:
    stancer_api.errors[("POST", "/v2/payment_intents/pi_1/refund")] = ConnectError("connection refused")
    payload = session_payload(idempotencyKey="refund-flaky")

    with pytest.raises(StancerTransportError):
        await handlers.handle_transaction_refund_requested(payload)

    response = await handlers.handle_transaction_refund_requested(payload)

    assert response["result"] == "REFUND_SUCCESS"
    assert len(stancer_api.calls) == 2


async def test_a_delivery_still_in_flight_is_refused_rather_than_run_twice(stancer_api: FakeStancer) -> None:
    await storage.claim_action("refund-busy")

    response = await handlers.handle_transaction_refund_requested(
        session_payload(idempotencyKey="refund-busy")
    )

    assert response["result"] == "REFUND_FAILURE"
    assert response["message"] == handlers.CONFLICT_MESSAGE
    assert stancer_api.calls == []


@pytest.mark.parametrize(
    "error",
    [
        ReadError("connection reset"),
        ReadTimeout("no answer"),
        Response(status.HTTP_504_GATEWAY_TIMEOUT),
        Response(status.HTTP_500_INTERNAL_SERVER_ERROR),
        Response(status.HTTP_200_OK, json={**refund("refunded"), "date_bank": CREATED}),
    ],
    ids=["read-error", "read-timeout", "gateway-timeout", "server-error", "unreadable-answer"],
)
async def test_a_refund_stancer_may_have_made_stays_pending_and_is_not_sent_again(
    stancer_api: FakeStancer, error: Response | Exception
) -> None:
    stancer_api.errors[("POST", "/v2/payment_intents/pi_1/refund")] = error
    payload = session_payload(idempotencyKey="refund-unknown")

    first = await handlers.handle_transaction_refund_requested(payload)
    second = await handlers.handle_transaction_refund_requested(payload)

    assert "result" not in first
    assert first["pspReference"] == "pi_1"
    assert handlers.UNKNOWN_REFUND_MESSAGE in first["message"]
    assert second == first
    assert stancer_api.calls == [("POST", "/v2/payment_intents/pi_1/refund")]


async def test_a_timed_out_charge_releases_its_key_for_the_next_delivery(stancer_api: FakeStancer) -> None:
    stancer_api.errors[("GET", "/v2/payment_intents/pi_1")] = ReadTimeout("no answer")
    payload = session_payload(idempotencyKey="charge-slow")

    with pytest.raises(StancerTimeoutError):
        await handlers.handle_transaction_charge_requested(payload)

    response = await handlers.handle_transaction_charge_requested(payload)

    assert response["result"] == "CHARGE_SUCCESS"
    assert stancer_api.calls == [("GET", "/v2/payment_intents/pi_1"), ("GET", "/v2/payment_intents/pi_1")]
