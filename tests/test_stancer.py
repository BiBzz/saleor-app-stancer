from __future__ import annotations

import json

import httpx
import pytest
import respx

from saleor_app_stancer import stancer
from saleor_app_stancer.config import settings

API = "https://api.stancer.test/v2"


@pytest.fixture(autouse=True)
def stancer_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "stancer_api_url", API)
    monkeypatch.setattr(settings, "stancer_secret_key", "stest_key")


def test_amounts_are_sent_in_minor_units() -> None:
    assert stancer.to_minor_units(42.5) == 4250
    assert stancer.to_minor_units(0.01) == 1
    assert stancer.to_minor_units(19.99) == 1999


@respx.mock
async def test_create_payment_intent_posts_the_expected_body() -> None:
    route = respx.post(f"{API}/payment_intents/").mock(
        return_value=httpx.Response(200, json={"id": "paym_1", "url": "https://pay.stancer.test/1"})
    )

    intent = await stancer.create_payment_intent(
        amount=42.5, currency="EUR", return_url="https://shop.example.com/return"
    )

    assert intent["id"] == "paym_1"
    request = route.calls.last.request
    assert request.headers["authorization"].startswith("Basic ")
    body = json.loads(request.content)
    assert body == {
        "amount": 4250,
        "currency": "eur",
        "capture": True,
        "threeds": "required",
        "methods_allowed": ["card"],
        "return_url": "https://shop.example.com/return",
    }


@respx.mock
async def test_an_http_error_becomes_a_stancer_error() -> None:
    respx.get(f"{API}/payment_intents/paym_1").mock(
        return_value=httpx.Response(402, json={"error": {"message": "card declined"}})
    )

    with pytest.raises(stancer.StancerError, match="402"):
        await stancer.get_payment_intent("paym_1")


@respx.mock
async def test_a_partial_refund_sends_the_amount() -> None:
    route = respx.post(f"{API}/payment_intents/paym_1/refund").mock(
        return_value=httpx.Response(200, json={"id": "refd_1", "status": "refunded"})
    )

    await stancer.refund_payment_intent("paym_1", 10.0)

    assert json.loads(route.calls.last.request.content) == {"amount": 1000}


@respx.mock
async def test_a_full_refund_sends_no_amount() -> None:
    route = respx.post(f"{API}/payment_intents/paym_1/refund").mock(
        return_value=httpx.Response(200, json={"id": "refd_1", "status": "refunded"})
    )

    await stancer.refund_payment_intent("paym_1")

    assert json.loads(route.calls.last.request.content) == {}
