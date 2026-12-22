"""Authenticated, read-only browser endpoints for the Kova workbench."""

from __future__ import annotations

import asyncio
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, Depends, FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator

from kova.tools import ToolError, web as web_tools


class BrowserSearchBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query: str = Field(min_length=1, max_length=500, strict=True)

    @field_validator("query")
    @classmethod
    def clean_query(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("Enter a search term.")
        return value


class BrowserOpenBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    url: str = Field(min_length=8, max_length=2048, strict=True)

    @field_validator("url")
    @classmethod
    def clean_url(cls, value: str) -> str:
        value = value.strip()
        parts = urlsplit(value)
        try:
            parts.port  # Validate the optional port before it reaches the fetcher.
        except ValueError:
            raise ValueError("The URL contains an invalid port.") from None
        if (parts.scheme not in {"http", "https"} or not parts.hostname
                or parts.username is not None or parts.password is not None):
            raise ValueError("Only public HTTP and HTTPS URLs without embedded credentials are supported.")
        return value


def install_browser_routes(app: FastAPI, require_token) -> None:
    """Expose a small read-only browser API behind Kova's normal local session."""
    router = APIRouter(dependencies=[Depends(require_token)])

    @router.post("/browser/search")
    async def search(body: BrowserSearchBody) -> dict:
        try:
            rows = await asyncio.to_thread(web_tools.search, body.query)
        except ToolError as exc:
            raise HTTPException(422, str(exc)) from None
        except httpx.HTTPError:
            raise HTTPException(502, "The search service could not be reached.") from None
        safe_rows = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            url = row.get("url")
            if not isinstance(url, str):
                continue
            try:
                parsed = urlsplit(url)
            except ValueError:
                continue
            try:
                parsed.port
            except ValueError:
                continue
            if (parsed.scheme not in {"http", "https"} or not parsed.hostname
                    or parsed.username is not None or parsed.password is not None or len(url) > 2048):
                continue
            safe_rows.append({
                "title": str(row.get("title") or parsed.hostname)[:300],
                "url": url,
                "snippet": str(row.get("snippet") or "")[:1200],
            })
        return {"results": safe_rows}

    @router.post("/browser/open")
    async def open_page(body: BrowserOpenBody) -> dict:
        try:
            content = await asyncio.to_thread(web_tools._fetch, {"url": body.url})
        except ToolError as exc:
            raise HTTPException(422, str(exc)) from None
        except httpx.HTTPError:
            raise HTTPException(502, "That page could not be reached.") from None
        host = urlsplit(body.url).hostname or body.url
        return {"url": body.url, "title": host, "text": content}

    app.include_router(router)
