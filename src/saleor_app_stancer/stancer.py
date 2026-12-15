"""Client for the Stancer v2 payment API."""

from __future__ import annotations

from http import HTTPStatus
from typing import Any

from httpx2 import AsyncClient

from saleor_app_stancer.config import settings

# PaymentIntentStatus, from the Stancer v2 OpenAPI spec.
PENDING_INTENT_STATUSES = frozenset(
    {"require_payment_method", "require_authentication", "require_authorization"}
)
SUCCESSFUL_INTENT_STATUSES = frozenset({"authorized", "processing", "captured"})
FAILED_INTENT_STATUSES = frozenset({"canceled", "unpaid"})

# RefundStatus, from the same spec.
FAILED_REFUND_STATUSES = frozenset({"not_honored", "payment_canceled", "failed"})


class StancerError(RuntimeError):
    pass


def to_minor_units(amount: float) -> int:
    return round(float(amount) * 100)


def _auth() -> tuple[str, str]:
    return settings.stancer_secret_key, ""


def _base_url() -> str:
    return settings.stancer_api_url.rstrip("/")


def _client() -> AsyncClient:
    return AsyncClient(timeout=settings.stancer_timeout_seconds)


async def _request(method: str, path: str, *, json_body: dict[str, Any] | None = None) -> dict[str, Any]:
    async with _client() as client:
        response = await client.request(
            method,
            f"{_base_url()}{path}",
            json=json_body,
            auth=_auth(),
        )
    if response.status_code >= HTTPStatus.BAD_REQUEST:
        raise StancerError(f"Stancer {method} {path} failed with {response.status_code}: {response.text}")
    payload: dict[str, Any] = response.json()
    return payload


async def create_payment_intent(*, amount: float, currency: str, return_url: str) -> dict[str, Any]:
    body: dict[str, Any] = {
        "amount": to_minor_units(amount),
        "currency": currency.lower(),
        "capture": settings.stancer_capture,
        "threeds": settings.stancer_threeds,
        "methods_allowed": list(settings.stancer_payment_methods),
    }
    if return_url:
        body["return_url"] = return_url
    return await _request("POST", "/payment_intents/", json_body=body)


async def get_payment_intent(payment_intent_id: str) -> dict[str, Any]:
    return await _request("GET", f"/payment_intents/{payment_intent_id}")


async def capture_payment_intent(payment_intent_id: str) -> dict[str, Any]:
    return await _request("POST", f"/payment_intents/{payment_intent_id}/capture")


async def refund_payment_intent(payment_intent_id: str, amount: float | None = None) -> dict[str, Any]:
    body = {"amount": to_minor_units(amount)} if amount is not None else {}
    return await _request("POST", f"/payment_intents/{payment_intent_id}/refund", json_body=body)


async def cancel_payment_intent(payment_intent_id: str) -> dict[str, Any]:
    return await _request("DELETE", f"/payment_intents/{payment_intent_id}")
