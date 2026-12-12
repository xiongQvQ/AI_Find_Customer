"""Jina Reader tool backed directly by the public r.jina.ai endpoint."""

from __future__ import annotations

import logging
from typing import Optional

import httpx
from tenacity import before_sleep_log, retry, retry_if_exception, stop_after_attempt, wait_exponential

from config.settings import Settings, get_settings

logger = logging.getLogger(__name__)


def _is_retryable_error(exc: BaseException) -> bool:
    if isinstance(exc, httpx.HTTPStatusError):
        return exc.response.status_code == 429 or exc.response.status_code >= 500
    if isinstance(exc, (httpx.RequestError, httpx.TimeoutException)):
        return True
    return False


class JinaReaderTool:
    """Fetch clean Markdown from r.jina.ai for a target URL."""

    JINA_BASE = "https://r.jina.ai/"

    def __init__(self, settings: Settings | None = None) -> None:
        self._settings = settings or get_settings()
        self._client: Optional[httpx.AsyncClient] = None

    async def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            # A single ``timeout=60`` applies to the CONNECT phase too, so
            # one unreachable target cost 3 x 60s + backoff (~3.5 min) and
            # stalled the whole ReAct loop. Connect must fail fast; only
            # the read needs to be generous, because r.jina.ai genuinely
            # takes 20-40s to render a page.
            self._client = httpx.AsyncClient(
                timeout=httpx.Timeout(
                    connect=10.0,
                    read=45.0,
                    write=10.0,
                    pool=10.0,
                )
            )
        return self._client

    @retry(
        retry=retry_if_exception(_is_retryable_error),
        stop=stop_after_attempt(2),
        wait=wait_exponential(multiplier=1, min=1, max=4),
        before_sleep=before_sleep_log(logger, logging.WARNING),
        reraise=True,
    )
    async def read(self, url: str) -> str:
        """Read a URL through the Jina Reader service."""
        headers = {"Accept": "text/markdown"}
        if self._settings.jina_api_key:
            headers["Authorization"] = f"Bearer {self._settings.jina_api_key}"

        client = await self._get_client()
        try:
            resp = await client.get(f"{self.JINA_BASE}{url}", headers=headers)
        except httpx.TransportError as exc:
            # A pooled httpx connection can go stale against the proxy and
            # then fail forever: every retry reuses the same dead socket.
            # A one-shot client forces a brand-new socket for this request
            # WITHOUT closing the shared client (closing it would abort
            # the other in-flight reads that run concurrently).
            logger.warning(
                "[JinaReader] transport error (%s) — retrying on a fresh connection: %s",
                type(exc).__name__, url,
            )
            fresh = httpx.AsyncClient(
                timeout=httpx.Timeout(connect=10.0, read=45.0, write=10.0, pool=10.0),
            )
            try:
                resp = await fresh.get(f"{self.JINA_BASE}{url}", headers=headers)
            finally:
                await fresh.aclose()
        resp.raise_for_status()
        return resp.text

    async def close(self) -> None:
        if self._client:
            await self._client.aclose()
            self._client = None
