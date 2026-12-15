from __future__ import annotations

import json
from typing import Any

import pytest
from fastapi import status
from httpx2 import AsyncClient, ConnectError, MockTransport, Request, Response
from pydantic import ValidationError

from saleor_app_stancer import storage
from saleor_app_stancer.config import Settings, settings
from tests.conftest import Keypair, publish_jwks, sign_detached


async def test_manifest_is_served(client: AsyncClient) -> None:
    response = await client.get("/api/manifest")

    assert response.status_code == status.HTTP_200_OK
    assert response.json()["permissions"] == ["HANDLE_PAYMENTS"]


def from_saleor(api_url: str | None = None) -> dict[str, str]:
    return {"Saleor-Api-Url": api_url or settings.saleor_api_url}


def fake_saleor(monkeypatch: pytest.MonkeyPatch, answer: Response | Exception) -> list[Request]:
    """Stand in for the configured Saleor's GraphQL endpoint, recording what it is sent."""
    seen: list[Request] = []

    def respond(request: Request) -> Response:
        seen.append(request)
        if isinstance(answer, Exception):
            raise answer
        return answer

    def client_factory(**kwargs: Any) -> AsyncClient:
        return AsyncClient(transport=MockTransport(respond), **kwargs)

    monkeypatch.setattr("saleor_app_stancer.app.AsyncClient", client_factory)
    return seen


def saleor_knows_the_app() -> Response:
    return Response(status.HTTP_200_OK, json={"data": {"app": {"id": "QXBwOjE="}}})


async def test_install_handshake_stores_the_token(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen = fake_saleor(monkeypatch, saleor_knows_the_app())

    response = await client.post("/api/register", json={"auth_token": "saleor-token"}, headers=from_saleor())

    assert response.status_code == status.HTTP_200_OK
    assert await storage.read_auth_token() == "saleor-token"
    [proof] = seen
    assert str(proof.url) == settings.saleor_api_url
    assert proof.headers["Authorization"] == "Bearer saleor-token"


@pytest.mark.parametrize(
    "answer",
    [
        Response(status.HTTP_200_OK, json={"data": {"app": None}}),
        Response(status.HTTP_200_OK, json={"data": None, "errors": [{"message": "Invalid token"}]}),
        Response(status.HTTP_401_UNAUTHORIZED, json={"errors": [{"message": "Unauthorized"}]}),
        Response(status.HTTP_502_BAD_GATEWAY, text="<html>Bad gateway</html>"),
        ConnectError("Saleor is down"),
    ],
)
async def test_a_forged_handshake_leaves_the_stored_token_alone(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch, answer: Response | Exception
) -> None:
    await storage.store_auth_token("genuine-token")
    fake_saleor(monkeypatch, answer)

    response = await client.post("/api/register", json={"auth_token": "forged-token"}, headers=from_saleor())

    assert response.status_code == status.HTTP_403_FORBIDDEN
    assert await storage.read_auth_token() == "genuine-token"


@pytest.mark.parametrize("saleor_api_url", ["", "/", "graphql"])
def test_the_settings_refuse_a_saleor_api_url_that_is_not_a_url(saleor_api_url: str) -> None:
    with pytest.raises(ValidationError):
        Settings(saleor_api_url=saleor_api_url)


async def test_install_handshake_refuses_another_saleor(client: AsyncClient) -> None:
    response = await client.post(
        "/api/register",
        json={"auth_token": "intruder-token"},
        headers=from_saleor("https://elsewhere.example.test/graphql/"),
    )

    assert response.status_code == status.HTTP_403_FORBIDDEN
    assert await storage.read_auth_token() is None


async def test_install_handshake_refuses_a_request_without_a_saleor_origin(client: AsyncClient) -> None:
    response = await client.post("/api/register", json={"auth_token": "intruder-token"})

    assert response.status_code == status.HTTP_403_FORBIDDEN
    assert await storage.read_auth_token() is None


async def test_install_handshake_rejects_a_body_without_a_token(client: AsyncClient) -> None:
    response = await client.post("/api/register", json={}, headers=from_saleor())

    assert response.status_code == status.HTTP_400_BAD_REQUEST


async def test_an_unsigned_webhook_is_refused(client: AsyncClient) -> None:
    response = await client.post(
        "/api/webhooks",
        content=b"{}",
        headers={"Saleor-Event": "transaction_charge_requested"},
    )

    assert response.status_code == status.HTTP_401_UNAUTHORIZED


async def test_an_unknown_event_is_acknowledged_without_action(
    client: AsyncClient, keypair: Keypair, monkeypatch: pytest.MonkeyPatch
) -> None:
    private_key, public_key = keypair
    publish_jwks(monkeypatch, public_key)
    body = json.dumps({"order": {"id": "T3JkZXI6MQ=="}}).encode()

    response = await client.post(
        "/api/webhooks",
        content=body,
        headers={
            "Saleor-Event": "order_confirmed",
            "Saleor-Signature": sign_detached(body, private_key),
        },
    )

    assert response.status_code == status.HTTP_200_OK
    assert response.json() == {}
