"""Firecrawl Search tool — web search via Firecrawl /v1/search (firecrawl.dev).

Free tier: 1,000 credits/month (search = 2 credits per 10 results ≈ 500 searches).
Docs: https://docs.firecrawl.dev/features/search
"""

from __future__ import annotations

from typing import Optional

import httpx


class FirecrawlSearchTool:
    """Search the web via Firecrawl /v1/search and return structured results.

    Each result contains: title, link, snippet, position.
    Supports multiple API keys (comma-separated) for round-robin rotation
    across accounts (each account has its own monthly free quota).
    """

    FIRECRAWL_URL = "https://api.firecrawl.dev/v1/search"

    def __init__(self, settings=None) -> None:
        self._keys: list[str] = []
        if settings is not None:
            raw = getattr(settings, "firecrawl_api_key", "") or ""
            self._keys = [k.strip() for k in raw.split(",") if k.strip()]
        self._idx = 0
        self._client: Optional[httpx.AsyncClient] = None

    def _next_key(self) -> str:
        if not self._keys:
            raise ValueError("FIRECRAWL_API_KEY is not configured")
        key = self._keys[self._idx % len(self._keys)]
        self._idx += 1
        return key

    async def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=60.0)
        return self._client

    async def search(
        self,
        query: str,
        *,
        num: int = 10,
        gl: str = "",
        hl: str = "",
    ) -> list[dict]:
        """Execute a web search via Firecrawl API.

        Args:
            query: Search query string.
            num: Number of results to return.
            gl: Country code — appended to query as region hint.
            hl: Language code — not used directly by Firecrawl, ignored.

        Returns:
            List of result dicts with keys: title, link, snippet, position.
        """
        client = await self._get_client()

        effective_query = query
        if gl and len(gl) == 2:
            effective_query = f"{query} site:.{gl}"

        resp = await client.post(
            self.FIRECRAWL_URL,
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self._next_key()}",
            },
            json={
                "query": effective_query,
                "limit": max(1, min(num, 20)),
            },
        )
        resp.raise_for_status()
        data = resp.json()

        results = []
        for i, item in enumerate(data.get("data", []), start=1):
            snippet = item.get("description") or item.get("markdown") or ""
            snippet = snippet[:300] + "..." if len(snippet) > 300 else snippet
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
