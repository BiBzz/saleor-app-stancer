"""HTTP surface: manifest, install handshake and the webhook endpoint."""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, HTTPException, Request, status
from jwt import InvalidTokenError

from saleor_app_stancer import storage
from saleor_app_stancer.config import settings
from saleor_app_stancer.handlers import SYNC_HANDLERS
from saleor_app_stancer.manifest import REGISTER_PATH, WEBHOOKS_PATH, build_manifest
from saleor_app_stancer.signature import verify_saleor_signature

logger = logging.getLogger("saleor_app_stancer")


@asynccontextmanager
async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
    await storage.init_db()
    yield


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


@app.post(REGISTER_PATH)
async def register(request: Request) -> dict[str, Any]:
    body = await request.json()
    token = body.get("auth_token")
    if not token:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Missing auth_token")
    await storage.store_auth_token(token)
    return {}


@app.post(WEBHOOKS_PATH)
async def webhooks(request: Request) -> dict[str, Any]:
    raw_body = await request.body()
    signature = request.headers.get("Saleor-Signature", "")
    event = request.headers.get("Saleor-Event", "")

    try:
        payload = verify_saleor_signature(raw_body, signature)
    except (InvalidTokenError, TypeError) as exc:
        logger.error("Webhook signature verification failed for event=%s: %r", event, exc)
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid webhook signature"
        ) from exc

    handler = SYNC_HANDLERS.get(event)
    if handler is None:
        logger.warning("Unhandled webhook event: %s", event)
        return {}
    return await handler(payload)
