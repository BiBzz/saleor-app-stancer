from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

import pytest
from fastapi import status
from httpx2 import ConnectError, ReadTimeout, Response

from saleor_app_stancer import handlers
from saleor_app_stancer.config import settings
from tests.conftest import FakeStancer


def session_payload(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "transaction": {"id": "VHJhbnM6MQ==", "pspReference": "pi_1"},
        "action": {"actionType": "CHARGE", "amount": 42.5, "currency": "EUR"},
        "sourceObject": {"__typename": "Checkout", "id": "Q2hlY2s6MQ==", "channel": {"slug": "shop"}},
        "data": {},
        "merchantReference": "ref-1",
        "idempotencyKey": "key-1",
    }
    payload.update(overrides)
    return payload


async def test_gateway_initialize_hands_back_no_client_configuration() -> None:
    assert await handlers.handle_payment_gateway_initialize_session({}) == {"data": {}}


async def test_initialize_returns_the_hosted_page_url(stancer_api: FakeStancer) -> None:
    response = await handlers.handle_transaction_initialize_session(
        session_payload(data={"returnUrl": "https://shop.example.com/return"})
    )

    assert response["result"] == "CHARGE_ACTION_REQUIRED"
    assert response["pspReference"] == "pi_1"
    assert response["amount"] == 42.5
    assert response["data"] == {"redirectUrl": "https://payment.stancer.com/pi_1"}
    assert stancer_api.calls == [("POST", "/v2/payment_intents/")]


async def test_initialize_falls_back_to_the_channel_return_url(
    stancer_api: FakeStancer, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "return_urls", {"shop": "https://shop.example.com/back"})

    await handlers.handle_transaction_initialize_session(session_payload())

    assert stancer_api.last_body["return_url"] == "https://shop.example.com/back"


async def test_initialize_ignores_a_return_url_on_another_site(
    stancer_api: FakeStancer, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "return_urls", {"shop": "https://shop.example.com/back"})

    await handlers.handle_transaction_initialize_session(
        session_payload(data={"returnUrl": "https://phishing.example.net/shop.example.com/return"})
    )

    assert stancer_api.last_body["return_url"] == "https://shop.example.com/back"


async def test_initialize_reports_a_stancer_error_without_a_psp_reference(
    stancer_api: FakeStancer,
) -> None:
    stancer_api.errors[("POST", "/v2/payment_intents/")] = Response(
        status.HTTP_422_UNPROCESSABLE_CONTENT,
        json={"detail": [{"loc": ["body", "amount"], "msg": "boom", "type": "value_error"}]},
    )

    response = await handlers.handle_transaction_initialize_session(session_payload())

    assert response["result"] == "CHARGE_FAILURE"
    assert "pspReference" not in response
    assert "body.amount: boom" in response["message"]


@pytest.mark.parametrize(
    ("status", "result"),
    [
        ("captured", "CHARGE_SUCCESS"),
        ("authorized", "AUTHORIZATION_SUCCESS"),
        ("processing", "CHARGE_REQUEST"),
        ("require_authentication", "CHARGE_ACTION_REQUIRED"),
        ("require_payment_method", "CHARGE_ACTION_REQUIRED"),
        ("unpaid", "CHARGE_FAILURE"),
        ("canceled", "CHARGE_FAILURE"),
    ],
)
async def test_process_maps_every_intent_status(stancer_api: FakeStancer, status: str, result: str) -> None:
    stancer_api.intent_status = status

    response = await handlers.handle_transaction_process_session(session_payload())

    assert response["result"] == result
    assert response["pspReference"] == "pi_1"


@pytest.mark.parametrize(
    ("status", "result"),
    [
        ("authorized", "AUTHORIZATION_SUCCESS"),
        ("processing", "CHARGE_REQUEST"),
        ("captured", "CHARGE_SUCCESS"),
        ("require_authentication", "AUTHORIZATION_ACTION_REQUIRED"),
        ("canceled", "AUTHORIZATION_FAILURE"),
    ],
)
async def test_process_reports_an_authorization_when_the_intent_is_not_auto_captured(
    stancer_api: FakeStancer, status: str, result: str
) -> None:
    stancer_api.intent_status = status
    stancer_api.auto_capture = False

    response = await handlers.handle_transaction_process_session(session_payload())

    assert response["result"] == result


@pytest.mark.parametrize(
    "error",
    [
        Response(status.HTTP_500_INTERNAL_SERVER_ERROR, json={}),
        Response(status.HTTP_404_NOT_FOUND, json={}),
        ConnectError("connection refused"),
        ReadTimeout("no answer"),
    ],
)
async def test_process_answers_a_stancer_error_with_a_result_saleor_asks_again_for(
    stancer_api: FakeStancer, error: Response | Exception
) -> None:
    stancer_api.errors[("GET", "/v2/payment_intents/pi_1")] = error

    response = await handlers.handle_transaction_process_session(session_payload())

    assert response["result"] == "CHARGE_ACTION_REQUIRED"
    assert response["pspReference"] == "pi_1"


@pytest.mark.parametrize(("action_type", "capture_setting"), [("AUTHORIZATION", True), ("CHARGE", False)])
async def test_initialize_only_authorizes_when_saleor_or_the_settings_ask(
    stancer_api: FakeStancer, monkeypatch: pytest.MonkeyPatch, action_type: str, capture_setting: bool
) -> None:
    monkeypatch.setattr(settings, "stancer_capture", capture_setting)
    payload = session_payload(action={"actionType": action_type, "amount": 42.5, "currency": "EUR"})

    response = await handlers.handle_transaction_initialize_session(payload)

    assert response["result"] == "AUTHORIZATION_ACTION_REQUIRED"
    assert stancer_api.last_body["capture"] is False


async def test_charge_captures_an_authorized_intent(stancer_api: FakeStancer) -> None:
    stancer_api.intent_status = "authorized"

    response = await handlers.handle_transaction_charge_requested(session_payload())

    assert response["result"] == "CHARGE_SUCCESS"
    assert stancer_api.calls == [
        ("GET", "/v2/payment_intents/pi_1"),
        ("POST", "/v2/payment_intents/pi_1/capture"),
    ]


async def test_charge_refuses_a_partial_capture(stancer_api: FakeStancer) -> None:
    stancer_api.intent_status = "authorized"
    payload = session_payload(action={"actionType": "CHARGE", "amount": 30.0, "currency": "EUR"})

    response = await handlers.handle_transaction_charge_requested(payload)

    assert response["result"] == "CHARGE_FAILURE"
    assert response["message"] == handlers.PARTIAL_CAPTURE_MESSAGE
    assert stancer_api.calls == [("GET", "/v2/payment_intents/pi_1")]


async def test_charge_reports_the_amount_stancer_captured(stancer_api: FakeStancer) -> None:
    payload = session_payload(action={"actionType": "CHARGE", "currency": "EUR"})

    response = await handlers.handle_transaction_charge_requested(payload)

    assert response["result"] == "CHARGE_SUCCESS"
    assert response["amount"] == 42.5


async def test_charge_fails_on_an_unfinished_intent(stancer_api: FakeStancer) -> None:
    stancer_api.intent_status = "require_authentication"

    response = await handlers.handle_transaction_charge_requested(session_payload())

    assert response["result"] == "CHARGE_FAILURE"
    assert "require_authentication" in response["message"]


@pytest.mark.parametrize(
    ("status", "result"),
    [
        ("refunded", "REFUND_SUCCESS"),
        ("to_refund", "REFUND_SUCCESS"),
        ("payment_canceled", "REFUND_SUCCESS"),
        ("failed", "REFUND_FAILURE"),
        ("not_honored", "REFUND_FAILURE"),
    ],
)
async def test_refund_maps_every_refund_status(stancer_api: FakeStancer, status: str, result: str) -> None:
    stancer_api.refund_status = status

    response = await handlers.handle_transaction_refund_requested(session_payload())

    assert response["result"] == result


async def test_cancelation_uses_the_amount_saleor_now_sends(stancer_api: FakeStancer) -> None:
    payload = session_payload(action={"actionType": "CANCEL", "amount": 42.5, "currency": "EUR"})

    response = await handlers.handle_transaction_cancelation_requested(payload)

    assert response == {
        "result": "CANCEL_SUCCESS",
        "time": response["time"],
        "pspReference": "pi_1",
        "amount": 42.5,
    }


async def test_amount_is_omitted_when_the_event_carries_none(stancer_api: FakeStancer) -> None:
    payload = session_payload(action={"actionType": "CANCEL", "currency": "EUR"})

    response = await handlers.handle_transaction_cancelation_requested(payload)

    assert "amount" not in response
    assert response["result"] == "CANCEL_SUCCESS"


@pytest.mark.parametrize(
    ("handler", "result"),
    [
        (handlers.handle_transaction_process_session, "CHARGE_FAILURE"),
        (handlers.handle_transaction_charge_requested, "CHARGE_FAILURE"),
        (handlers.handle_transaction_refund_requested, "REFUND_FAILURE"),
        (handlers.handle_transaction_cancelation_requested, "CANCEL_FAILURE"),
    ],
)
async def test_a_transaction_without_a_payment_intent_fails_without_calling_stancer(
    stancer_api: FakeStancer, handler: Callable[[dict[str, Any]], Awaitable[handlers.Response]], result: str
) -> None:
    response = await handler(session_payload(transaction={"id": "VHJhbnM6MQ==", "pspReference": None}))

    assert response["result"] == result
    assert response["message"] == handlers.NO_INTENT_MESSAGE
    assert stancer_api.calls == []


@pytest.mark.parametrize(
    ("route", "handler", "result"),
    [
        (
            ("POST", "/v2/payment_intents/pi_1/capture"),
            handlers.handle_transaction_charge_requested,
            "CHARGE_FAILURE",
        ),
        (
            ("POST", "/v2/payment_intents/pi_1/refund"),
            handlers.handle_transaction_refund_requested,
            "REFUND_FAILURE",
        ),
        (
            ("DELETE", "/v2/payment_intents/pi_1"),
            handlers.handle_transaction_cancelation_requested,
            "CANCEL_FAILURE",
        ),
    ],
)
async def test_a_stancer_refusal_becomes_the_action_failure(
    stancer_api: FakeStancer,
    route: tuple[str, str],
    handler: Callable[[dict[str, Any]], Awaitable[handlers.Response]],
    result: str,
) -> None:
    stancer_api.intent_status = "authorized"
    stancer_api.errors[route] = Response(status.HTTP_409_CONFLICT, json={"error": {"message": "not allowed"}})

    response = await handler(session_payload(action={"actionType": "CHARGE", "currency": "EUR"}))

    assert response["result"] == result
    assert response["pspReference"] == "pi_1"
    assert "not allowed" in response["message"]
