"""Saleor 3.23 retries a requested action with the same idempotency key."""

from __future__ import annotations

from typing import Any

import pytest

from saleor_app_stancer import handlers, stancer, storage
from tests.test_handlers import StancerSpy, session_payload


@pytest.fixture
def spy(monkeypatch: pytest.MonkeyPatch) -> StancerSpy:
    instance = StancerSpy()
    for name in (
        "create_payment_intent",
        "get_payment_intent",
        "capture_payment_intent",
        "refund_payment_intent",
        "cancel_payment_intent",
    ):
        monkeypatch.setattr(stancer, name, getattr(instance, name))
    return instance


async def test_a_replayed_refund_is_sent_to_stancer_once(spy: StancerSpy) -> None:
    payload = session_payload(idempotencyKey="refund-1")

    first = await handlers.handle_transaction_refund_requested(payload)
    second = await handlers.handle_transaction_refund_requested(payload)

    assert first == second
    assert spy.calls == [("refund", ("paym_1", 42.5))]


async def test_a_replayed_cancelation_is_sent_to_stancer_once(spy: StancerSpy) -> None:
    payload = session_payload(idempotencyKey="cancel-1")

    first = await handlers.handle_transaction_cancelation_requested(payload)
    second = await handlers.handle_transaction_cancelation_requested(payload)

    assert first == second
    assert spy.calls == [("cancel", "paym_1")]


async def test_a_replayed_charge_is_sent_to_stancer_once(spy: StancerSpy) -> None:
    payload = session_payload(idempotencyKey="charge-1")

    first = await handlers.handle_transaction_charge_requested(payload)
    second = await handlers.handle_transaction_charge_requested(payload)

    assert first == second
    assert spy.calls == [("get", "paym_1")]


async def test_a_replayed_initialize_creates_one_payment_intent(spy: StancerSpy) -> None:
    payload = session_payload(idempotencyKey="init-1", data={"returnUrl": "https://shop.example.com/r"})

    first = await handlers.handle_transaction_initialize_session(payload)
    second = await handlers.handle_transaction_initialize_session(payload)

    assert first == second
    assert len([call for call in spy.calls if call[0] == "create"]) == 1


async def test_a_new_key_runs_the_action_again(spy: StancerSpy) -> None:
    await handlers.handle_transaction_refund_requested(session_payload(idempotencyKey="refund-1"))
    await handlers.handle_transaction_refund_requested(session_payload(idempotencyKey="refund-2"))

    assert len(spy.calls) == 2


async def test_an_event_without_a_key_is_not_deduplicated(spy: StancerSpy) -> None:
    payload = session_payload()
    payload.pop("idempotencyKey")

    await handlers.handle_transaction_refund_requested(payload)
    await handlers.handle_transaction_refund_requested(payload)

    assert len(spy.calls) == 2


async def test_a_failed_delivery_can_be_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    attempts: list[int] = []

    async def flaky(payment_intent_id: str, amount: float | None = None) -> dict[str, Any]:
        attempts.append(1)
        if len(attempts) == 1:
            raise RuntimeError("network down")
        return {"id": "refd_1", "status": "refunded"}

    monkeypatch.setattr(stancer, "refund_payment_intent", flaky)
    payload = session_payload(idempotencyKey="refund-flaky")

    with pytest.raises(RuntimeError):
        await handlers.handle_transaction_refund_requested(payload)

    response = await handlers.handle_transaction_refund_requested(payload)

    assert response["result"] == "REFUND_SUCCESS"
    assert len(attempts) == 2


async def test_a_delivery_still_in_flight_is_refused_rather_than_run_twice(spy: StancerSpy) -> None:
    await storage.claim_action("refund-busy")

    response = await handlers.handle_transaction_refund_requested(
        session_payload(idempotencyKey="refund-busy")
    )

    assert response["result"] == "REFUND_FAILURE"
    assert response["message"] == handlers.CONFLICT_MESSAGE
    assert spy.calls == []
