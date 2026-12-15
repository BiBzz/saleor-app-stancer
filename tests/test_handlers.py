from __future__ import annotations

from typing import Any

import pytest

from saleor_app_stancer import handlers, stancer
from saleor_app_stancer.config import settings


def session_payload(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "transaction": {"id": "VHJhbnM6MQ==", "pspReference": "paym_1"},
        "action": {"actionType": "CHARGE", "amount": 42.5, "currency": "EUR"},
        "sourceObject": {"__typename": "Checkout", "id": "Q2hlY2s6MQ==", "channel": {"slug": "shop"}},
        "data": {},
        "merchantReference": "ref-1",
        "idempotencyKey": "key-1",
    }
    payload.update(overrides)
    return payload


class StancerSpy:
    def __init__(self, status: str = "captured", refund_status: str = "refunded") -> None:
        self.status = status
        self.refund_status = refund_status
        self.calls: list[tuple[str, Any]] = []

    async def create_payment_intent(self, *, amount: float, currency: str, return_url: str) -> dict[str, Any]:
        self.calls.append(("create", (amount, currency, return_url)))
        return {"id": "paym_1", "url": "https://payment.stancer.com/paym_1", "status": self.status}

    async def get_payment_intent(self, payment_intent_id: str) -> dict[str, Any]:
        self.calls.append(("get", payment_intent_id))
        return {"id": payment_intent_id, "status": self.status}

    async def capture_payment_intent(self, payment_intent_id: str) -> dict[str, Any]:
        self.calls.append(("capture", payment_intent_id))
        return {"id": payment_intent_id, "status": "captured"}

    async def refund_payment_intent(
        self, payment_intent_id: str, amount: float | None = None
    ) -> dict[str, Any]:
        self.calls.append(("refund", (payment_intent_id, amount)))
        return {"id": "refd_1", "status": self.refund_status}

    async def cancel_payment_intent(self, payment_intent_id: str) -> dict[str, Any]:
        self.calls.append(("cancel", payment_intent_id))
        return {"id": payment_intent_id, "status": "canceled"}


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


async def test_gateway_initialize_hands_back_no_client_configuration() -> None:
    assert await handlers.handle_payment_gateway_initialize_session({}) == {"data": {}}


async def test_initialize_returns_the_hosted_page_url(spy: StancerSpy) -> None:
    response = await handlers.handle_transaction_initialize_session(
        session_payload(data={"returnUrl": "https://shop.example.com/return"})
    )

    assert response["result"] == "CHARGE_ACTION_REQUIRED"
    assert response["pspReference"] == "paym_1"
    assert response["amount"] == 42.5
    assert response["data"] == {"redirectUrl": "https://payment.stancer.com/paym_1"}
    assert spy.calls == [("create", (42.5, "EUR", "https://shop.example.com/return"))]


async def test_initialize_falls_back_to_the_channel_return_url(
    spy: StancerSpy, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "return_urls", {"shop": "https://shop.example.com/back"})

    await handlers.handle_transaction_initialize_session(session_payload())

    assert spy.calls == [("create", (42.5, "EUR", "https://shop.example.com/back"))]


async def test_initialize_reports_a_stancer_error_without_a_psp_reference(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def failing(**_kwargs: Any) -> dict[str, Any]:
        raise stancer.StancerError("boom")

    monkeypatch.setattr(stancer, "create_payment_intent", failing)

    response = await handlers.handle_transaction_initialize_session(session_payload())

    assert response["result"] == "CHARGE_FAILURE"
    assert "pspReference" not in response
    assert response["message"] == "boom"


@pytest.mark.parametrize(
    ("status", "result"),
    [
        ("captured", "CHARGE_SUCCESS"),
        ("authorized", "CHARGE_SUCCESS"),
        ("require_authentication", "CHARGE_ACTION_REQUIRED"),
        ("require_payment_method", "CHARGE_ACTION_REQUIRED"),
        ("unpaid", "CHARGE_FAILURE"),
        ("canceled", "CHARGE_FAILURE"),
    ],
)
async def test_process_maps_every_intent_status(spy: StancerSpy, status: str, result: str) -> None:
    spy.status = status

    response = await handlers.handle_transaction_process_session(session_payload())

    assert response["result"] == result
    assert response["pspReference"] == "paym_1"


async def test_charge_captures_an_authorized_intent(spy: StancerSpy) -> None:
    spy.status = "authorized"

    response = await handlers.handle_transaction_charge_requested(session_payload())

    assert response["result"] == "CHARGE_SUCCESS"
    assert spy.calls == [("get", "paym_1"), ("capture", "paym_1")]


async def test_charge_fails_on_an_unfinished_intent(spy: StancerSpy) -> None:
    spy.status = "require_authentication"

    response = await handlers.handle_transaction_charge_requested(session_payload())

    assert response["result"] == "CHARGE_FAILURE"
    assert "require_authentication" in response["message"]


@pytest.mark.parametrize(
    ("status", "result"),
    [
        ("refunded", "REFUND_SUCCESS"),
        ("to_refund", "REFUND_SUCCESS"),
        ("failed", "REFUND_FAILURE"),
        ("not_honored", "REFUND_FAILURE"),
    ],
)
async def test_refund_maps_every_refund_status(spy: StancerSpy, status: str, result: str) -> None:
    spy.refund_status = status

    response = await handlers.handle_transaction_refund_requested(session_payload())

    assert response["result"] == result


async def test_cancelation_uses_the_amount_saleor_now_sends(spy: StancerSpy) -> None:
    payload = session_payload(action={"actionType": "CANCEL", "amount": 42.5, "currency": "EUR"})

    response = await handlers.handle_transaction_cancelation_requested(payload)

    assert response == {
        "result": "CANCEL_SUCCESS",
        "time": response["time"],
        "pspReference": "paym_1",
        "amount": 42.5,
    }


async def test_amount_is_omitted_when_the_event_carries_none(spy: StancerSpy) -> None:
    payload = session_payload(action={"actionType": "CANCEL", "currency": "EUR"})

    response = await handlers.handle_transaction_cancelation_requested(payload)

    assert "amount" not in response
    assert response["result"] == "CANCEL_SUCCESS"
