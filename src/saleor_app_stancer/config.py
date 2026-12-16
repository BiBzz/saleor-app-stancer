from __future__ import annotations

from urllib.parse import urlsplit

from aiostancer.types import PaymentMethod, ThreeDSMode
from pydantic import AnyHttpUrl, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8")

    saleor_api_url: str = "http://localhost:8000/graphql/"
    app_url: str = "http://localhost:8001"

    app_id: str = "stancer"
    app_name: str = "Stancer"
    app_author: str = "Alexandre BERREBI"
    app_homepage_url: str = "https://github.com/BiBzz/saleor-app-stancer"
    app_support_url: str = "https://github.com/BiBzz/saleor-app-stancer/issues"
    # The merchant's privacy policy, not ours: set per deployment.
    app_data_privacy_url: str = ""

    stancer_api_url: str = "https://api.stancer.com"
    stancer_secret_key: str = ""
    stancer_capture: bool = True
    stancer_threeds: ThreeDSMode = ThreeDSMode.REQUIRED
    stancer_payment_methods: list[PaymentMethod] = [PaymentMethod.CARD]
    # Saleor stops waiting for a synchronous webhook after 18 s.
    stancer_timeout_seconds: float = 15.0

    # Fallback return URLs per Saleor channel slug, used when the storefront
    # sends no `returnUrl` of its own.
    return_urls: dict[str, str] = {}
    default_return_url: str = ""

    # Stancer sends no webhook: payments the customer never came back from are polled.
    reconcile_interval_seconds: float = 300.0
    reconcile_after_seconds: float = 900.0
    reconcile_cancel_after_seconds: float = 86400.0
    # A report Saleor refuses is retried with a doubling delay, then dropped.
    reconcile_max_refusals: int = 6

    database_url: str = "sqlite+aiosqlite:///./saleor_app_stancer.db"

    @field_validator("saleor_api_url")
    @classmethod
    def _an_http_url(cls, value: str) -> str:
        AnyHttpUrl(value)
        return value

    def accepts_return_url(self, url: str) -> bool:
        """Whether a return URL sent by the storefront lands on one of the configured sites."""
        configured = [*self.return_urls.values(), self.default_return_url]
        origin = urlsplit(url)[:2]
        return any(origin == urlsplit(known)[:2] for known in configured if known)

    def return_url_for(self, channel_slug: str | None) -> str:
        if channel_slug and channel_slug in self.return_urls:
            return self.return_urls[channel_slug]
        if self.default_return_url:
            return self.default_return_url
        if self.return_urls:
            return next(iter(self.return_urls.values()))
        return ""


settings = Settings()
