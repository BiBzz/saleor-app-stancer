from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from saleor_app_stancer import storage
from saleor_app_stancer.app import app
from tests.conftest import Keypair, publish_jwks, sign_detached


def test_manifest_is_served() -> None:
    with TestClient(app) as client:
        response = client.get("/api/manifest")

    assert response.status_code == 200
    assert response.json()["permissions"] == ["HANDLE_PAYMENTS"]


def test_install_handshake_stores_the_token() -> None:
    with TestClient(app) as client:
        response = client.post("/api/register", json={"auth_token": "saleor-token"})

    assert response.status_code == 200
    assert storage.read_auth_token() == "saleor-token"


def test_install_handshake_rejects_a_body_without_a_token() -> None:
    with TestClient(app) as client:
        response = client.post("/api/register", json={})

    assert response.status_code == 400


def test_an_unsigned_webhook_is_refused() -> None:
    with TestClient(app) as client:
        response = client.post(
            "/api/webhooks",
            content=b"{}",
            headers={"Saleor-Event": "transaction_charge_requested"},
        )

    assert response.status_code == 401


def test_an_unknown_event_is_acknowledged_without_action(
    keypair: Keypair, monkeypatch: pytest.MonkeyPatch
) -> None:
    private_key, public_key = keypair
    publish_jwks(monkeypatch, public_key)
    body = json.dumps({"order": {"id": "T3JkZXI6MQ=="}}).encode()

    with TestClient(app) as client:
        response = client.post(
            "/api/webhooks",
            content=body,
            headers={
                "Saleor-Event": "order_confirmed",
                "Saleor-Signature": sign_detached(body, private_key),
            },
        )

    assert response.status_code == 200
    assert response.json() == {}
