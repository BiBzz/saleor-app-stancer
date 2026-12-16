# Architecture

## Why the integration has this shape

Stancer v2 is a hosted payment page. `POST /v2/payment_intents/` answers with a
`url` the customer is sent to, and the card is entered on Stancer's own page.
There is no client side tokenization step, so the storefront needs no Stancer
SDK and no publishable key, and this app never sees a card number.

Stancer's OpenAPI v2 spec documents no server to server notification: there is
no `notif`, `webhook` or `hook` schema in it. The payment result therefore
reaches Saleor only when the customer comes back to the return URL and the
storefront calls `transactionProcess`, which makes this app read the intent's
status with a `GET`. Two consequences:

- there is no Stancer signature scheme to implement, only Saleor's;
- a customer who pays and closes the tab leaves the Saleor transaction in
  `CHARGE_ACTION_REQUIRED` while Stancer has charged them, so the app polls
  Stancer itself (see "Reconciling abandoned payments").

## Talking to Stancer

Every Stancer call goes through [aiostancer](https://aiostancer.businessagile.eu),
our own typed client. `stancer.connect()` builds one per webhook delivery, used
as `async with`, so no connection outlives the request.

The app passes the secret key and the API URL explicitly from its own
`Settings` rather than letting aiostancer read `STANCER_SECRET_KEY` and
`STANCER_API_URL` itself. The two would agree on the variable names, but
aiostancer reads only the process environment while the app also reads `.env`,
and one settings object per deployment is the rule. `STANCER_API_URL` is the
host without `/v2`, since aiostancer's paths carry the version.

`STANCER_TIMEOUT_SECONDS` is one deadline, `asyncio.timeout` in
`stancer.connect()`, over everything a delivery asks Stancer, retries
included. aiostancer's own `retry_timeout` does not bound that on its own:
stamina only declines to start an attempt past it, and never cancels one in
flight, so an attempt started just before the budget ran out could add a full
request timeout. Keep the value under Saleor's synchronous webhook timeout.
aiostancer retries a `GET` or a `DELETE` on
throttling, gateway errors and transport errors, and retries a `POST` only when Stancer cannot have
processed it (429, 503, connection refused).

An HTTP error from Stancer (`StancerAPIError` and its subclasses) becomes the
event's failure result, with aiostancer's message. A transport error or a
timeout is not caught: the delivery fails, `_run_once` releases the idempotency
key, and Saleor's own retry runs the action again. Repeating is harmless for
those actions: initialize at worst leaves an unpaid intent behind, a charge
reads the intent before capturing it, and a cancelation deletes it.

A refund is the exception, since a second `POST /refund` refunds a second time.
When Stancer may have processed it (a timeout or a broken connection once the
request left, a 5xx other than 503, or an answer aiostancer cannot read), the
handler keeps the idempotency claim and answers with `pspReference` and no
`result`: Saleor keeps the refund pending instead of failed, a retried delivery
replays that answer, and the outcome is checked in Stancer before anyone
refunds again. Only an answer that proves Stancer did nothing (a 4xx, 429 or
503) is a `REFUND_FAILURE`, and only a connection that never opened releases
the key for a retry.

The live API differs from Stancer's OpenAPI document: dates are Unix seconds,
read as `whenever.Instant`, and `origin` is free text such as `"api"`. The test
fake in `tests/conftest.py` answers in those shapes, over httpx2's
`MockTransport`.

## Payments only

The app declares `HANDLE_PAYMENTS` and six synchronous transaction webhooks,
and nothing else. Order events (`ORDER_CONFIRMED` and friends) belong to
whatever system owns the merchant's own fulfilment rules, which installs its
own Saleor app with its own permissions. Saleor delivers an event to every app
subscribed to it, so there is nothing to forward between the two, no shared
secret, and no failure mode where a successful payment loses a downstream
side effect.

## Verifying Saleor's signature

Saleor signs a webhook as a JWS with a detached payload (RFC 7797, `b64:
false`) over the raw request body. The compact token carries an empty payload
segment, so the raw body has to be handed to PyJWT separately through
`detached_payload`.

`PyJWKClient.get_signing_key_from_jwt()` cannot be used: it decodes the whole
token to read `kid`, and that fails on an empty payload segment before the body
can be supplied. The key id is read with `jwt.get_unverified_header()`, which
only touches the header segment, and the key is then fetched with
`get_signing_key(kid)`.

The JWKS is fetched from `SALEOR_API_URL`, so a valid signature also proves the
delivery came from the Saleor instance this app is configured for.

The final JSON body is flat: fields asked for inside `... on SomeType { a b }`
arrive as `{"a": ..., "b": ...}`, not nested under a key named after the
subscription field.

## Idempotency

Since Saleor 3.23, `TransactionChargeRequested`, `TransactionRefundRequested`
and `TransactionCancelationRequested` carry an `idempotencyKey`, and a delivery
retry repeats the same key. `TransactionInitializeSession` has one too.

`handlers._run_once` claims the key in the `processed_action` table before doing
any work, stores the response it sent, and replays that stored response for any
later delivery of the same key. A unique index on the key is what makes the
claim safe: a second concurrent delivery fails to insert, finds no stored
response yet, and is answered with a failure result rather than being allowed
to charge or refund a second time. Work that raises releases the claim, so a
genuine retry after an outage does run; a refund whose outcome is unknown does
not raise, and keeps its claim (see "Talking to Stancer").

`TransactionProcessSession` carries no key and is deliberately not
deduplicated: it reads a status, and repeating it is how a pending payment gets
settled.

## Mapping Stancer statuses to Saleor results

Saleor 3.23 validates a synchronous response against a strict schema, and the
allowed `result` values differ per event. The session events accept the
`_SUCCESS`, `_REQUEST`, `_ACTION_REQUIRED` and `_FAILURE` values of the charge
and the authorization, while the requested action events accept only the
success or failure value for their own action.

For `transactionProcess`, Saleor treats every value except `_ACTION_REQUIRED`
as final: it stops calling the app for that transaction. So when Stancer
cannot be read (API error, timeout, connection failure), the process session
answers `CHARGE_ACTION_REQUIRED` (or `AUTHORIZATION_ACTION_REQUIRED`), the
storefront may ask again, and the reconciliation keeps the intent.

| Stancer intent status | Session result | Charge requested result |
| --- | --- | --- |
| `captured` | `CHARGE_SUCCESS` | `CHARGE_SUCCESS` |
| `processing` | `CHARGE_REQUEST` | no result: the charge stays pending, and the reconciliation reports it |
| `authorized` | `AUTHORIZATION_SUCCESS` | `CHARGE_SUCCESS` after capture |
| `require_payment_method`, `require_authentication`, `require_authorization` | `CHARGE_ACTION_REQUIRED` or `AUTHORIZATION_ACTION_REQUIRED` | `CHARGE_FAILURE`, no third value is allowed |
| `canceled`, `unpaid` | `CHARGE_FAILURE` or `AUTHORIZATION_FAILURE` | `CHARGE_FAILURE` |

Stancer documents `authorized` as funds reserved but not captured: an intent
created with `capture=true` stays there when the payment flow is interrupted
after 3-D Secure, and must then be captured by hand (User Area) or by
`TRANSACTION_CHARGE_REQUESTED`. It is therefore reported as an authorization
in both flows. `processing` follows a capture request (`to_capture`, then
`capture_sent`, which Stancer executes within the day) and is reported as a
pending charge, `CHARGE_REQUEST`. Saleor counts a pending charge towards a
fully paid checkout, so the order is still created, and the reconciliation
reports `CHARGE_SUCCESS` once Stancer reads `captured`.

The intent is created with Stancer's `capture` (`auto_capture` in aiostancer)
set only when `STANCER_CAPTURE` is true and Saleor's `actionType` is not
`AUTHORIZATION`. Without auto capture, an authorized intent is reported as an
authorization, so Saleor offers the capture and sends
`TRANSACTION_CHARGE_REQUESTED`; reporting it as charged would leave the
authorization to expire uncaptured. The session reads the flow from the
intent's own `capture` field, and from the event when Stancer omits it.

Stancer's capture takes no amount and captures the whole intent, so a charge
request for less than the authorized amount is answered `CHARGE_FAILURE`
before anything is captured, and a successful charge reports the amount the
intent holds rather than the one requested.

The response `amount` is optional since Saleor 3.21, and Saleor falls back to
the requested amount when it is absent. This app sends it when the event
carried one and omits it otherwise, which is what lets a pre-3.21 style
cancelation payload without `action.amount` still be answered correctly.

`pspReference` is mandatory on a successful response and optional on a failure
or action required one, so the failure paths omit it rather than sending an
empty string.

## Reconciling abandoned payments

The app keeps its own list of unsettled intents, the `pending_payment` table,
filled by `TRANSACTION_INITIALIZE_SESSION` and emptied by a cancelation or by
the reconciliation. `TRANSACTION_PROCESS_SESSION` leaves the row: if Saleor
never receives its answer (timeout, network cut, restart), the reconciliation
still reports the outcome, and Saleor answers `alreadyProcessed` when it did.
A row is never stored without a transaction ID and an amount, which the report
needs. Saleor offers an app no query for the transactions
it owns that are still waiting, and Stancer has no list filtered by status, so
this table is the only cheap way to know what to poll.

`reconcile.run_forever()` runs in the application's lifespan, one asyncio task
per process. Each run reads every intent older than `RECONCILE_AFTER_SECONDS`
and maps its status with the same `stancer.intent_result()` the session
handlers use, so a transaction reads the same whether the customer came back
or not.

Only a final result is reported. Saleor deduplicates `transactionEventReport`
on transaction, `pspReference` and type, and answers `alreadyProcessed` for
the same amount, but it never deduplicates `CHARGE_ACTION_REQUIRED`: reporting
a still pending intent on every run would pile up events. The amount sent is
the one Saleor requested at initialize, the same one the process session
reports, since a different amount for the same type is refused with
`INCORRECT_DETAILS`. Running two processes therefore only costs duplicate
calls.

A row Stancer answers with a 404 is dropped with a warning: it is typically an
intent created with the test key, read after the switch to the live one. A
report Saleor refuses in `transactionEventReport.errors` makes Saleor record a
failed event on the transaction, so the row is retried after
`RECONCILE_INTERVAL_SECONDS` times 2 to the power of its refusals, then dropped
with an error log after `RECONCILE_MAX_REFUSALS`. A top-level GraphQL error
(missing permission, for instance) records nothing and is retried on every
run.

An intent still unpaid after `RECONCILE_CANCEL_AFTER_SECONDS` is canceled in
Stancer, then reported failed. Without that, the polling would never end, or
would stop while the hosted page could still take a payment Saleor would never
hear of. An intent whose capture is under way (`processing`) is neither
reported nor canceled, and is read again until it is captured.

Turning the paid checkout into an order is Saleor's job, through the channel
setting `automaticallyCompleteFullyPaidCheckouts`: the app only reports the
charge, as it does for the customer who comes back.

The mutation needs `HANDLE_PAYMENTS` and the app being the transaction's
owner, which the install already grants. Its document is validated with the
subscriptions by `scripts/validate_subscriptions.py`.

## Keeping up with Saleor

`scripts/validate_subscriptions.py` downloads a given Saleor tag's own
`schema.graphql` and validates every subscription document in the manifest
against it:

```bash
uv run python scripts/validate_subscriptions.py 3.23.45
```

That is how the manifest was checked for 3.23.45. It is a CI job that is
allowed to fail, since it needs network access.
