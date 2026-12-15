from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt import PyJWKClient
from jwt.algorithms import RSAAlgorithm
from jwt.api_jws import PyJWS

from saleor_app_stancer import signature, storage
from saleor_app_stancer.config import settings

KID = "test-key-1"

Keypair = tuple[rsa.RSAPrivateKey, rsa.RSAPublicKey]


@pytest.fixture(autouse=True)
def database(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setattr(settings, "database_url", f"sqlite:///{tmp_path / 'test.db'}")
    storage.reset_engine()
    storage.init_db()
    yield
    storage.reset_engine()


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
