"""What the app sends to Stancer, checked on the wire."""

from __future__ import annotations

import asyncio
from base64 import b64encode

import pytest
from fastapi import status
from httpx2 import Response

from saleor_app_stancer import handlers, stancer
from saleor_app_stancer.config import settings
from tests.conftest import FakeStancer
from tests.test_handlers import session_payload


def test_amounts_are_sent_in_minor_units() -> None:
    assert stancer.to_minor_units(42.5) == 4250
    assert stancer.to_minor_units(0.01) == 1
    assert stancer.to_minor_units(19.99) == 1999


async def test_the_client_takes_its_connection_from_the_app_settings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "stancer_secret_key", "stest_from_app")
    monkeypatch.setattr(settings, "stancer_api_url", "https://api.stancer.test")
    monkeypatch.setattr(settings, "stancer_timeout_seconds", 7.0)

    async with stancer.connect() as client:
        assert client.settings.secret_key is not None
        assert client.settings.secret_key.get_secret_value() == "stest_from_app"
        assert client.settings.api_url == "https://api.stancer.test"
        assert client.settings.timeout == 7.0


async def test_the_whole_exchange_ends_within_the_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "stancer_timeout_seconds", 0.01)

    with pytest.raises(TimeoutError):
        async with stancer.connect():
            await asyncio.sleep(1)


async def test_initialize_posts_the_expected_body(
    stancer_api: FakeStancer, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "return_urls", {"shop": "https://shop.example.com/back"})
    await handlers.handle_transaction_initialize_session(
        session_payload(data={"returnUrl": "https://shop.example.com/return"})
    )

    request = stancer_api.requests[-1]
    assert request.headers["authorization"] == f"Basic {b64encode(b'stest_fake:').decode()}"
    assert stancer_api.last_body == {
        "amount": 4250,
        "currency": "eur",
        "capture": True,
        "threeds": "required",
        "methods_allowed": ["card"],
        "return_url": "https://shop.example.com/return",
    }


async def test_initialize_sends_no_return_url_when_none_is_known(stancer_api: FakeStancer) -> None:
    await handlers.handle_transaction_initialize_session(session_payload())

    assert "return_url" not in stancer_api.last_body


async def test_a_partial_refund_sends_the_amount(stancer_api: FakeStancer) -> None:
    await handlers.handle_transaction_refund_requested(
        session_payload(action={"actionType": "REFUND", "amount": 10.0, "currency": "EUR"})
    )

    assert stancer_api.last_body == {"amount": 1000}


async def test_a_refund_without_an_amount_sends_none(stancer_api: FakeStancer) -> None:
    await handlers.handle_transaction_refund_requested(
        session_payload(action={"actionType": "REFUND", "currency": "EUR"})
    )

    assert stancer_api.last_body == {}


async def test_an_http_error_becomes_a_failure_result(stancer_api: FakeStancer) -> None:
    stancer_api.errors[("GET", "/v2/payment_intents/pi_1")] = Response(
        status.HTTP_402_PAYMENT_REQUIRED, json={"error": {"message": "card declined"}}
    )

    response = await handlers.handle_transaction_charge_requested(session_payload())

    assert response["result"] == "CHARGE_FAILURE"
    assert response["pspReference"] == "pi_1"
    assert "402" in response["message"]
    assert "card declined" in response["message"]
