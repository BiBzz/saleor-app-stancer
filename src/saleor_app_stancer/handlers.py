"""Handlers for Saleor's synchronous transaction webhooks."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import Any

from aiostancer import StancerAPIError, StancerConfigurationError, StancerError, StancerTransportError
from aiostancer.types import Currency, PaymentIntentStatus, RefundStatus
from fastapi import status
from httpx2 import ConnectError, ConnectTimeout
from whenever import Instant

from saleor_app_stancer import stancer, storage
from saleor_app_stancer.config import settings

logger = logging.getLogger("saleor_app_stancer")

Response = dict[str, Any]

CONFLICT_MESSAGE = "A delivery for this idempotency key is still in flight"
NO_INTENT_MESSAGE = "The transaction has no Stancer payment intent"
PARTIAL_CAPTURE_MESSAGE = "Stancer captures a payment intent in full, not partially"
UNKNOWN_REFUND_MESSAGE = "Stancer may have processed this refund, check its refunds before refunding again"
NEVER_PROCESSED_STATUSES = frozenset({status.HTTP_429_TOO_MANY_REQUESTS, status.HTTP_503_SERVICE_UNAVAILABLE})


def _now_iso() -> str:
    return Instant.now().format_iso()


def _action_amount(payload: dict[str, Any]) -> float | None:
    amount = (payload.get("action") or {}).get("amount")
    return float(amount) if amount is not None else None


def _response(
    result: str | None, *, psp_reference: str | None, amount: float | None, **extra: Any
) -> Response:
    response: Response = {"time": _now_iso()}
    if result:
        response["result"] = result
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


def _not_processed(exc: Exception) -> bool:
    """Whether Stancer cannot have acted on the request that raised `exc`."""
    if isinstance(exc, StancerConfigurationError):
        return True
    if isinstance(exc, StancerAPIError):
        return exc.status_code < status.HTTP_500_INTERNAL_SERVER_ERROR or (
            exc.status_code in NEVER_PROCESSED_STATUSES
        )
    return isinstance(exc, StancerTransportError) and isinstance(exc.__cause__, ConnectError | ConnectTimeout)


def _auto_capture(payload: dict[str, Any]) -> bool:
    return settings.stancer_capture and (payload.get("action") or {}).get("actionType") != "AUTHORIZATION"


async def _track(
    payment_intent_id: str, payload: dict[str, Any], amount: float | None, *, auto_capture: bool
) -> None:
    """Hand the intent to the reconciliation, which needs a transaction and an amount to report it."""
    transaction_id = (payload.get("transaction") or {}).get("id")
    if not transaction_id or not amount:
        logger.warning(
            "Not tracking Stancer payment intent %s: transaction %r, amount %r",
            payment_intent_id,
            transaction_id,
            amount,
        )
        return
    await storage.track_payment(
        storage.PendingPayment(
            payment_intent_id=payment_intent_id,
            transaction_id=transaction_id,
            amount=amount,
            auto_capture=auto_capture,
        )
    )


def _refund_result(status: RefundStatus) -> str:
    return "REFUND_FAILURE" if status in stancer.FAILED_REFUND_STATUSES else "REFUND_SUCCESS"


async def handle_payment_gateway_initialize_session(_payload: dict[str, Any]) -> Response:
    return {"data": {}}


async def handle_transaction_initialize_session(payload: dict[str, Any]) -> Response:
    amount = _action_amount(payload)
    currency = (payload.get("action") or {}).get("currency") or ""
    data = payload.get("data") or {}
    channel_slug = ((payload.get("sourceObject") or {}).get("channel") or {}).get("slug")
    requested = data.get("returnUrl") or ""
    if requested and not settings.accepts_return_url(requested):
        logger.warning("Return URL %r is not on a configured site, using the channel's", requested)
        requested = ""
    return_url = requested or settings.return_url_for(channel_slug)
    auto_capture = _auto_capture(payload)

    async def action() -> Response:
        try:
            async with stancer.connect() as api:
                intent = await api.payment_intents.create(
                    amount=stancer.to_minor_units(amount or 0),
                    currency=Currency(currency.lower()),
                    auto_capture=auto_capture,
                    threeds=settings.stancer_threeds,
                    methods_allowed=settings.stancer_payment_methods,
                    return_url=return_url or None,
                )
        except StancerAPIError as exc:
            return _response("CHARGE_FAILURE", psp_reference=None, amount=amount, message=str(exc))
        await _track(intent.id, payload, amount, auto_capture=auto_capture)
        return _response(
            "CHARGE_ACTION_REQUIRED" if auto_capture else "AUTHORIZATION_ACTION_REQUIRED",
            psp_reference=intent.id,
            amount=amount,
            data={"redirectUrl": intent.url},
        )

    return await _run_once(
        payload.get("idempotencyKey"), action, conflict_result="CHARGE_FAILURE", amount=amount
    )


async def handle_transaction_process_session(payload: dict[str, Any]) -> Response:
    """Poll the intent: Stancer v2 has no webhook to push the final status to us."""
    payment_intent_id = (payload.get("transaction") or {}).get("pspReference") or ""
    amount = _action_amount(payload)
    if not payment_intent_id:
        return _response("CHARGE_FAILURE", psp_reference=None, amount=amount, message=NO_INTENT_MESSAGE)

    try:
        async with stancer.connect() as api:
            intent = await api.payment_intents(payment_intent_id)
    except (StancerError, TimeoutError) as exc:
        # Not a final result: the customer may have paid, and the reconciliation reads the intent again.
        flow = "CHARGE" if _auto_capture(payload) else "AUTHORIZATION"
        return _response(
            f"{flow}_ACTION_REQUIRED", psp_reference=payment_intent_id, amount=amount, message=repr(exc)
        )

    # The row stays: the reconciliation reports the final result again, in case this answer is lost.
    auto_capture = _auto_capture(payload) if intent.auto_capture is None else intent.auto_capture
    result = stancer.intent_result(intent.status, auto_capture=auto_capture)
    if result.endswith("_SUCCESS"):
        return _response(result, psp_reference=payment_intent_id, amount=amount)
    return _response(
        result,
        psp_reference=payment_intent_id,
        amount=amount,
        message=f"Stancer payment intent status: {intent.status}",
    )


async def handle_transaction_charge_requested(payload: dict[str, Any]) -> Response:
    payment_intent_id = (payload.get("transaction") or {}).get("pspReference") or ""
    amount = _action_amount(payload)
    if not payment_intent_id:
        return _response("CHARGE_FAILURE", psp_reference=None, amount=amount, message=NO_INTENT_MESSAGE)

    async def action() -> Response:
        try:
            async with stancer.connect() as api:
                intent = await api.payment_intents(payment_intent_id)
                if intent.status == PaymentIntentStatus.AUTHORIZED:
                    if amount is not None and stancer.to_minor_units(amount) != intent.amount:
                        return _response(
                            "CHARGE_FAILURE",
                            psp_reference=payment_intent_id,
                            amount=amount,
                            message=PARTIAL_CAPTURE_MESSAGE,
                        )
                    intent = await intent.capture()
        except StancerAPIError as exc:
            return _response(
                "CHARGE_FAILURE", psp_reference=payment_intent_id, amount=amount, message=str(exc)
            )
        if intent.status == PaymentIntentStatus.CAPTURED:
            return _response("CHARGE_SUCCESS", psp_reference=payment_intent_id, amount=intent.amount / 100)
        if intent.status == PaymentIntentStatus.PROCESSING:
            # No result: Saleor keeps the charge pending until the reconciliation reports the capture.
            await _track(payment_intent_id, payload, intent.amount / 100, auto_capture=True)
            return _response(
                None,
                psp_reference=payment_intent_id,
                amount=None,
                message=f"Stancer payment intent status: {intent.status}",
            )
        return _response(
            "CHARGE_FAILURE",
            psp_reference=payment_intent_id,
            amount=amount,
            message=f"Stancer payment intent status: {intent.status}",
        )

    return await _run_once(
        payload.get("idempotencyKey"), action, conflict_result="CHARGE_FAILURE", amount=amount
    )


async def handle_transaction_refund_requested(payload: dict[str, Any]) -> Response:
    payment_intent_id = (payload.get("transaction") or {}).get("pspReference") or ""
    amount = _action_amount(payload)
    if not payment_intent_id:
        return _response("REFUND_FAILURE", psp_reference=None, amount=amount, message=NO_INTENT_MESSAGE)

    async def action() -> Response:
        try:
            async with stancer.connect() as api:
                refund = await api.payment_intents(payment_intent_id).refund(
                    amount=None if amount is None else stancer.to_minor_units(amount)
                )
        except Exception as exc:
            if not _not_processed(exc):
                # No result: Saleor keeps the refund pending rather than failed.
                return _response(
                    None,
                    psp_reference=payment_intent_id,
                    amount=None,
                    message=f"{UNKNOWN_REFUND_MESSAGE}: {exc!r}",
                )
            if not isinstance(exc, StancerAPIError):
                raise
            return _response(
                "REFUND_FAILURE", psp_reference=payment_intent_id, amount=amount, message=str(exc)
            )
        return _response(_refund_result(refund.status), psp_reference=payment_intent_id, amount=amount)

    return await _run_once(
        payload.get("idempotencyKey"), action, conflict_result="REFUND_FAILURE", amount=amount
    )


async def handle_transaction_cancelation_requested(payload: dict[str, Any]) -> Response:
    payment_intent_id = (payload.get("transaction") or {}).get("pspReference") or ""
    amount = _action_amount(payload)
    if not payment_intent_id:
        return _response("CANCEL_FAILURE", psp_reference=None, amount=amount, message=NO_INTENT_MESSAGE)

    async def action() -> Response:
        try:
            async with stancer.connect() as api:
                await api.payment_intents(payment_intent_id).delete()
        except StancerAPIError as exc:
            return _response(
                "CANCEL_FAILURE", psp_reference=payment_intent_id, amount=amount, message=str(exc)
            )
        await storage.forget_payment(payment_intent_id)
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
