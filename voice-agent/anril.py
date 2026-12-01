"""The little HTTP client that talks to Anril's /api/v1/voice-ai/* doors. Every request carries the secret in
the Authorization header. A 404 means "this call is not ours to serve" (or is already over) and raises CallOver."""
from __future__ import annotations

import logging

import httpx

logger = logging.getLogger("voice-agent.anril")
TIMEOUT_SECONDS = 5.0


class CallOver(Exception):
    """Anril answered 404: the row is not a live AI call (any more). Stop talking about it."""


class AnrilError(Exception):
    """Anril could not be reached or answered with an error other than 404."""


class AnrilClient:
    def __init__(self, base_url: str, secret: str, http: httpx.AsyncClient | None = None):
        self._base = base_url.rstrip("/")
        self._headers = {"Authorization": f"Bearer {secret}"}
        self._http = http or httpx.AsyncClient(timeout=TIMEOUT_SECONDS)

    async def post(self, path: str, row: str, body: dict | None = None) -> dict:
        """POST {base}/api/v1/voice-ai/{path}/{row}. Example: post("note", row, {"text": "2 reports"}) -> {"ok": True}.
        Never logs the body or the headers (the session answer carries the client's Gemini key)."""
        url = f"{self._base}/api/v1/voice-ai/{path}/{row}"
        try:
            resp = await self._http.post(url, json=body or {}, headers=self._headers)
        except httpx.HTTPError as exc:
            raise AnrilError(f"{path}: {type(exc).__name__}") from None
        if resp.status_code == 404:
            raise CallOver(path)
        if resp.status_code >= 400:
            raise AnrilError(f"{path}: HTTP {resp.status_code}")
        try:
            data = resp.json()
        except ValueError:
            raise AnrilError(f"{path}: bad JSON") from None
        return data if isinstance(data, dict) else {}

    async def close(self) -> None:
        await self._http.aclose()
