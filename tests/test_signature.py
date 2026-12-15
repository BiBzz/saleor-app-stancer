"""Saleor signs webhooks as a detached-payload JWS (RFC 7797, b64:false)."""

from __future__ import annotations

import json

import jwt as pyjwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.api_jws import PyJWS

from saleor_app_stancer.signature import verify_saleor_signature
from tests.conftest import Keypair, publish_jwks, sign_detached

BODY = json.dumps({"transaction": {"pspReference": "paym_1"}}).encode()


def test_valid_signature_is_accepted(keypair: Keypair, monkeypatch: pytest.MonkeyPatch) -> None:
    private_key, public_key = keypair
    publish_jwks(monkeypatch, public_key)

    assert verify_saleor_signature(BODY, sign_detached(BODY, private_key)) == {
        "transaction": {"pspReference": "paym_1"}
    }


def test_tampered_body_is_rejected(keypair: Keypair, monkeypatch: pytest.MonkeyPatch) -> None:
    private_key, public_key = keypair
    publish_jwks(monkeypatch, public_key)
    signature = sign_detached(BODY, private_key)
    tampered = json.dumps({"transaction": {"pspReference": "paym_999"}}).encode()

    with pytest.raises(pyjwt.InvalidTokenError):
        verify_saleor_signature(tampered, signature)


def test_signature_from_another_key_is_rejected(keypair: Keypair, monkeypatch: pytest.MonkeyPatch) -> None:
    _, public_key = keypair
    publish_jwks(monkeypatch, public_key)
    impostor = rsa.generate_private_key(public_exponent=65537, key_size=2048)

    with pytest.raises(pyjwt.InvalidTokenError):
        verify_saleor_signature(BODY, sign_detached(BODY, impostor))


def test_embedded_payload_signature_is_rejected(keypair: Keypair, monkeypatch: pytest.MonkeyPatch) -> None:
    private_key, public_key = keypair
    publish_jwks(monkeypatch, public_key)
    embedded = PyJWS().encode(BODY, private_key, algorithm="RS256", headers={"kid": "test-key-1"})

    with pytest.raises(pyjwt.InvalidTokenError):
        verify_saleor_signature(BODY, embedded)


def test_header_without_kid_is_rejected(keypair: Keypair, monkeypatch: pytest.MonkeyPatch) -> None:
    private_key, public_key = keypair
    publish_jwks(monkeypatch, public_key)
    without_kid = PyJWS().encode(
        BODY,
        private_key,
        algorithm="RS256",
        headers={"b64": False, "crit": ["b64"]},
        is_payload_detached=True,
    )

    with pytest.raises(TypeError):
        verify_saleor_signature(BODY, without_kid)
