"""Handlers for Saleor's synchronous transaction webhooks."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

from whenever import Instant

from saleor_app_stancer import stancer, storage
from saleor_app_stancer.config import settings

Response = dict[str, Any]

CONFLICT_MESSAGE = "A delivery for this idempotency key is still in flight"


def _now_iso() -> str:
    return Instant.now().format_iso()


def _action_amount(payload: dict[str, Any]) -> float | None:
    amount = (payload.get("action") or {}).get("amount")
    return float(amount) if amount is not None else None


def _response(result: str, *, psp_reference: str | None, amount: float | None, **extra: Any) -> Response:
    response: Response = {"result": result, "time": _now_iso()}
    if psp_reference:
        response["pspReference"] = psp_reference
    # Optional since Saleor 3.21: when omitted, Saleor uses the requested amount.
    if amount is not None:
        response["amount"] = amount
    response.update(extra)
    return response


async def _run_once(
    idempotency_key: str | None,
    action: Callable[[], Awaitable[Response]],
    *,
    conflict_result: str,
    amount: float | None,
) -> Response:
    """Run `action` once per Saleor idempotency key, replaying its response after that."""
    if not idempotency_key:
        return await action()

    replayed = await storage.replay_action(idempotency_key)
    if replayed is not None:
        return replayed

    if not await storage.claim_action(idempotency_key):
        replayed = await storage.replay_action(idempotency_key)
        if replayed is not None:
            return replayed
        return _response(conflict_result, psp_reference=None, amount=amount, message=CONFLICT_MESSAGE)

    try:
        response = await action()
    except Exception:
        await storage.release_action(idempotency_key)
        raise
    await storage.record_action_response(idempotency_key, response)
    return response


def _intent_result(status: str) -> str:
    if status in stancer.SUCCESSFUL_INTENT_STATUSES:
        return "CHARGE_SUCCESS"
    if status in stancer.PENDING_INTENT_STATUSES:
        return "CHARGE_ACTION_REQUIRED"
    return "CHARGE_FAILURE"


def _refund_result(status: str) -> str:
    return "REFUND_FAILURE" if status in stancer.FAILED_REFUND_STATUSES else "REFUND_SUCCESS"


async def handle_payment_gateway_initialize_session(_payload: dict[str, Any]) -> Response:
    return {"data": {}}


async def handle_transaction_initialize_session(payload: dict[str, Any]) -> Response:
    amount = _action_amount(payload)
    currency = (payload.get("action") or {}).get("currency") or ""
    data = payload.get("data") or {}
    channel_slug = ((payload.get("sourceObject") or {}).get("channel") or {}).get("slug")
    return_url = data.get("returnUrl") or settings.return_url_for(channel_slug)

    async def action() -> Response:
        try:
            intent = await stancer.create_payment_intent(
                amount=amount or 0, currency=currency, return_url=return_url
            )
        except stancer.StancerError as exc:
            return _response("CHARGE_FAILURE", psp_reference=None, amount=amount, message=str(exc))
        return _response(
            "CHARGE_ACTION_REQUIRED",
            psp_reference=intent["id"],
            amount=amount,
            data={"redirectUrl": intent["url"]},
        )

    return await _run_once(
        payload.get("idempotencyKey"), action, conflict_result="CHARGE_FAILURE", amount=amount
    )


async def handle_transaction_process_session(payload: dict[str, Any]) -> Response:
    """Poll the intent: Stancer v2 has no webhook to push the final status to us."""
    payment_intent_id = (payload.get("transaction") or {}).get("pspReference") or ""
    amount = _action_amount(payload)

    try:
        intent = await stancer.get_payment_intent(payment_intent_id)
    except stancer.StancerError as exc:
        return _response("CHARGE_FAILURE", psp_reference=payment_intent_id, amount=amount, message=str(exc))

    result = _intent_result(intent["status"])
    if result == "CHARGE_SUCCESS":
        return _response(result, psp_reference=payment_intent_id, amount=amount)
    return _response(
        result,
        psp_reference=payment_intent_id,
        amount=amount,
        message=f"Stancer payment intent status: {intent['status']}",
    )


async def handle_transaction_charge_requested(payload: dict[str, Any]) -> Response:
    payment_intent_id = (payload.get("transaction") or {}).get("pspReference") or ""
    amount = _action_amount(payload)

    async def action() -> Response:
        try:
            intent = await stancer.get_payment_intent(payment_intent_id)
            if intent["status"] == "authorized":
                intent = await stancer.capture_payment_intent(payment_intent_id)
        except stancer.StancerError as exc:
            return _response(
                "CHARGE_FAILURE", psp_reference=payment_intent_id, amount=amount, message=str(exc)
            )
        if intent["status"] == "captured":
            return _response("CHARGE_SUCCESS", psp_reference=payment_intent_id, amount=amount)
        return _response(
            "CHARGE_FAILURE",
            psp_reference=payment_intent_id,
            amount=amount,
            message=f"Stancer payment intent status: {intent['status']}",
        )

    return await _run_once(
        payload.get("idempotencyKey"), action, conflict_result="CHARGE_FAILURE", amount=amount
    )


async def handle_transaction_refund_requested(payload: dict[str, Any]) -> Response:
    payment_intent_id = (payload.get("transaction") or {}).get("pspReference") or ""
    amount = _action_amount(payload)

    async def action() -> Response:
        try:
            refund = await stancer.refund_payment_intent(payment_intent_id, amount)
        except stancer.StancerError as exc:
            return _response(
                "REFUND_FAILURE", psp_reference=payment_intent_id, amount=amount, message=str(exc)
            )
        return _response(_refund_result(refund["status"]), psp_reference=payment_intent_id, amount=amount)

    return await _run_once(
        payload.get("idempotencyKey"), action, conflict_result="REFUND_FAILURE", amount=amount
    )


async def handle_transaction_cancelation_requested(payload: dict[str, Any]) -> Response:
    payment_intent_id = (payload.get("transaction") or {}).get("pspReference") or ""
    amount = _action_amount(payload)

    async def action() -> Response:
        try:
            await stancer.cancel_payment_intent(payment_intent_id)
        except stancer.StancerError as exc:
            return _response(
                "CANCEL_FAILURE", psp_reference=payment_intent_id, amount=amount, message=str(exc)
            )
        return _response("CANCEL_SUCCESS", psp_reference=payment_intent_id, amount=amount)

    return await _run_once(
        payload.get("idempotencyKey"), action, conflict_result="CANCEL_FAILURE", amount=amount
    )


SYNC_HANDLERS: dict[str, Callable[[dict[str, Any]], Awaitable[Response]]] = {
    "payment_gateway_initialize_session": handle_payment_gateway_initialize_session,
    "transaction_initialize_session": handle_transaction_initialize_session,
    "transaction_process_session": handle_transaction_process_session,
    "transaction_charge_requested": handle_transaction_charge_requested,
    "transaction_refund_requested": handle_transaction_refund_requested,
    "transaction_cancelation_requested": handle_transaction_cancelation_requested,
}
