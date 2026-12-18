# Changelog

## Unreleased

Added:

- A payment the customer never came back from is settled anyway. The app
  remembers every intent it creates, polls Stancer for those still unsettled
  after `RECONCILE_AFTER_SECONDS`, and reports the outcome to Saleor with
  `transactionEventReport`. An intent still unpaid after
  `RECONCILE_CANCEL_AFTER_SECONDS` is canceled in Stancer and reported failed.
  An intent Stancer does not know (404) is dropped, and a report Saleor
  refuses is retried after a doubling delay, at most `RECONCILE_MAX_REFUSALS`
  times.

Changed:

- A refund Stancer answers with `payment_canceled` is reported as
  `REFUND_SUCCESS`. Refunding a payment on the day it was taken cancels it
  before settlement, so the customer is not charged; the app used to report a
  failure, and Saleor kept showing the amount as charged.
- When Stancer cannot be read, `TRANSACTION_PROCESS_SESSION` answers
  `CHARGE_ACTION_REQUIRED` (or `AUTHORIZATION_ACTION_REQUIRED`) instead of the
  final `CHARGE_FAILURE`, so a payment Stancer took is not marked failed for
  good. Transport errors and timeouts are caught too.
- An `authorized` intent is reported as `AUTHORIZATION_SUCCESS` even with auto
  capture, since Stancer only captures it on request, and a `processing` one
  as `CHARGE_REQUEST` instead of `CHARGE_SUCCESS`.
- A charge request whose capture Stancer has not executed yet (`processing`)
  is answered without a result, so Saleor keeps the charge pending, and the
  reconciliation reports `CHARGE_SUCCESS` once the intent is captured. It was
  answered `CHARGE_FAILURE`.
- The Stancer client is [aiostancer](https://aiostancer.businessagile.eu)
  `0.1.0` instead of a hand written one. The app still passes the key, URL and
  timeout from its own settings, and Saleor sees the same results; the
  `message` of a failure now carries aiostancer's wording.
- `STANCER_API_URL` is the host without `/v2` (default
  `https://api.stancer.com`). A deployment that sets it must drop the suffix.
- Stancer calls are retried on throttling and transient failures, and one
  deadline of `STANCER_TIMEOUT_SECONDS` covers every Stancer call of a
  delivery, retries included.
- A payment created without auto capture (`STANCER_CAPTURE=false`, or a
  channel on Saleor's authorization flow) is reported as an authorization,
  so Saleor offers the capture, instead of as a charge.
- A partial charge request is refused, since Stancer captures an intent in
  full; it used to capture everything while Saleor recorded the partial amount.
- A refund whose outcome is unknown (timeout, broken connection, 5xx, or an
  answer that cannot be read) stays pending in Saleor and keeps its
  idempotency key, rather than being reported failed or sent again.
- The database layer is now asynchronous: SQLModel's `AsyncSession` over
  `aiosqlite` by default and `asyncpg` for Postgres, so a webhook handler no
  longer blocks the event loop while it reads or writes the replay log.
- Timestamps come from `whenever` rather than `datetime`, which makes the
  absence of a naive local time structural rather than a convention.
- Third party libraries are imported by name rather than by module, and HTTP
  status codes are `fastapi.status` constants rather than bare integers.
- No route path ends with a slash and `redirect_slashes` is off, so a client
  calls exactly the path the manifest declares. A test walks the routes.
- `scripts/validate_subscriptions.py` is a typer command rather than a hand
  rolled `sys.argv` reader.
- The HTTP client is `httpx2`, pinned at `2.16.0`. httpx has had no stable
  release since December 2024 and httpx2 is its successor, maintained by
  Pydantic with the same API.

Removed:

- The hand written Stancer client in `stancer.py`, which keeps only the
  status mapping, the amount conversion and `connect()`.
- The `respx` development dependency. The Stancer API is now faked with
  `MockTransport`, which ships with the HTTP client itself.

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
