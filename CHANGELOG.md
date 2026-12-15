# Changelog

## 0.2.0

First release of the app as a repository of its own, extracted from a private
merchant back office and brought up to Saleor 3.23.

Added:

- `idempotencyKey` handling on the charge, refund, cancelation and initialize
  session events (Saleor 3.23), with a replay log so a retried delivery is
  never charged or refunded twice.
- `requiredSaleorVersion` and stable `identifier` values in the manifest, plus
  optional `author`, `homepageUrl`, `supportUrl` and `dataPrivacyUrl`.
- `scripts/validate_subscriptions.py`, which validates every subscription
  document against a given Saleor release's own GraphQL schema.
- Configurable app identity, Stancer endpoint, capture, 3-D Secure policy,
  payment methods and per channel return URLs.

Changed:

- The response `amount` is now omitted when the event carries none, which
  Saleor has accepted since 3.21.
- An unfinished payment intent is reported as `CHARGE_ACTION_REQUIRED` on a
  process session, instead of `CHARGE_FAILURE`.
- A failed session response no longer sends an empty `pspReference`.
- The app asks for `HANDLE_PAYMENTS` only. Order events and the merchant's own
  fulfilment rules are out of scope.
- SQLite is the default store, and PostgreSQL an extra.
