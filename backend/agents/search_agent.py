"""SearchAgent — Google Maps-only discovery with concurrency and dedup."""

from __future__ import annotations

import asyncio
import logging
import os
from typing import Any

from config.settings import get_settings
from graph.state import HuntState
from tools.google_maps_search import GoogleMapsSearchTool
from tools.platform_registry import PlatformRegistryTool  # backward-compatible patch target
from tools.web_search import WebSearchTool  # backward-compatible patch target

logger = logging.getLogger(__name__)

# ── Region → Serper geo params mapping ───────────────────────────────────
# Kept here because KeywordGenAgent imports _REGION_GEO for language hints.
_REGION_GEO: dict[str, dict[str, str]] = {
    # English — Countries
    "germany": {"gl": "de", "hl": "de"},
    "france": {"gl": "fr", "hl": "fr"},
    "uk": {"gl": "uk", "hl": "en"},
    "united kingdom": {"gl": "uk", "hl": "en"},
    "italy": {"gl": "it", "hl": "it"},
    "spain": {"gl": "es", "hl": "es"},
    "netherlands": {"gl": "nl", "hl": "nl"},
    "poland": {"gl": "pl", "hl": "pl"},
    "czech republic": {"gl": "cz", "hl": "cs"},
    "czechia": {"gl": "cz", "hl": "cs"},
    "romania": {"gl": "ro", "hl": "ro"},
    "hungary": {"gl": "hu", "hl": "hu"},
    "turkey": {"gl": "tr", "hl": "tr"},
    "russia": {"gl": "ru", "hl": "ru"},
    "ukraine": {"gl": "ua", "hl": "uk"},
    "sweden": {"gl": "se", "hl": "sv"},
    "norway": {"gl": "no", "hl": "no"},
    "denmark": {"gl": "dk", "hl": "da"},
    "finland": {"gl": "fi", "hl": "fi"},
    "portugal": {"gl": "pt", "hl": "pt"},
    "austria": {"gl": "at", "hl": "de"},
    "switzerland": {"gl": "ch", "hl": "de"},
    "belgium": {"gl": "be", "hl": "nl"},
    "greece": {"gl": "gr", "hl": "el"},
    "usa": {"gl": "us", "hl": "en"},
    "united states": {"gl": "us", "hl": "en"},
    "canada": {"gl": "ca", "hl": "en"},
    "australia": {"gl": "au", "hl": "en"},
    "new zealand": {"gl": "nz", "hl": "en"},
    "japan": {"gl": "jp", "hl": "ja"},
    "south korea": {"gl": "kr", "hl": "ko"},
    "india": {"gl": "in", "hl": "en"},
    "brazil": {"gl": "br", "hl": "pt"},
    "mexico": {"gl": "mx", "hl": "es"},
    "china": {"gl": "cn", "hl": "zh-cn"},
    "singapore": {"gl": "sg", "hl": "en"},
    "thailand": {"gl": "th", "hl": "th"},
    "vietnam": {"gl": "vn", "hl": "vi"},
    "indonesia": {"gl": "id", "hl": "id"},
    "malaysia": {"gl": "my", "hl": "en"},
    "philippines": {"gl": "ph", "hl": "en"},
    "south africa": {"gl": "za", "hl": "en"},
    "uae": {"gl": "ae", "hl": "en"},
    "saudi arabia": {"gl": "sa", "hl": "ar"},
    # English — Composite regions
    "europe": {"gl": "de", "hl": "en"},
    "western europe": {"gl": "de", "hl": "en"},
    "eastern europe": {"gl": "pl", "hl": "en"},
    "central europe": {"gl": "de", "hl": "en"},
    "northern europe": {"gl": "se", "hl": "en"},
    "southern europe": {"gl": "it", "hl": "en"},
    "nordic": {"gl": "se", "hl": "en"},
    "scandinavia": {"gl": "se", "hl": "en"},
    "north america": {"gl": "us", "hl": "en"},
    "south america": {"gl": "br", "hl": "pt"},
    "latin america": {"gl": "br", "hl": "es"},
    "southeast asia": {"gl": "sg", "hl": "en"},
    "east asia": {"gl": "jp", "hl": "en"},
    "south asia": {"gl": "in", "hl": "en"},
    "middle east": {"gl": "ae", "hl": "en"},
    "africa": {"gl": "za", "hl": "en"},
    "oceania": {"gl": "au", "hl": "en"},
    # Chinese — Countries
    "德国": {"gl": "de", "hl": "de"},
    "法国": {"gl": "fr", "hl": "fr"},
    "英国": {"gl": "uk", "hl": "en"},
    "意大利": {"gl": "it", "hl": "it"},
    "西班牙": {"gl": "es", "hl": "es"},
    "荷兰": {"gl": "nl", "hl": "nl"},
    "波兰": {"gl": "pl", "hl": "pl"},
    "捷克": {"gl": "cz", "hl": "cs"},
    "罗马尼亚": {"gl": "ro", "hl": "ro"},
    "匈牙利": {"gl": "hu", "hl": "hu"},
    "土耳其": {"gl": "tr", "hl": "tr"},
    "俄罗斯": {"gl": "ru", "hl": "ru"},
    "乌克兰": {"gl": "ua", "hl": "uk"},
    "瑞典": {"gl": "se", "hl": "sv"},
    "挪威": {"gl": "no", "hl": "no"},
    "丹麦": {"gl": "dk", "hl": "da"},
    "芬兰": {"gl": "fi", "hl": "fi"},
    "葡萄牙": {"gl": "pt", "hl": "pt"},
    "奥地利": {"gl": "at", "hl": "de"},
    "瑞士": {"gl": "ch", "hl": "de"},
    "比利时": {"gl": "be", "hl": "nl"},
    "希腊": {"gl": "gr", "hl": "el"},
    "美国": {"gl": "us", "hl": "en"},
    "加拿大": {"gl": "ca", "hl": "en"},
    "澳大利亚": {"gl": "au", "hl": "en"},
    "新西兰": {"gl": "nz", "hl": "en"},
    "日本": {"gl": "jp", "hl": "ja"},
    "韩国": {"gl": "kr", "hl": "ko"},
    "印度": {"gl": "in", "hl": "en"},
    "巴西": {"gl": "br", "hl": "pt"},
    "墨西哥": {"gl": "mx", "hl": "es"},
    "中国": {"gl": "cn", "hl": "zh-cn"},
    "新加坡": {"gl": "sg", "hl": "en"},
    "泰国": {"gl": "th", "hl": "th"},
    "越南": {"gl": "vn", "hl": "vi"},
    "印尼": {"gl": "id", "hl": "id"},
    "印度尼西亚": {"gl": "id", "hl": "id"},
    "马来西亚": {"gl": "my", "hl": "en"},
    "菲律宾": {"gl": "ph", "hl": "en"},
    "南非": {"gl": "za", "hl": "en"},
    "阿联酋": {"gl": "ae", "hl": "en"},
    "沙特": {"gl": "sa", "hl": "ar"},
    "沙特阿拉伯": {"gl": "sa", "hl": "ar"},
    # Chinese — Composite regions
    "欧洲": {"gl": "de", "hl": "en"},
    "西欧": {"gl": "de", "hl": "en"},
    "东欧": {"gl": "pl", "hl": "en"},
    "中欧": {"gl": "de", "hl": "en"},
    "北欧": {"gl": "se", "hl": "en"},
    "南欧": {"gl": "it", "hl": "en"},
    "北美": {"gl": "us", "hl": "en"},
    "南美": {"gl": "br", "hl": "pt"},
    "拉丁美洲": {"gl": "br", "hl": "es"},
    "东南亚": {"gl": "sg", "hl": "en"},
    "东亚": {"gl": "jp", "hl": "en"},
    "南亚": {"gl": "in", "hl": "en"},
    "中东": {"gl": "ae", "hl": "en"},
    "非洲": {"gl": "za", "hl": "en"},
    "大洋洲": {"gl": "au", "hl": "en"},
}


def _build_iso_geo_index() -> dict[str, dict[str, str]]:
    """Reverse index from ISO-2 country codes to region params.

    The table above is keyed by full English names ("usa", "germany"), but the
    hunt API accepts whatever the caller sends -- in practice ISO-2 codes
    ("US", "CA", "DE"), which produced Serper 400s because the lookup missed
    and no geo params were sent. Every entry carries its ISO-2 code in "gl",
    so the index is derived from the table itself instead of being maintained
    by hand: no second list to forget to update.
    """
    index: dict[str, dict[str, str]] = {}
    for params in _REGION_GEO.values():
        code = params.get("gl", "").strip().lower()
        # First writer wins: country entries are declared before the
        # composite regions ("europe", "north america"), so "de" resolves to
        # Germany rather than to the European composite.
        if code and code not in index:
            index[code] = params
    return index


_ISO_GEO = _build_iso_geo_index()


def _normalize_region_key(region: str) -> str:
    """Normalize a region token for table lookup.

    Underscores and hyphens become spaces ("north_america" -> "north america"),
    because the table is keyed with spaces.
    """
    key = region.strip().lower().replace("_", " ").replace("-", " ")
    return " ".join(key.split())


def _resolve_geo_params(target_regions: list[str]) -> dict[str, str]:
    """Convert target_regions list to Serper gl/hl params using first match.

    Accepts full names ("United States"), ISO-2 codes ("US") and the
    underscore/hyphen variants of composite regions.
    """
    for region in target_regions:
        key = _normalize_region_key(region)
        if not key:
            continue
        if key in _REGION_GEO:
            return _REGION_GEO[key]
        if key in _ISO_GEO:
            return _ISO_GEO[key]
        logger.warning("Unrecognized region %r -- searching globally", region)
    return {}


_CHINA_KEYWORDS = {"china", "中国", "cn", "大陆", "mainland china"}


def _is_china_region(target_regions: list[str]) -> bool:
    """Backward-compatible helper kept for tests and external imports."""
    for region in target_regions:
        if region.strip().lower() in _CHINA_KEYWORDS:
            return True
    return False


def _build_maps_snippet(place: dict) -> str:
    """Build a compact snippet from Maps place data."""
    parts = []
    if place.get("type"):
        parts.append(place["type"])
    if place.get("address"):
        parts.append(place["address"])
    if place.get("phone_number"):
        parts.append(place["phone_number"])
    if place.get("rating"):
        parts.append(f"Rating: {place['rating']}/5 ({place.get('rating_count', 0)} reviews)")
    return " | ".join(parts)


def _result_identity_key(item: dict) -> str:
    """Stable dedupe key for a search result, including Maps-only rows without website."""
    link = (item.get("link") or "").strip().lower()
    if link:
        return f"url:{link}"

    maps_data = item.get("maps_data") or {}
    place_id = (maps_data.get("place_id") or maps_data.get("cid") or "").strip().lower()
    if place_id:
        return f"place:{place_id}"

    title = (item.get("title") or "").strip().lower()
    address = (maps_data.get("address") or "").strip().lower()
    if title or address:
        return f"maps:{title}|{address}"

    return ""


async def _maps_search_keyword(
    keyword: str,
    maps_tool: GoogleMapsSearchTool,
    semaphore: asyncio.Semaphore,
    *,
    gl: str = "",
    hl: str = "",
) -> dict:
    """Search Google Maps for a keyword and return normalized rows."""
    async with semaphore:
        try:
            logger.info("[GoogleMaps] query=%r gl=%s hl=%s", keyword, gl or "(none)", hl or "(none)")
            places = await maps_tool.search(keyword, gl=gl, hl=hl)
            results = []
            for place in places:
                maps_data = {
                    "title": place.get("title", ""),
                    "address": place.get("address", ""),
                    "type": place.get("type", ""),
                    "types": place.get("types", []),
                    "website": place.get("website", ""),
                    "phone_number": place.get("phone_number", ""),
                    "phoneNumber": place.get("phone_number", ""),
                    "description": place.get("description", ""),
                    "email": place.get("email", ""),
                    "rating": place.get("rating", 0),
                    "rating_count": place.get("rating_count", 0),
                    "latitude": place.get("latitude", 0),
                    "longitude": place.get("longitude", 0),
                    "cid": place.get("cid", ""),
                    "place_id": place.get("place_id", ""),
                }
                results.append({
                    "title": place.get("title", ""),
                    "link": place.get("website", ""),
                    "snippet": _build_maps_snippet(place),
                    "position": 0,
                    "source": "google_maps",
                    "maps_data": maps_data,
                })

            logger.info("[GoogleMaps] query=%r → %d places", keyword, len(results))
            return {
                "keyword": keyword,
                "results": results,
                "result_count": len(results),
                "source": "google_maps",
                "error": None,
            }
        except Exception as e:
            logger.warning("[GoogleMaps] FAILED query=%r: %s", keyword, e)
            return {
                "keyword": keyword,
                "results": [],
                "result_count": 0,
                "source": "google_maps",
                "error": str(e),
            }

async def _tavily_search_keyword(
    keyword: str,
    tavily_tool,
    semaphore: asyncio.Semaphore,
    *,
    gl: str = "",
    hl: str = "",
) -> dict:
    """Tavily web search for one keyword, normalized to the maps result shape."""
    async with semaphore:
        try:
            raw = await tavily_tool.search(keyword, num=10, gl=gl, hl=hl)
            results = []
            for item in raw:
                link = str(item.get("link") or item.get("url") or "").strip()
                results.append({
                    "title": item.get("title", "") or "",
                    "link": link,
                    "url": link,
                    "snippet": item.get("snippet", "") or item.get("content", "") or "",
                    "source": "tavily_web",
                })
            logger.info("[TavilyWeb] query=%r → %d results", keyword, len(results))
            return {
                "keyword": keyword,
                "results": results,
                "result_count": len(results),
                "source": "tavily_web",
                "error": None,
            }
        except Exception as e:
            logger.warning("[TavilyWeb] FAILED query=%r: %s", keyword, e)
            return {
                "keyword": keyword,
                "results": [],
                "result_count": 0,
                "source": "tavily_web",
                "error": str(e),
            }


async def _web_channel_search(
    keyword: str,
    tool,
    source: str,
    semaphore: asyncio.Semaphore,
    gl: str = "",
    hl: str = "",
) -> dict:
    """Generic web-search channel: normalized to {title, link, snippet, position}."""
    async with semaphore:
        try:
            results = await tool.search(keyword, num=10, gl=gl, hl=hl)
            results = [
                {
                    "title": r.get("title", ""),
                    "link": r.get("link") or r.get("url", ""),
                    "snippet": r.get("snippet", ""),
                    "source": source,
                }
                for r in results
            ]
            logger.info("[%s] query=%r -> %d results", source, keyword, len(results))
            return {
                "keyword": keyword,
                "results": results,
                "result_count": len(results),
                "source": source,
                "error": None,
            }
        except Exception as e:
            logger.warning("[%s] FAILED query=%r: %s", source, keyword, e)
            return {
                "keyword": keyword,
                "results": [],
                "result_count": 0,
                "source": source,
                "error": str(e),
            }


# ── free discovery channel (customs / B2B dirs / exhibitors / yellow pages) ──

async def _free_discovery_search_keyword(
    keyword: str,
    tool,
    semaphore: asyncio.Semaphore,
    *,
    country: str = "",
    settings=None,
) -> dict:
    """Run the free-source discovery stack for one keyword.

    Returns rows in the standard search-result shape ({title, link, snippet,
    position}) so the downstream lead-extraction / ICP-scoring / CRM path is
    unchanged. The link is the company's own website when one was found.
    """
    async with semaphore:
        try:
            from tools.free_discovery import cities_for_country

            cities = cities_for_country(country)
            results = await tool.discover(
                keyword,
                country=country,
                cities=cities,
                limit=int(getattr(settings, "free_discovery_limit", 25) or 25),
            )
            logger.info(
                "[FreeDiscovery] query=%r country=%s -> %d candidates",
                keyword, country or "(any)", len(results),
            )
            return {
                "keyword": keyword,
                "results": results,
                "result_count": len(results),
                "source": "free_discovery",
                "error": None,
            }
        except Exception as e:
            logger.warning("[FreeDiscovery] FAILED query=%r: %s", keyword, e)
            return {
                "keyword": keyword,
                "results": [],
                "result_count": 0,
                "source": "free_discovery",
                "error": str(e),
            }


# ── treg people channel (decision-maker direct harvest) ──────────────────────

def _treg_enabled(settings) -> bool:
    """True when a real (string, non-empty) TREG_API_KEY is configured.

    The isinstance check matters: unit tests patch get_settings with MagicMock,
    whose attributes are always truthy — a MagicMock key must NOT fire paid calls.
    """
    return isinstance(getattr(settings, "treg_api_key", ""), str) and bool(settings.treg_api_key)


def _domain_of(person: dict) -> str:
    domain = str(person.get("company_domain") or "").strip().lower()
    if domain:
        return domain.split("/")[0]
    email = str(person.get("email") or "")
    return email.split("@")[1].lower() if "@" in email else ""


def _lead_domains_and_emails(leads: list[dict]) -> tuple[set[str], set[str]]:
    domains: set[str] = set()
    emails: set[str] = set()
    for lead in leads:
        site = str(lead.get("website") or lead.get("website_url") or "").lower()
        if "://" in site:
            site = site.split("://", 1)[1]
        site = site.split("/")[0].removeprefix("www.")
        if site:
            domains.add(site)
        for e in lead.get("emails", []) or []:
            emails.add(str(e).lower())
        for dm in lead.get("decision_makers", []) or []:
            if isinstance(dm, dict) and dm.get("email"):
                emails.add(str(dm["email"]).lower())
    return domains, emails


def _person_to_lead(
    person: dict,
    *,
    keyword: str,
    served_by: str,
    country: str,
) -> dict | None:
    """Map a normalized treg person row onto the pipeline lead contract."""
    name = person.get("name") or ""
    email = person.get("email") or ""
    if not name and not email:
        return None
    domain = _domain_of(person)
    company = person.get("company") or (domain.split(".")[0].capitalize() if domain else "")
    linkedin = person.get("linkedin") or ""
    website = f"https://{domain}" if domain else ""
    source_url = linkedin or website
    lead = {
        "company_name": company or name,
        "website": website,
        "industry": "",
        "description": (
            f"Decision maker found via treg people search ({served_by}) for keyword {keyword!r}."
        ),
        "contact_person": name,
        "country_code": (person.get("country") or country or "").upper()[:2],
        "address": person.get("location") or "",
        "emails": [email] if email else [],
        "phone_numbers": [],
        "social_media": {"linkedin": linkedin} if linkedin else {},
        "match_score": 0.5,  # unknown ICP fit — the evaluate node re-scores against the hunt profile
        "fit_score": 0.0,
        "contactability_score": 0.7 if email else 0.3,
        "priority_tier": "high" if email else "medium",
        "decision_makers": [{
            "name": name,
            "title": person.get("title") or "",
            "email": email,
            "linkedin": linkedin,
            "source_url": source_url,
        }],
        "customs_data": "",
        "evidence": [{
            "claim": (
                f"{person.get('title') or 'Contact'} at {company or domain}"
                f" — via treg people search ({served_by or 'treg'})"
            ),
            "source_url": source_url,
        }],
        "source_channel": "treg_people",
        "source_keyword": keyword,
    }
    if person.get("_email_status"):
        lead["decision_makers"][0]["email_status"] = person["_email_status"]
    return lead


async def _treg_people_search_keyword(
    keyword: str,
    people_tool,
    semaphore: asyncio.Semaphore,
    *,
    country: str = "",
) -> dict:
    """treg people search for one keyword; verifies found emails (treg routed
    verify) and drops hard-invalid addresses before the rows become leads."""
    async with semaphore:
        try:
            out = await people_tool.search(q=keyword, country=country)
        except Exception as e:
            logger.warning("[TregPeople] FAILED query=%r: %s", keyword, e)
            return {
                "keyword": keyword,
                "source": "treg_people",
                "people": [],
                "result_count": 0,
                "error": str(e),
            }

        people = out.get("people", [])
        # Verify emails so only deliverable ones enter the leads (non-strict:
        # catch-all/unknown kept, invalid dropped).
        emails = [p.get("email") for p in people if p.get("email")]
        statuses: dict[str, str] = {}
        if emails:
            try:
                from tools.email_verifier import EmailVerifierTool

                verifier = EmailVerifierTool()
                verified = await verifier.verify_batch(emails)
                statuses = {
                    r["email"]: str(r.get("verification_status") or ("deliverable" if r.get("is_deliverable") else "invalid"))
                    for r in verified
                }
            except Exception as e:
                logger.warning("[TregPeople] email verification unavailable: %s", e)

        kept = []
        for p in people:
            if not p.get("email"):
                kept.append(p)  # no email — still a contact signal
                continue
            status = statuses.get(p["email"])
            if status is None:
                kept.append(p)
            elif status != "invalid":
                p["_email_status"] = status
                kept.append(p)
            else:
                logger.debug("[TregPeople] dropped invalid email for %s (%s)", p.get("name"), p["email"])

        logger.info(
            "[TregPeople] query=%r -> %d people (%d after email check, served by %s)",
            keyword, len(people), len(kept), out.get("served_by") or "?",
        )
        return {
            "keyword": keyword,
            "source": "treg_people",
            "people": kept,
            "served_by": out.get("served_by") or "",
            "result_count": len(kept),
            "error": None,
        }


async def search_node(state: HuntState) -> dict:
    """LangGraph node: Google Maps-only search for all round keywords."""
    settings = get_settings()
    keywords = state.get("keywords", [])
    target_regions = state.get("target_regions", [])

    logger.info("[SearchAgent] Starting — %d keywords, regions=%s", len(keywords), target_regions)

    if not keywords:
        logger.info("[SearchAgent] No keywords to search, skipping")
        return {"current_stage": "search"}

    geo = _resolve_geo_params(target_regions)
    gl = geo.get("gl", "")
    hl = geo.get("hl", "")
    if geo:
        logger.info("[SearchAgent] Resolved regions %s → gl=%s, hl=%s", target_regions, gl, hl)
    else:
        logger.info("[SearchAgent] No geo params resolved from regions=%s, searching globally", target_regions)

    semaphore = asyncio.Semaphore(settings.search_concurrency)
    maps_tool = GoogleMapsSearchTool(settings)

    # ── WORKBUDDY PATCH (multi-channel search v2) ───────────────────
    # 通道由环境变量 SEARCH_CHANNELS 控制（start_backend.sh 导出），默认全开：
    #   brave | exa | firecrawl | tavily | maps | youcom | treg | free
    # key 为空的通道自动跳过；exa/firecrawl 支持逗号分隔多账号 key 轮询。
    # treg = routed web search（treg.web.search，20+ 供应商自动降级）。
    #
    # treg_people 已停用（2026-11-29）：它只调 treg.people.search
    # （$0.007/次，占 treg 账单 62%），产出的记录没有邮箱/网站，无法进 CRM。
    # 邮箱验证走 treg.people.email.verify（由 lead_extract_agent 调用），
    # 与本通道无关，不受影响。
    channels = [c.strip().lower() for c in os.environ.get(
        "SEARCH_CHANNELS", "brave,exa,firecrawl,tavily,maps,youcom,treg,free").split(",") if c.strip()]
    if not channels:
        channels = ["tavily", "maps"]

    search_tasks = []

    def _add_web_channel(source: str, tool) -> None:
        search_tasks.extend(
            _web_channel_search(kw, tool, source, semaphore, gl=gl, hl=hl)
            for kw in keywords
        )

    if "brave" in channels:
        if settings.brave_api_key:
            try:
                from tools.brave_search import BraveSearchTool
                _add_web_channel("brave_web", BraveSearchTool(settings=settings))
            except Exception as e:
                logger.warning("[SearchAgent] Brave unavailable: %s", e)
        else:
            logger.info("[SearchAgent] channel 'brave' skipped - BRAVE_API_KEY empty")

    if "exa" in channels:
        if settings.exa_api_key:
            try:
                from tools.exa_search import ExaSearchTool
                _add_web_channel("exa_web", ExaSearchTool(settings))
            except Exception as e:
                logger.warning("[SearchAgent] Exa unavailable: %s", e)
        else:
            logger.info("[SearchAgent] channel 'exa' skipped - EXA_API_KEY empty")

    if "firecrawl" in channels:
        if settings.firecrawl_api_key:
            try:
                from tools.firecrawl_search import FirecrawlSearchTool
                _add_web_channel("firecrawl_web", FirecrawlSearchTool(settings))
            except Exception as e:
                logger.warning("[SearchAgent] Firecrawl unavailable: %s", e)
        else:
            logger.info("[SearchAgent] channel 'firecrawl' skipped - FIRECRAWL_API_KEY empty")

    if "youcom" in channels:
        if settings.youcom_api_key:
            try:
                from tools.youcom_search import YouComSearchTool
                _add_web_channel("youcom_web", YouComSearchTool(settings))
            except Exception as e:
                logger.warning("[SearchAgent] You.com unavailable: %s", e)
        else:
            logger.info("[SearchAgent] channel 'youcom' skipped - YOUCOM_API_KEY empty")

    if "tavily" in channels:
        if settings.tavily_api_key:
            try:
                from tools.tavily_search import TavilySearchTool
                _add_web_channel("tavily_web", TavilySearchTool(settings))
            except Exception as e:
                logger.warning("[SearchAgent] Tavily unavailable: %s", e)
        else:
            logger.info("[SearchAgent] channel 'tavily' skipped - TAVILY_API_KEY empty")

    if "maps" in channels:
        if settings.serper_api_key:
            search_tasks.extend(
                _maps_search_keyword(kw, maps_tool, semaphore, gl=gl, hl=hl)
                for kw in keywords
            )
        else:
            logger.info("[SearchAgent] channel 'maps' skipped - SERPER_API_KEY empty")

    # Every treg-backed channel (web search, people search, the
    # free-discovery probes) spends from ONE hunt-wide budget. People
    # search alone is ~$0.007 a call, so without a shared ceiling a
    # single hunt could drain the account balance.
    treg_budget = None
    if _treg_enabled(settings):
        try:
            from tools.free_discovery import get_hunt_budget

            hunt_id = state.get("hunt_id", "") or ""
            treg_budget = get_hunt_budget(
                hunt_id,
                limit_usd=float(getattr(settings, "free_discovery_max_cost_per_hunt", 0.05)),
                email_limit_usd=float(getattr(settings, "free_discovery_email_max_cost", 0.03)),
            )
            logger.info(
                "[SearchAgent] treg budget: hunt=%s remaining=$%.4f (email pool $%.4f)",
                hunt_id[:8] or "(no-id)",
                treg_budget.remaining(),
                treg_budget.remaining("email"),
            )
        except Exception as e:
            logger.warning("[SearchAgent] treg budget unavailable: %s", e)

    if "treg" in channels:
        if _treg_enabled(settings):
            try:
                from tools.treg_web_search import TregWebSearchTool
                _add_web_channel("treg_web", TregWebSearchTool(settings, budget=treg_budget))
            except Exception as e:
                logger.warning("[SearchAgent] Treg web unavailable: %s", e)
        else:
            logger.info("[SearchAgent] channel 'treg' skipped - TREG_API_KEY empty")

    if "treg_people" in channels:
        if _treg_enabled(settings):
            try:
                from tools.treg_people_search import TregPeopleSearchTool
                people_tool = TregPeopleSearchTool(settings, budget=treg_budget)
                country = gl.upper()[:2] if gl else ""
                search_tasks.extend(
                    _treg_people_search_keyword(kw, people_tool, semaphore, country=country)
                    for kw in keywords
                )
            except Exception as e:
                logger.warning("[SearchAgent] Treg people unavailable: %s", e)
        else:
            logger.info("[SearchAgent] channel 'treg_people' skipped - TREG_API_KEY empty")

    # free_discovery — free public sources (customs/trade records, B2B
    # directories, exhibitor rosters, yellow pages, DDG search/maps).
    # Costs $0.000000–$0.000250 per call and never falls back to a paid
    # provider or to BetterContact (BC). One shared budget across all
    # keywords AND all rounds of the hunt, so a single hunt can never
    # overspend — the balance is only $0.34 and a 10-round hunt with a
    # per-round budget would blow straight through it.
    if "free" in channels:
        if _treg_enabled(settings) and getattr(settings, "free_discovery_enabled", False):
            try:
                from tools.free_discovery import get_hunt_budget, FreeDiscoveryTool

                hunt_id = state.get("hunt_id", "") or ""
                # Same ledger as the other treg channels — one ceiling for
                # the whole hunt, whichever channel spends it.
                free_budget = treg_budget or get_hunt_budget(
                    hunt_id,
                    limit_usd=float(getattr(settings, "free_discovery_max_cost_per_hunt", 0.05)),
                    email_limit_usd=float(getattr(settings, "free_discovery_email_max_cost", 0.03)),
                )
                logger.info(
                    "[SearchAgent] free discovery budget: hunt=%s remaining=$%.4f "
                    "(email pool $%.4f)",
                    hunt_id[:8] or "(no-id)",
                    free_budget.remaining(),
                    free_budget.remaining("email"),
                )
                free_tool = FreeDiscoveryTool(settings, budget=free_budget)
                free_country = gl.upper()[:2] if gl else ""
                for kw in keywords:
                    search_tasks.append(
                        _free_discovery_search_keyword(
                            kw, free_tool, semaphore,
                            country=free_country, settings=settings,
                        )
                    )
            except Exception as e:
                logger.warning("[SearchAgent] free discovery unavailable: %s", e)
        else:
            logger.info("[SearchAgent] channel 'free' skipped - TREG_API_KEY empty or disabled")

    logger.info(
        "[SearchAgent] Tool routing: regions=%s -> channels=%s",
        target_regions,
        channels,
    )
    logger.info("[SearchAgent] Launching %d search tasks (concurrency=%d)", len(search_tasks), settings.search_concurrency)
    # ── END WORKBUDDY PATCH ─────────────────────────────────────────

    raw_results = []
    for future in asyncio.as_completed(search_tasks):
        try:
            raw_results.append(await future)
        except Exception as e:
            logger.error("[SearchAgent] Task failed: %s", e)

    # ── treg web fallback: keywords where every local web channel came up dry ──
    # Zero extra spend while the usual channels are healthy; rescues a round
    # when tavily/brave/exa/... are quota-dead or unkeyed.
    if _treg_enabled(settings) and settings.treg_web_search_fallback:
        kw_totals: dict[str, int] = {}
        for r in raw_results:
            if "results" in r:  # web-shaped channel dicts only
                kw_totals[r["keyword"]] = kw_totals.get(r["keyword"], 0) + int(r.get("result_count") or 0)
        empty_keywords = [kw for kw in keywords if kw_totals.get(kw, 0) == 0][:10]  # cap spend/round
        if empty_keywords:
            logger.info("[SearchAgent] treg web fallback for %d empty keywords: %s", len(empty_keywords), empty_keywords)
            try:
                from tools.treg_web_search import TregWebSearchTool

                treg_web = TregWebSearchTool(settings)
                fallback_tasks = [
                    _web_channel_search(kw, treg_web, "treg_web_fallback", semaphore, gl=gl, hl=hl)
                    for kw in empty_keywords
                ]
                for future in asyncio.as_completed(fallback_tasks):
                    try:
                        raw_results.append(await future)
                    except Exception as e:
                        logger.error("[SearchAgent] treg fallback task failed: %s", e)
            except Exception as e:
                logger.warning("[SearchAgent] treg web fallback unavailable: %s", e)

    all_results = state.get("search_results", [])
    keyword_stats: dict[str, Any] = dict(state.get("keyword_search_stats", {}))

    # seen_urls now stores generic dedupe identities (URL or Maps place key).
    state_seen = state.get("seen_urls") or []
    seen_keys: set[str] = set(state_seen)
    if not seen_keys:
        for r in all_results:
            key = _result_identity_key(r)
            if key:
                seen_keys.add(key)

    initial_new_results = []
    existing_leads = list(state.get("leads", []))
    lead_domains, lead_emails = _lead_domains_and_emails(existing_leads)
    country_hint = gl.upper()[:2] if gl else ""
    new_people_leads = 0

    def _find_lead_by_domain(domain: str) -> dict | None:
        for l in existing_leads:
            site = str(l.get("website") or l.get("website_url") or "").lower()
            if "://" in site:
                site = site.split("://", 1)[1]
            if site.split("/")[0].removeprefix("www.") == domain:
                return l
        return None

    for r in raw_results:
        base_kw = r["keyword"]
        if base_kw not in keyword_stats:
            keyword_stats[base_kw] = {"result_count": 0, "leads_found": 0}

        if "people" in r:  # treg people channel — decision makers become/merge into leads
            for person in r.get("people", []):
                lead = _person_to_lead(
                    person, keyword=base_kw, served_by=r.get("served_by", ""), country=country_hint
                )
                if not lead:
                    continue
                domain = _domain_of(person)
                email = str(person.get("email") or "").lower()
                dm = lead["decision_makers"][0]

                existing = _find_lead_by_domain(domain) if domain else None
                if existing is not None:
                    # Same company already a lead — merge the decision maker in.
                    existing_dms = existing.setdefault("decision_makers", [])
                    already = any(
                        isinstance(d, dict) and (
                            (email and str(d.get("email", "")).lower() == email)
                            or (not email and str(d.get("name", "")).lower() == str(dm["name"]).lower())
                        )
                        for d in existing_dms
                    )
                    if not already:
                        existing_dms.append(dm)
                        if email:
                            emails_list = existing.setdefault("emails", [])
                            if email not in [str(e).lower() for e in emails_list]:
                                emails_list.append(email)
                            existing["contactability_score"] = max(
                                float(existing.get("contactability_score") or 0), 0.7
                            )
                            existing["priority_tier"] = "high"
                    keyword_stats[base_kw]["leads_found"] = keyword_stats[base_kw].get("leads_found", 0) + 1
                    continue

                if domain and domain in lead_domains:
                    continue
                if email and email in lead_emails:
                    continue
                if domain:
                    lead_domains.add(domain)
                if email:
                    lead_emails.add(email)
                existing_leads.append(lead)
                new_people_leads += 1
                keyword_stats[base_kw]["leads_found"] = keyword_stats[base_kw].get("leads_found", 0) + 1
            continue

        for item in r["results"]:
            item["source_keyword"] = base_kw
            item_key = _result_identity_key(item)
            if not item_key or item_key in seen_keys:
                continue
            seen_keys.add(item_key)
            initial_new_results.append(item)
            keyword_stats[base_kw]["result_count"] = keyword_stats[base_kw].get("result_count", 0) + 1

    hunt_id = state.get("hunt_id", "")
    if hunt_id:
        try:
            from observability.cost_tracker import get_tracker

            tracker = get_tracker(hunt_id)
            for r in raw_results:
                tracker.record_search_call(provider=r.get("source", "google_maps"), result_count=r.get("result_count", 0))
        except Exception:
            pass

    try:
        await maps_tool.close()
    except Exception as e:
        logger.warning("[SearchAgent] Error closing tools: %s", e)

    logger.info(
        "[SearchAgent] Completed — %d new results, %d people-leads (total results: %d, total leads: %d)",
        len(initial_new_results),
        new_people_leads,
        len(all_results) + len(initial_new_results),
        len(existing_leads),
    )

    return {
        "search_results": all_results + initial_new_results,
        "seen_urls": list(seen_keys),
        "matched_platforms": [],
        "keyword_search_stats": keyword_stats,
        "leads": existing_leads,
        "current_stage": "search",
    }
