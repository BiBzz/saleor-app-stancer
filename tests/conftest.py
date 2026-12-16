from __future__ import annotations

import json
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from typing import Any

import pytest
import stamina
from aiostancer import Stancer
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import status
from httpx2 import ASGITransport, AsyncClient, MockTransport, Request, Response
from jwt import PyJWKClient
from jwt.algorithms import RSAAlgorithm
from jwt.api_jws import PyJWS

from saleor_app_stancer import signature, stancer, storage
from saleor_app_stancer.app import app
from saleor_app_stancer.config import settings

KID = "test-key-1"
STANCER_API = "https://api.stancer.test"
CREATED = 1797328800

Keypair = tuple[rsa.RSAPrivateKey, rsa.RSAPublicKey]


@pytest.fixture(autouse=True)
async def database(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[None]:
    monkeypatch.setattr(settings, "database_url", f"sqlite+aiosqlite:///{tmp_path / 'test.db'}")
    await storage.reset_engine()
    await storage.init_db()
    yield
    await storage.reset_engine()


@pytest.fixture(autouse=True)
def no_retry_backoff() -> Iterator[None]:
    with stamina.set_testing(True, attempts=1):
        yield


@pytest.fixture
async def client() -> AsyncIterator[AsyncClient]:
    """The app itself, called in process. The database fixture stands in for its lifespan."""
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://app.test") as http_client:
        yield http_client


@pytest.fixture(autouse=True)
def reset_jwks_cache() -> Iterator[None]:
    signature.jwks_client.cache_clear()
    yield
    signature.jwks_client.cache_clear()


@pytest.fixture
def keypair() -> Keypair:
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return private_key, private_key.public_key()


def sign_detached(payload_bytes: bytes, private_key: rsa.RSAPrivateKey, kid: str = KID) -> str:
    return PyJWS().encode(
        payload_bytes,
        private_key,
        algorithm="RS256",
        headers={"kid": kid, "b64": False, "crit": ["b64"]},
        is_payload_detached=True,
    )


def publish_jwks(monkeypatch: pytest.MonkeyPatch, public_key: rsa.RSAPublicKey) -> None:
    jwk = json.loads(RSAAlgorithm.to_jwk(public_key))
    jwk["kid"] = KID
    jwk["use"] = "sig"
    monkeypatch.setattr(PyJWKClient, "fetch_data", lambda self: {"keys": [jwk]})


def payment_intent(status: str, **fields: Any) -> dict[str, Any]:
    """A payment intent as the live API sends it: Unix seconds, `origin` as text."""
    return {
        "id": "pi_1",
        "amount": 4250,
        "currency": "eur",
        "status": status,
        "methods_allowed": ["card"],
        "url": "https://payment.stancer.com/pi_1",
        "threeds": "required",
        "return_url": "https://shop.example.com/return",
        "created_at": CREATED,
        "origin": "api",
        **fields,
    }


def refund(status: str) -> dict[str, Any]:
    return {
        "id": "refd_1",
        "amount": 4250,
        "currency": "eur",
        "payment": "paym_1",
        "payment_intent": "pi_1",
        "created": CREATED,
        "date_refund": CREATED,
        "status": status,
    }


class FakeStancer:
    """The Stancer API behind httpx2's MockTransport, answering for intent `pi_1`."""

    def __init__(self) -> None:
        self.intent_status = "captured"
        self.auto_capture = True
        self.refund_status = "refunded"
        self.capture_status = "captured"
        self.errors: dict[tuple[str, str], Response | Exception] = {}
        self.requests: list[Request] = []

    def _handle(self, request: Request) -> Response:
        self.requests.append(request)
        route = (request.method, request.url.path)
        error = self.errors.pop(route, None)
        if isinstance(error, Exception):
            raise error
        if error is not None:
            return error
        if route == ("POST", "/v2/payment_intents/"):
            body = json.loads(request.content)
            return Response(status.HTTP_200_OK, json=payment_intent("require_payment_method", **body))
        if route == ("GET", "/v2/payment_intents/pi_1"):
            return Response(
                status.HTTP_200_OK, json=payment_intent(self.intent_status, capture=self.auto_capture)
            )
        if route == ("POST", "/v2/payment_intents/pi_1/capture"):
            return Response(status.HTTP_200_OK, json=payment_intent(self.capture_status))
        if route == ("POST", "/v2/payment_intents/pi_1/refund"):
            return Response(status.HTTP_200_OK, json=refund(self.refund_status))
        if route == ("DELETE", "/v2/payment_intents/pi_1"):
            return Response(status.HTTP_200_OK, json=payment_intent("canceled"))
        raise AssertionError(f"Unexpected call: {request.method} {request.url}")

    def connect(self) -> Stancer:
        transport = MockTransport(self._handle)
        return Stancer(
            secret_key="stest_fake",
            http_client=AsyncClient(base_url=STANCER_API, transport=transport),
        )

    @property
    def calls(self) -> list[tuple[str, str]]:
        return [(request.method, request.url.path) for request in self.requests]

    @property
    def last_body(self) -> Any:
        return json.loads(self.requests[-1].content)


@pytest.fixture
def stancer_api(monkeypatch: pytest.MonkeyPatch) -> FakeStancer:
    fake = FakeStancer()
    monkeypatch.setattr(stancer, "connect", fake.connect)
    return fake
