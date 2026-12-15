from __future__ import annotations

import json

import pytest
from fastapi import status
from httpx2 import AsyncClient

from saleor_app_stancer import storage
from tests.conftest import Keypair, publish_jwks, sign_detached


async def test_manifest_is_served(client: AsyncClient) -> None:
    response = await client.get("/api/manifest")

    assert response.status_code == status.HTTP_200_OK
    assert response.json()["permissions"] == ["HANDLE_PAYMENTS"]


async def test_install_handshake_stores_the_token(client: AsyncClient) -> None:
    response = await client.post("/api/register", json={"auth_token": "saleor-token"})

    assert response.status_code == status.HTTP_200_OK
    assert await storage.read_auth_token() == "saleor-token"


async def test_install_handshake_rejects_a_body_without_a_token(client: AsyncClient) -> None:
    response = await client.post("/api/register", json={})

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
