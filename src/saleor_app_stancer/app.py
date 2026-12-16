"""HTTP surface: manifest, install handshake and the webhook endpoint, plus the reconciliation loop."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from typing import Any

from fastapi import FastAPI, HTTPException, Request, status
from httpx2 import AsyncClient, HTTPError
from jwt import PyJWTError

from saleor_app_stancer import reconcile, storage
from saleor_app_stancer.config import settings
from saleor_app_stancer.handlers import SYNC_HANDLERS
from saleor_app_stancer.manifest import REGISTER_PATH, WEBHOOKS_PATH, build_manifest
from saleor_app_stancer.signature import verify_saleor_signature

logger = logging.getLogger("saleor_app_stancer")


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    await storage.init_db()
    reconciliation = asyncio.create_task(reconcile.run_forever())
    yield
    reconciliation.cancel()
    with suppress(asyncio.CancelledError):
        await reconciliation


app = FastAPI(
    title=f"Saleor app: {settings.app_name}",
    lifespan=lifespan,
    redirect_slashes=False,
)


@app.get("/health")
async def health() -> dict[str, Any]:
    return {"status": "ok"}


@app.get("/api/manifest")
async def manifest() -> dict[str, Any]:
    return build_manifest()


async def saleor_accepts_token(token: str) -> bool:
    """Whether the configured Saleor answers `app { id }` for this token."""
    try:
        async with AsyncClient() as http:
            response = await http.post(
                settings.saleor_api_url,
                json={"query": "{ app { id } }"},
                headers={"Authorization": f"Bearer {token}"},
            )
        body = response.json()
    except (HTTPError, ValueError):
        return False
    return response.is_success and not body.get("errors") and bool((body.get("data") or {}).get("app"))


@app.post(REGISTER_PATH)
async def register(request: Request) -> dict[str, Any]:
    saleor_api_url = request.headers.get("Saleor-Api-Url", "")
    if saleor_api_url.rstrip("/") != settings.saleor_api_url.rstrip("/"):
        logger.warning("Install handshake refused from Saleor-Api-Url=%r", saleor_api_url)
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Unknown Saleor instance")
    body = await request.json()
    token = body.get("auth_token")
    if not token:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Missing auth_token")
    if not await saleor_accepts_token(token):
        logger.warning("Install handshake refused: %s does not accept the token", settings.saleor_api_url)
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Token refused by Saleor")
    await storage.store_auth_token(token)
    return {}


@app.post(WEBHOOKS_PATH)
async def webhooks(request: Request) -> dict[str, Any]:
    raw_body = await request.body()
    signature = request.headers.get("Saleor-Signature", "")
    event = request.headers.get("Saleor-Event", "")

    try:
        payload = verify_saleor_signature(raw_body, signature)
    except (PyJWTError, TypeError) as exc:
        logger.error("Webhook signature verification failed for event=%s: %r", event, exc)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid webhook signature"
        ) from exc

    handler = SYNC_HANDLERS.get(event)
    if handler is None:
        logger.warning("Unhandled webhook event: %s", event)
        return {}
    return await handler(payload)
