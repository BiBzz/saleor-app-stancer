"""Saleor app manifest: identity, permissions and webhook subscriptions."""

from __future__ import annotations

from typing import Any

from saleor_app_stancer import APP_VERSION
from saleor_app_stancer.config import settings

REGISTER_PATH = "/api/register"
WEBHOOKS_PATH = "/api/webhooks"

REQUIRED_SALEOR_VERSION = ">=3.23 <4"

_SESSION_SOURCE_OBJECT = """
  sourceObject {
    __typename
    ... on Checkout { id channel { slug } }
    ... on Order { id channel { slug } }
  }
"""

_REQUESTED_ACTION_FIELDS = """
  transaction { id pspReference }
  action { actionType amount currency }
  idempotencyKey
"""

WEBHOOKS: list[dict[str, Any]] = [
    {
        "identifier": "payment-gateway-initialize-session",
        "name": "Payment gateway initialize session",
        "syncEvents": ["PAYMENT_GATEWAY_INITIALIZE_SESSION"],
        "query": """subscription {
            event {
                ... on PaymentGatewayInitializeSession {
                    sourceObject { __typename ... on Checkout { id } ... on Order { id } }
                    amount
                    data
                }
            }
        }""",
    },
    {
        "identifier": "transaction-initialize-session",
        "name": "Transaction initialize session",
        "syncEvents": ["TRANSACTION_INITIALIZE_SESSION"],
        "query": f"""subscription {{
            event {{
                ... on TransactionInitializeSession {{
                    transaction {{ id pspReference }}
                    action {{ actionType amount currency }}
                    {_SESSION_SOURCE_OBJECT}
                    data
                    merchantReference
                    idempotencyKey
                }}
            }}
        }}""",
    },
    {
        "identifier": "transaction-process-session",
        "name": "Transaction process session",
        "syncEvents": ["TRANSACTION_PROCESS_SESSION"],
        "query": f"""subscription {{
            event {{
                ... on TransactionProcessSession {{
                    transaction {{ id pspReference }}
                    action {{ actionType amount currency }}
                    {_SESSION_SOURCE_OBJECT}
                    data
                    merchantReference
                }}
            }}
        }}""",
    },
    {
        "identifier": "transaction-charge-requested",
        "name": "Transaction charge requested",
        "syncEvents": ["TRANSACTION_CHARGE_REQUESTED"],
        "query": (
            "subscription { event { ... on TransactionChargeRequested { "
            f"{_REQUESTED_ACTION_FIELDS}"
            " } } }"
        ),
    },
    {
        "identifier": "transaction-refund-requested",
        "name": "Transaction refund requested",
        "syncEvents": ["TRANSACTION_REFUND_REQUESTED"],
        "query": (
            "subscription { event { ... on TransactionRefundRequested { "
            f"{_REQUESTED_ACTION_FIELDS}"
            " } } }"
        ),
    },
    {
        "identifier": "transaction-cancelation-requested",
        "name": "Transaction cancelation requested",
        "syncEvents": ["TRANSACTION_CANCELATION_REQUESTED"],
        "query": (
            "subscription { event { ... on TransactionCancelationRequested { "
            f"{_REQUESTED_ACTION_FIELDS}"
            " } } }"
        ),
    },
]


def build_manifest() -> dict[str, Any]:
    base = settings.app_url.rstrip("/")
    manifest: dict[str, Any] = {
        "id": settings.app_id,
        "version": APP_VERSION,
        "name": settings.app_name,
        "about": "Card payments through Stancer's hosted payment page, on Saleor's Transactions API.",
        "permissions": ["HANDLE_PAYMENTS"],
        "requiredSaleorVersion": REQUIRED_SALEOR_VERSION,
        "tokenTargetUrl": f"{base}{REGISTER_PATH}",
        "webhooks": [
            {
                "identifier": webhook["identifier"],
                "name": webhook["name"],
                "targetUrl": f"{base}{WEBHOOKS_PATH}",
                "query": webhook["query"],
                "syncEvents": webhook.get("syncEvents", []),
                "asyncEvents": webhook.get("asyncEvents", []),
            }
            for webhook in WEBHOOKS
        ],
    }
    for key, value in (
        ("author", settings.app_author),
        ("homepageUrl", settings.app_homepage_url),
        ("supportUrl", settings.app_support_url),
        ("dataPrivacyUrl", settings.app_data_privacy_url),
    ):
        if value:
            manifest[key] = value
    return manifest
