"""Settle the payments whose customer never came back from Stancer's hosted page."""

from __future__ import annotations

import asyncio
import logging

from aiostancer import NotFoundError
from httpx2 import AsyncClient
from whenever import Instant, TimeDelta

from saleor_app_stancer import stancer, storage
from saleor_app_stancer.config import settings

logger = logging.getLogger("saleor_app_stancer")

REPORT_EVENT = """
mutation ReportEvent(
  $id: ID!
  $pspReference: String!
  $type: TransactionEventTypeEnum!
  $amount: PositiveDecimal
  $message: String
) {
  transactionEventReport(
    id: $id
    pspReference: $pspReference
    type: $type
    amount: $amount
    message: $message
  ) {
    alreadyProcessed
    errors { field code message }
  }
}
"""


class ReportRefused(RuntimeError):
    """Saleor refused the event itself, and recorded a failed event on the transaction."""


async def report_event(
    http: AsyncClient, token: str, payment: storage.PendingPayment, event_type: str, message: str
) -> None:
    """Record the event on the Saleor transaction; Saleor ignores one it already has."""
    response = await http.post(
        settings.saleor_api_url,
        json={
            "query": REPORT_EVENT,
            "variables": {
                "id": payment.transaction_id,
                "pspReference": payment.payment_intent_id,
                "type": event_type,
                "amount": payment.amount,
                "message": message,
            },
        },
        headers={"Authorization": f"Bearer {token}"},
    )
    response.raise_for_status()
    body = response.json()
    report = (body.get("data") or {}).get("transactionEventReport") or {}
    if report.get("errors"):
        raise ReportRefused(f"Saleor refused {event_type}: {report['errors']}")
    if body.get("errors") or not report:
        raise RuntimeError(f"Saleor did not record {event_type}: {body.get('errors')}")


async def settle(http: AsyncClient, token: str, payment: storage.PendingPayment, now: Instant) -> None:
    async with stancer.connect() as api:
        intent = await api.payment_intents(payment.payment_intent_id)
        auto_capture = payment.auto_capture if intent.auto_capture is None else intent.auto_capture
        result = stancer.intent_result(intent.status, auto_capture=auto_capture)
        cancel_before = now - TimeDelta(seconds=settings.reconcile_cancel_after_seconds)
        if result.endswith("_ACTION_REQUIRED") and payment.created_at <= cancel_before:
            # Past this age nobody is paying: close the page so a late payment cannot slip through.
            intent = await intent.delete()
            result = stancer.intent_result(intent.status, auto_capture=auto_capture)
        if not stancer.is_settled(result):
            return
    await report_event(http, token, payment, result, f"Stancer payment intent status: {intent.status}")
    await storage.forget_payment(payment.payment_intent_id)
    logger.info("Reported %s for Stancer payment intent %s", result, payment.payment_intent_id)


async def reconcile_payments(http: AsyncClient, now: Instant) -> None:
    """Report to Saleor every tracked payment intent Stancer has settled since."""
    token = await storage.read_auth_token()
    if token is None:
        return
    cutoff = now - TimeDelta(seconds=settings.reconcile_after_seconds)
    for payment in await storage.pending_payments(created_before=cutoff):
        if payment.retry_at is not None and payment.retry_at > now:
            continue
        try:
            await settle(http, token, payment, now)
        except NotFoundError:
            # Typically an intent made with the test key, read after the switch to the live one.
            logger.warning("Stancer does not know payment intent %s, dropping it", payment.payment_intent_id)
            await storage.forget_payment(payment.payment_intent_id)
        except ReportRefused:
            logger.exception("Saleor refused the report for payment intent %s", payment.payment_intent_id)
            await defer(payment, now)
        except Exception:
            logger.exception("Could not settle Stancer payment intent %s", payment.payment_intent_id)


async def defer(payment: storage.PendingPayment, now: Instant) -> None:
    """Retry later and later, since each refusal adds a failed event to the transaction."""
    payment.refusals += 1
    if payment.refusals >= settings.reconcile_max_refusals:
        logger.error(
            "Giving up on payment intent %s after %d refusals: check its Saleor transaction %s by hand",
            payment.payment_intent_id,
            payment.refusals,
            payment.transaction_id,
        )
        await storage.forget_payment(payment.payment_intent_id)
        return
    delay = settings.reconcile_interval_seconds * 2**payment.refusals
    payment.retry_at = now + TimeDelta(seconds=delay)
    await storage.save_payment(payment)


async def run_forever() -> None:
    while True:
        await asyncio.sleep(settings.reconcile_interval_seconds)
        try:
            async with AsyncClient() as http:
                await reconcile_payments(http, Instant.now())
        except Exception:
            logger.exception("Payment reconciliation run failed")
