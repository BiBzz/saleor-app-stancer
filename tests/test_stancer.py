from __future__ import annotations

import json
from http import HTTPStatus

import pytest
from httpx2 import AsyncClient, MockTransport, Request, Response

from saleor_app_stancer import stancer
from saleor_app_stancer.config import settings

API = "https://api.stancer.test/v2"


class FakeStancer:
    """A stand-in for the Stancer API, over httpx's own MockTransport."""

    def __init__(self) -> None:
        self._routes: dict[tuple[str, str], Response] = {}
        self.requests: list[Request] = []

    def on(self, method: str, path: str, response: Response) -> None:
        self._routes[(method, path)] = response

    def _handle(self, request: Request) -> Response:
        self.requests.append(request)
        try:
            return self._routes[(request.method, request.url.path)]
        except KeyError:
            raise AssertionError(f"Unexpected call: {request.method} {request.url}") from None

    def client(self) -> AsyncClient:
        return AsyncClient(transport=MockTransport(self._handle))

    @property
    def last_request(self) -> Request:
        return self.requests[-1]


@pytest.fixture
def stancer_api(monkeypatch: pytest.MonkeyPatch) -> FakeStancer:
    fake = FakeStancer()
    monkeypatch.setattr(stancer, "_client", fake.client)
    return fake


@pytest.fixture(autouse=True)
def stancer_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "stancer_api_url", API)
    monkeypatch.setattr(settings, "stancer_secret_key", "stest_key")


def test_amounts_are_sent_in_minor_units() -> None:
    assert stancer.to_minor_units(42.5) == 4250
    assert stancer.to_minor_units(0.01) == 1
    assert stancer.to_minor_units(19.99) == 1999


async def test_create_payment_intent_posts_the_expected_body(stancer_api: FakeStancer) -> None:
    stancer_api.on(
        "POST",
        "/v2/payment_intents/",
        Response(HTTPStatus.OK, json={"id": "paym_1", "url": "https://pay.stancer.test/1"}),
    )

    intent = await stancer.create_payment_intent(
        amount=42.5, currency="EUR", return_url="https://shop.example.com/return"
    )

    assert intent["id"] == "paym_1"
    request = stancer_api.last_request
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


async def test_an_http_error_becomes_a_stancer_error(stancer_api: FakeStancer) -> None:
    stancer_api.on(
        "GET",
        "/v2/payment_intents/paym_1",
        Response(HTTPStatus.PAYMENT_REQUIRED, json={"error": {"message": "card declined"}}),
    )

    with pytest.raises(stancer.StancerError, match="402"):
        await stancer.get_payment_intent("paym_1")


async def test_a_partial_refund_sends_the_amount(stancer_api: FakeStancer) -> None:
    stancer_api.on(
        "POST",
        "/v2/payment_intents/paym_1/refund",
        Response(HTTPStatus.OK, json={"id": "refd_1", "status": "refunded"}),
    )

    await stancer.refund_payment_intent("paym_1", 10.0)

    assert json.loads(stancer_api.last_request.content) == {"amount": 1000}


async def test_a_full_refund_sends_no_amount(stancer_api: FakeStancer) -> None:
    stancer_api.on(
        "POST",
        "/v2/payment_intents/paym_1/refund",
        Response(HTTPStatus.OK, json={"id": "refd_1", "status": "refunded"}),
    )

    await stancer.refund_payment_intent("paym_1")

    assert json.loads(stancer_api.last_request.content) == {}
