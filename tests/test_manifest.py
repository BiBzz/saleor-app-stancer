from __future__ import annotations

import json
import re

import pytest

from saleor_app_stancer import APP_VERSION
from saleor_app_stancer.config import settings
from saleor_app_stancer.manifest import REQUIRED_SALEOR_VERSION, WEBHOOKS, build_manifest

REQUESTED_ACTION_EVENTS = {
    "TRANSACTION_CHARGE_REQUESTED",
    "TRANSACTION_REFUND_REQUESTED",
    "TRANSACTION_CANCELATION_REQUESTED",
}


def test_manifest_declares_payments_only() -> None:
    manifest = build_manifest()

    assert manifest["permissions"] == ["HANDLE_PAYMENTS"]
    assert manifest["version"] == APP_VERSION
    assert manifest["requiredSaleorVersion"] == REQUIRED_SALEOR_VERSION


def test_manifest_has_no_async_webhook() -> None:
    manifest = build_manifest()

    assert len(manifest["webhooks"]) == 6
    assert all(webhook["asyncEvents"] == [] for webhook in manifest["webhooks"])
    assert all(len(webhook["syncEvents"]) == 1 for webhook in manifest["webhooks"])


def test_webhook_target_urls_follow_app_url(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "app_url", "https://pay.example.com/")
    manifest = build_manifest()

    assert manifest["tokenTargetUrl"] == "https://pay.example.com/api/register"
    assert {webhook["targetUrl"] for webhook in manifest["webhooks"]} == {
        "https://pay.example.com/api/webhooks"
    }


def test_requested_action_webhooks_ask_for_the_idempotency_key() -> None:
    for webhook in WEBHOOKS:
        if set(webhook["syncEvents"]) & REQUESTED_ACTION_EVENTS:
            assert "idempotencyKey" in webhook["query"], webhook["identifier"]


def test_optional_identity_fields_are_omitted_when_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "app_author", "")
    monkeypatch.setattr(settings, "app_support_url", "")

    manifest = build_manifest()

    assert "author" not in manifest
    assert "supportUrl" not in manifest


def test_optional_identity_fields_are_included_when_set(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "app_author", "Example Ltd")
    monkeypatch.setattr(settings, "app_support_url", "https://example.com/support")

    manifest = build_manifest()

    assert manifest["author"] == "Example Ltd"
    assert manifest["supportUrl"] == "https://example.com/support"


def test_every_url_in_the_manifest_comes_from_configuration(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "app_url", "https://pay.example.com")
    monkeypatch.setattr(settings, "app_author", "")
    monkeypatch.setattr(settings, "app_homepage_url", "")
    monkeypatch.setattr(settings, "app_support_url", "")
    monkeypatch.setattr(settings, "app_data_privacy_url", "")

    urls = re.findall(r"https?://[^\"\s]+", json.dumps(build_manifest()))

    assert urls
    assert all(url.startswith("https://pay.example.com") for url in urls), urls
