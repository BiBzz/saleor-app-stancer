# Saleor app: Stancer

A [Saleor](https://saleor.io) payment app for [Stancer](https://www.stancer.com),
built on Saleor's Transactions API. It accepts card payments through Stancer's
hosted payment page, and handles the charge, refund and cancelation actions
Saleor requests afterwards.

Requires Saleor **3.23** or later. FastAPI, Python 3.12.

## How a payment flows

Stancer v2 is a hosted payment page, not a client side card tokenization API.
The card number never reaches this app, nor the storefront.

1. The storefront calls `transactionInitialize` on the Saleor API.
2. Saleor sends `TRANSACTION_INITIALIZE_SESSION` to this app, which creates a
   Stancer payment intent and answers `CHARGE_ACTION_REQUIRED` with
   `data.redirectUrl`.
3. The storefront sends the customer to that URL. They pay on Stancer's page
   and come back to the return URL.
4. The storefront calls `transactionProcess`. Saleor sends
   `TRANSACTION_PROCESS_SESSION`, and this app reads the intent's definitive
   status from Stancer and reports it.

Stancer v2 publishes no server to server notification, so step 4 is how the
result reaches Saleor when the customer comes back. For one who pays and
closes the tab, the app polls Stancer itself: see
[Abandoned payments](#abandoned-payments).

## Abandoned payments

Every payment intent the app creates is remembered until Saleor knows its
outcome. Every `RECONCILE_INTERVAL_SECONDS`, the app reads from Stancer each
intent still unsettled `RECONCILE_AFTER_SECONDS` after its creation:

- captured, authorized or failed: the app reports it with
  `transactionEventReport` (its own token, `HANDLE_PAYMENTS`), and forgets the
  intent;
- still awaiting the customer, or capture under way (`processing`): nothing is
  reported, and the intent is read again on the next run;
- still awaiting the customer `RECONCILE_CANCEL_AFTER_SECONDS` after creation:
  the app cancels it in Stancer, so it can no longer be paid, and reports the
  failure;
- unknown to Stancer (404): the app logs it and forgets the intent.

The customer coming back does not end the tracking: the poll reports the
outcome again, in case the answer to `transactionProcess` was lost. Reporting
twice is harmless: Saleor ignores an event it already holds for the same
transaction, `pspReference` and type, and answers `alreadyProcessed`. A failed
run (Stancer or Saleor unreachable) is logged and retried on the next one. A
report Saleor refuses (`INCORRECT_DETAILS`, for instance) adds a failed event
to the transaction, so it is retried after a doubling delay, then dropped with
an error log after `RECONCILE_MAX_REFUSALS` refusals.

For the checkout to become an order without the customer, enable
**Automatically complete checkouts when fully paid** in the channel's
settings in the Dashboard (`automaticallyCompleteFullyPaidCheckouts`).

## Webhooks

Six synchronous webhooks, all on the Transactions API, and no asynchronous one:

| Event | What this app does |
| --- | --- |
| `PAYMENT_GATEWAY_INITIALIZE_SESSION` | answers with empty data, there is no client side SDK to configure |
| `TRANSACTION_INITIALIZE_SESSION` | creates a payment intent, returns the hosted page URL |
| `TRANSACTION_PROCESS_SESSION` | reads the intent status and reports the result |
| `TRANSACTION_CHARGE_REQUESTED` | captures an authorized intent |
| `TRANSACTION_REFUND_REQUESTED` | refunds the intent, fully or partially |
| `TRANSACTION_CANCELATION_REQUESTED` | cancels the intent |

The app asks Saleor for the `HANDLE_PAYMENTS` permission, and nothing else.

## Install

Serve the app, then install it from the Saleor Dashboard under Configuration,
Apps, Install external app, with the manifest URL:

```
https://your-app-host/api/manifest
```

By script, `appInstall` requires both `appName` and `manifestUrl` since Saleor
3.23:

```graphql
mutation {
  appInstall(
    input: {
      appName: "Stancer"
      manifestUrl: "https://your-app-host/api/manifest"
      activateAfterInstallation: true
    }
  ) {
    appInstallation { id status }
    errors { field message code }
  }
}
```

Saleor then posts its install token to `/api/register`. The app keeps it only
if the request names `SALEOR_API_URL` and that Saleor accepts the token, so a
third party cannot replace the installation.

### Going live

When `STANCER_SECRET_KEY` changes from the test key (`stest_`) to the live one
(`sprod_`), Stancer no longer knows the intents created with the test key. The
reconciliation drops each one on its 404, with a warning, but emptying the
table at the switch keeps the logs clean:

```sql
DELETE FROM pending_payment;
```

## Configuration

Every setting comes from the environment, or from a `.env` file. See
[`.env.example`](.env.example).

| Variable | Default | Purpose |
| --- | --- | --- |
| `SALEOR_API_URL` | `http://localhost:8000/graphql/` | the Saleor instance, also where the app fetches the JWKS to verify webhook signatures |
| `APP_URL` | `http://localhost:8001` | public base URL of this app, used to build the manifest's target URLs |
| `APP_ID` | `stancer` | manifest id, must stay stable across deployments of the same app |
| `APP_NAME` | `Stancer` | name shown in the Dashboard |
| `APP_AUTHOR`, `APP_HOMEPAGE_URL`, `APP_SUPPORT_URL` | `Alexandre BERREBI`, this repository on GitHub, its issues | manifest identity shown in the Dashboard |
| `APP_DATA_PRIVACY_URL` | empty | the merchant's privacy policy, omitted from the manifest when empty |
| `STANCER_SECRET_KEY` | empty | Stancer API key, used as the HTTP Basic username with an empty password |
| `STANCER_API_URL` | `https://api.stancer.com` | Stancer API base URL, without the `/v2` version prefix |
| `STANCER_CAPTURE` | `true` | capture the payment as soon as it is authorized; when false, or when the channel uses Saleor's authorization flow, the payment is reported as an authorization and captured on Saleor's charge request |
| `STANCER_THREEDS` | `required` | 3-D Secure policy sent with the payment intent |
| `STANCER_PAYMENT_METHODS` | `["card"]` | methods offered on the hosted page |
| `STANCER_TIMEOUT_SECONDS` | `15` | deadline for all Stancer calls of one webhook delivery, retries included; keep it under the 18 s Saleor waits for a synchronous webhook |
| `RETURN_URLS` | `{}` | JSON mapping of Saleor channel slug to return URL, used when the storefront sends no `returnUrl` |
| `DEFAULT_RETURN_URL` | empty | return URL for channels absent from `RETURN_URLS` |
| `RECONCILE_INTERVAL_SECONDS` | `300` | time between two polls of the unsettled payments |
| `RECONCILE_AFTER_SECONDS` | `900` | age from which an unsettled payment is polled, which leaves the customer time to come back |
| `RECONCILE_CANCEL_AFTER_SECONDS` | `86400` | age from which a payment still awaiting the customer is canceled in Stancer and reported failed |
| `RECONCILE_MAX_REFUSALS` | `6` | refusals by Saleor of the same report after which the payment is dropped; the delay before each retry doubles from `RECONCILE_INTERVAL_SECONDS` |
| `DATABASE_URL` | `sqlite+aiosqlite:///./saleor_app_stancer.db` | holds the install token, the replay log and the unsettled payments |
| `POSTGRES_PASSWORD` | none | password of the Postgres started by `docker-compose.yml`, which refuses to start without it |

The app talks to Stancer through [aiostancer](https://aiostancer.businessagile.eu),
and hands it the key, URL and timeout from the variables above: aiostancer's
own `STANCER_*` variables are not read for those, and a `.env` file works.

A storefront that passes `returnUrl` in the `data` of `transactionInitialize`
overrides `RETURN_URLS`, provided it lands on the same scheme and host as one of
the configured return URLs; any other is ignored, so the hosted page cannot be
turned into an open redirect. Install the `postgres` extra to point `DATABASE_URL`
at PostgreSQL.

## Idempotency

Saleor 3.23 attaches an `idempotencyKey` to every charge, refund and
cancelation request, and repeats the same key when it retries a delivery. This
app records the response it sent for each key and replays it rather than asking
Stancer a second time, so a retried refund does not refund twice. A delivery
whose own work failed releases its key, so the next retry does run. A refund
Stancer may have made without saying so (timeout, broken connection, 5xx) is
answered without a result: Saleor shows it pending, and it is checked in the
Stancer dashboard rather than sent again.

`TRANSACTION_PROCESS_SESSION` carries no such key and is not deduplicated: it
is a status read, and repeating it is the point.

## Run it

```bash
uv sync
cp .env.example .env
uv run uvicorn saleor_app_stancer.app:app --reload --port 8001
```

With Docker, which is what Saleor needs to reach the app by name on a shared
network:

```bash
docker compose up -d --build
```

## Tests

```bash
uv run pytest
uv run ruff check .
uv run ruff format --check .
uv run mypy
```

The subscription documents in the manifest can be validated against any Saleor
release's own GraphQL schema:

```bash
uv run python scripts/validate_subscriptions.py 3.23.45
```

## What is verified, and what is not

The manifest shape, the webhook subscription documents, the synchronous
response schemas and the `idempotencyKey` field were checked against Saleor
**3.23.45**'s own published GraphQL schema and response validation code. An
earlier version of this code ran against a live Saleor 3.20 instance, where the
install handshake, the signature verification and a real
`PAYMENT_GATEWAY_INITIALIZE_SESSION` delivery were confirmed end to end.

Against the Stancer test API, through the app's own handlers: an intent was
created, read back as `CHARGE_ACTION_REQUIRED`, canceled, and read back as
`CHARGE_FAILURE`. Not yet exercised: paying on the hosted page and the return
trip. The amount unit is treated as minor units
(centimes), matching the `amount: 50` example in Stancer's OpenAPI v2 spec,
and that is the first thing to confirm on a real test payment.

The `transactionEventReport` mutation the reconciliation sends validates
against Saleor **3.23.49**'s schema (`scripts/validate_subscriptions.py`), and
a live 3.23.49 answers it with a `HANDLE_PAYMENTS` permission error for a
token without that permission. Not yet exercised: a reconciliation against a
real Stancer test payment and a transaction owned by an installed app.

## Licence

MIT, see [LICENSE](LICENSE). Written by Alexandre BERREBI, maintained by
[Business Agile](https://businessagile.eu), a European custom software studio.
Contributions are welcome, see [CONTRIBUTING.md](CONTRIBUTING.md).
