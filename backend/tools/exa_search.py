"""Exa Search tool — semantic web search via Exa API (exa.ai).

Free tier: $10 in credits (≈1,400–2,500 instant searches), resets monthly.
Docs: https://docs.exa.ai/reference/search
"""

from __future__ import annotations

import asyncio
from typing import Optional

import httpx


class ExaSearchTool:
    """Search the web via Exa /search (instant) and return structured results.

    Each result contains: title, link, snippet, position.
    Supports multiple API keys (comma-separated) for round-robin rotation.
    """

    EXA_URL = "https://api.exa.ai/search"

    def __init__(self, settings=None) -> None:
        self._keys: list[str] = []
        if settings is not None:
            raw = getattr(settings, "exa_api_key", "") or ""
            self._keys = [k.strip() for k in raw.split(",") if k.strip()]
        self._idx = 0
        self._client: Optional[httpx.AsyncClient] = None

    def _next_key(self) -> str:
        if not self._keys:
            raise ValueError("EXA_API_KEY is not configured")
        key = self._keys[self._idx % len(self._keys)]
        self._idx += 1
        return key

    async def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=30.0)
        return self._client

    async def search(
        self,
        query: str,
        *,
        num: int = 10,
        gl: str = "",
        hl: str = "",
    ) -> list[dict]:
        """Execute a semantic web search via Exa API.

        Args:
            query: Search query string.
            num: Number of results to return (max 10 per base request).
            gl: Country code — appended to query as region hint (Exa has
                no native country param on instant search).
            hl: Language code — not used directly by Exa, ignored.

        Returns:
            List of result dicts with keys: title, link, snippet, position.
        """
        client = await self._get_client()

        effective_query = query
        if gl and len(gl) == 2:
            effective_query = f"{query} site:.{gl}"

        resp = await client.post(
            self.EXA_URL,
            headers={
                "Content-Type": "application/json",
                "x-api-key": self._next_key(),
            },
            json={
                "query": effective_query,
                "numResults": min(num, 10),
                "type": "auto",
            },
        )
        resp.raise_for_status()
        data = resp.json()

        results = []
        for i, item in enumerate(data.get("results", []), start=1):
            text = item.get("text") or ""
            snippet = text[:300] + "..." if len(text) > 300 else text
            results.append({
                "title": item.get("title", ""),
                "link": item.get("url", ""),
                "snippet": snippet,
                "position": i,
            })
        return results

    async def close(self) -> None:
        if self._client:
            await self._client.aclose()
            self._client = None
