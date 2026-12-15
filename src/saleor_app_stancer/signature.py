"""Verification of the `Saleor-Signature` header (detached-payload JWS, RFC 7797)."""

from __future__ import annotations

import json
from functools import lru_cache
from typing import Any
from urllib.parse import urljoin

from jwt import PyJWKClient, decode, get_unverified_header

from saleor_app_stancer.config import settings

JWKS_PATH = "/.well-known/jwks.json"


@lru_cache(maxsize=1)
def jwks_client() -> PyJWKClient:
    return PyJWKClient(urljoin(settings.saleor_api_url, JWKS_PATH))


def verify_saleor_signature(payload: bytes, signature: str) -> dict[str, Any]:
    """Check the signature against Saleor's JWKS and return the decoded body.

    Raises `InvalidTokenError` (or a subclass) when the signature does not
    match the body, and `TypeError` when the header carries no usable key id.
    """
    # Not get_signing_key_from_jwt(): it decodes the whole token to read `kid`,
    # which fails on a detached payload before we can pass the body in.
    kid = get_unverified_header(signature).get("kid")
    if not isinstance(kid, str):
        raise TypeError("Saleor signature header carries no usable `kid`")
    signing_key = jwks_client().get_signing_key(kid)
    decode(
        signature,
        signing_key.key,
        algorithms=["RS256"],
        options={"verify_aud": False},
        detached_payload=payload,
    )
    parsed: dict[str, Any] = json.loads(payload)
    return parsed
