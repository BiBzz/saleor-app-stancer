"""Settle the payments whose customer never came back from Stancer's hosted page."""

from __future__ import annotations

import asyncio
import logging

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
    errors = body.get("errors") or report.get("errors")
    if errors or not report:
        raise RuntimeError(f"Saleor refused {event_type}: {errors}")


async def settle(http: AsyncClient, token: str, payment: storage.PendingPayment, now: Instant) -> None:
    async with stancer.connect() as api:
        intent = await api.payment_intents(payment.payment_intent_id)
        auto_capture = payment.auto_capture if intent.auto_capture is None else intent.auto_capture
        result = stancer.intent_result(intent.status, auto_capture=auto_capture)
        if result.endswith("_ACTION_REQUIRED"):
            if payment.created_at > now - TimeDelta(seconds=settings.reconcile_cancel_after_seconds):
                return
            # Past this age nobody is paying: close the page so a late payment cannot slip through.
            intent = await intent.delete()
            result = stancer.intent_result(intent.status, auto_capture=auto_capture)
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
        try:
            await settle(http, token, payment, now)
        except Exception:
            logger.exception("Could not settle Stancer payment intent %s", payment.payment_intent_id)


async def run_forever() -> None:
    while True:
        await asyncio.sleep(settings.reconcile_interval_seconds)
        try:
            async with AsyncClient() as http:
                await reconcile_payments(http, Instant.now())
        except Exception:
            logger.exception("Payment reconciliation run failed")
