"""TregPeopleSearchTool — routed people/decision-maker search via treg.

Calls ``treg.people.search`` (best of 26 providers, free tiers tried first,
miss-waterfall with a hard per-call cost ceiling). Persons come back with
name / title / company / email / linkedin — verified emails are the
pipeline's job (see EmailVerifierTool), this tool just finds rows.

Row shape (normalized, best-effort across providers):
    {name, title, company, company_domain, email, linkedin, location, country}
"""

from __future__ import annotations

import logging
from typing import Optional

from config.settings import Settings, get_settings
from tools.treg_web_search import _treg_post

logger = logging.getLogger(__name__)

_ENDPOINT = "treg.people.search"


def _first(row: dict, *keys: str) -> str:
    """Return the first non-empty string value among keys."""
    for k in keys:
        v = row.get(k)
        if isinstance(v, str) and v.strip():
            return v.strip()
        if isinstance(v, dict):
            # some providers nest {"linkedin": {"url": ...}} etc.
            for inner in ("url", "value", "name"):
                iv = v.get(inner)
                if isinstance(iv, str) and iv.strip():
                    return iv.strip()
    return ""


def _normalize_person(row: dict) -> dict:
    if not isinstance(row, dict):
        return {}
    return {
        "name": _first(row, "name", "full_name", "person_name"),
        "title": _first(row, "title", "job_title", "role", "headline", "position"),
        "company": _first(row, "company", "company_name", "organization", "employer"),
        "company_domain": _first(
            row, "company_domain", "domain", "website", "website_url", "company_website"
        ).lower().removeprefix("https://").removeprefix("http://").split("/")[0].removeprefix("www.").strip(),
        "email": _first(row, "email", "work_email", "business_email", "professional_email").lower(),
        "linkedin": _first(row, "linkedin", "linkedin_url", "linkedin_profile"),
        "location": _first(row, "location", "city", "region"),
        "country": _first(row, "country", "country_code").upper()[:2],
    }


def _parse_people(payload: dict) -> tuple[list[dict], str]:
    output = payload.get("output") or {}
    rows = output.get("people") or output.get("results") or []
    meta = payload.get("_treg") or {}
    people = [p for p in (_normalize_person(r) for r in rows if isinstance(r, dict)) if p.get("name") or p.get("email")]
    return people, str(meta.get("served_by") or "")


class TregPeopleSearchTool:
    """Routed people search — free-text description or company+title lookup."""

    def __init__(self, settings: Settings | None = None, budget=None) -> None:
        self._settings = settings or get_settings()
        if not (isinstance(self._settings.treg_api_key, str) and self._settings.treg_api_key):
            raise ValueError("TregPeopleSearchTool requires TREG_API_KEY.")
        # Hunt-wide USD ceiling — people search is ~$0.007 a call, so it
        # must not be able to run past the hunt's ceiling.
        self._budget = budget

    async def search(
        self,
        *,
        q: str = "",
        title: str = "",
        company_domain: str = "",
        country: str = "",
        location: str = "",
        limit: Optional[int] = None,
    ) -> dict:
        """Search people.

        Requires one of: q | title | company_domain | company_domain+title.
        ``limit`` is THE price dial (most providers bill per row) — defaults to
        settings.treg_people_search_limit.

        Returns:
            {"people": [normalized rows], "served_by": str, "cost_usd": float}
        """
        body: dict = {}
        if q:
            body["q"] = q
        if title:
            body["title"] = title
        if company_domain:
            body["company_domain"] = company_domain.lower().removeprefix("https://").removeprefix("http://").split("/")[0].removeprefix("www.")
        if country:
            body["country"] = country.upper()[:2]
        if location:
            body["location"] = location
        body["limit"] = max(1, min(int(limit or getattr(self._settings, "treg_people_search_limit", 5)), 25))

        max_cost = float(getattr(self._settings, "treg_people_search_max_cost", 0.02))
        treg = await _treg_post(
            self._settings.treg_base_url,
            self._settings.treg_api_key,
            _ENDPOINT,
            body,
            max_cost,
            budget=self._budget,
        )
        if treg is None:
            raise RuntimeError("treg people search unavailable")
        payload, cost_usd = treg
        people, served_by = _parse_people(payload)
        logger.info(
            "[TregPeople] body=%s -> %d people ($%.5f, served by %s)",
            {k: v for k, v in body.items() if k != "limit"} | {"limit": body["limit"]},
            len(people), cost_usd, served_by or "?",
        )
        return {"people": people, "served_by": served_by, "cost_usd": cost_usd}
