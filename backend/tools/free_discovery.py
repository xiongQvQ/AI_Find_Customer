"""Free-source lead discovery for the QiFlow B2B pipeline.

Why this module exists
----------------------
The production pipeline used to run on BetterContact (BC), a paid discovery
provider. The user is not funding BC, so discovery has to come from free or
near-free public sources instead. This module is that replacement.

Design rules (all verified against the live TREG router, not guessed):

1. **Free first, cheapest first.** Every source below is priced in USD per
   call. The discovery order goes from $0.000000 to $0.000250. There is no
   step that can silently escalate to a paid provider.
2. **Hard budget ceiling.** A hunt can never spend more than
   ``free_discovery_max_cost_per_hunt``. Each routed call also carries an
   ``X-Treg-Route-Max-Cost`` header, so the router itself refuses any route
   whose *estimate* exceeds the cap — the cap is enforced server-side too.
3. **No paid fallback, ever.** If the free sources come up dry the result is
   an empty list. It never falls back to BC or any other paid provider.
4. **Keyword semantics matter.** The product is an *electrolysis foot bath*
   that turns the water brown — the device is sold as an "ionic cleanse",
   "ion cleanse", "detox foot spa" or "foot detox machine". A generic
   "foot spa" pulls in massage parlours and podiatry clinics. The keyword
   tables below encode the device vocabulary, not the spa-service vocabulary.

Measured cost table (2026-11-27, live)
--------------------------------------
============================================  ========  ==========================
endpoint                                     USD/call  role
============================================  ========  ==========================
tomba.companies.search.reveal                0.000178  structured company search
hunter.x.domain-finder                       0.000000  company name -> domain
tomba.companies.emails.count                 0.000000  free e-mail triage
companyenrich.companies.autocomplete         0.000000  company name -> domain
litescrape.duckduckgo.serp.organic           0.000150  free web search
litescrape.google.serp.maps                  0.000150  local business / yellow pages
crawl4ai.web.scrape                          0.000250  fetch a page as markdown
tomba.companies.emails.list                  0.008900  real e-mail addresses
============================================  ========  ==========================

Dead ends that were measured and removed (do not re-add):
  * ``treg.companies.search`` with ``q=``  -> router "miss", 0 rows.
  * ``litescrape.yelp.business.search``     -> HTTP 503, always.
  * ``litescrape.duckduckgo.maps.search``   -> ignores lat/lon, returns random
                                              places on Earth.
  * ``hunter.x.discover-companies``         -> returns Sysco/Shell/Kroger,
                                              far too broad for this niche.
  * ``hunter.companies.emails``             -> real cost $0.0245, refused by cap.
  * ``bravesearch.places.search``           -> HTTP 402, needs a paid plan.
"""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass, field
from typing import Any, Optional

from config.settings import Settings, get_settings

# ── vocabularies ───────────────────────────────────────────────────────────

# Device vocabulary. These are the words a manufacturer/importer actually
# uses for the brown-water electrolysis foot bath. Deliberately NO bare
# "foot spa" / "foot bath" alone — that is spa-service and furniture noise.
#
# These are the *default* matrix for the foot-bath product. They are NOT
# hardcoded behaviour: every one of them can be replaced at hunt time by
# passing ``product_keywords`` to the hunt API, and the free-discovery
# layer derives its query fragments from whatever keyword it is given.
DEVICE_KEYWORDS: list[str] = [
    "ionic cleanse foot bath",
    "ion cleanse machine",
    "detox foot spa machine",
    "foot detox machine",
    "ionic foot bath machine",
    "electrolysis foot bath",
    "detox footspa",
]

# Short fragments for the structured company-search filters. These match a
# company's own *description* text, so they must be the device words.
# Used only as a fallback when the hunt keyword yields no usable fragment.
COMPANY_SEARCH_FRAGMENTS: list[str] = [
    "foot detox",
    "ionic cleanse",
    "ion cleanse",
    "ionic detox",
    "detox foot spa",
    "foot cleanse",
    "aqua chi",
    "ionic foot bath",
]

# Generic product words — the "foot", "bath", "machine" part of a product
# phrase. These carry no identity on their own: a shower sponge brand
# selling "bath exfoliate cleanse" products and a psychic reading shop
# with "ionic foot spa" in its text both hit generic words. A candidate
# must name a *specific* word (ionic, cleanse, detox, inverter…) to count.
# Generic product words split into two tiers.
#
# DEVICE_CONTEXT_WORDS name a physical thing — a body part or a device.
# They are what anchors a company to the *product* rather than to the
# product's *marketing*. "foot", "bath" and "machine" qualify; "cleanse",
# "therapy" and "wellness" do not.
#
# This distinction is the difference between a device maker and a juice
# cleanse brand: both say "cleanse" and "detox", but only the maker says
# "foot" or "bath" or "machine".
DEVICE_CONTEXT_WORDS: tuple[str, ...] = (
    "foot", "feet", "bath", "bathtub", "spa", "water", "machine", "device",
    "unit", "system", "kit", "equipment", "appliance", "generator", "model",
    "product", "products", "body", "hand", "pad", "pods", "sleeve", "array",
)

# Marketing adjectives — they describe a benefit, not a thing. They can
# contribute to the *product identity* half of the test but never anchor a
# company to the product on their own.
WEAK_MARKETING_WORDS: tuple[str, ...] = (
    "cleanse", "cleaning", "therapy", "wellness", "health", "electric",
    "electricity", "power",
)

# Generic product words — neither identity nor strong context.
GENERIC_PRODUCT_WORDS: tuple[str, ...] = DEVICE_CONTEXT_WORDS + WEAK_MARKETING_WORDS

# Product words that are specific enough to identify the product on their
# own. "detox" and "cleanse" are what separate an electrolysis foot bath
# from a foot spa — a sponge brand selling "bath exfoliate & cleanse"
# products must not qualify on the word "cleanse" alone.
#
# The list is product-agnostic in structure: for any hunt keyword, the
# specific words are the ones that are NOT generic body/scenario words.
SPECIFIC_PRODUCT_WORDS: tuple[str, ...] = (
    "ionic", "ion", "electrolysis", "electrolyte", "detox", "aqua",
    "cleansing", "alkaline", "mineral", "electrode", "conductivity",
)

# A *strong* identity word names the technology itself. Two different
# strong words in one company's text is product evidence on its own,
# even without the body word ("ionic detox products" names the device
# family; "herbal detox cleanse" is a supplement brand).
#
# "cleansing" and "alkaline" are deliberately absent — "alkaline diet" and
# "body cleansing" are marketing, not the technology.
STRONG_IDENTITY_WORDS: tuple[str, ...] = (
    "ionic", "electrolysis", "electrolyte", "electrode", "conductivity",
    "detox",
)

# Words that mean the same product family. A hunt for "ionic cleanse" must
# still match a company that only writes "detox footbath", and vice versa
# — these are the trade names for the same device.
PRODUCT_SYNONYMS: tuple[str, ...] = (
    "ionic", "ion", "electrolysis", "electrolyte", "detox",
    "cleansing", "alkaline", "aqua",
)

# Words that are commonly part of a *device* noun-phrase. Used to split a
# hunt keyword into the "product" part (what is sold) and the "modifier"
# part (what kind of buyer). Product-agnostic — no product is hardcoded.
DEVICE_NOUN_WORDS: tuple[str, ...] = (
    "machine", "device", "unit", "system", "kit", "equipment", "appliance",
    "generator", "model", "product", "products", "footbath", "footbath",
)

# Words that qualify a device as a *buyer-side* prospect. Product-agnostic:
# these are the roles we hunt, not the product.
BUYER_ROLE_WORDS: tuple[str, ...] = (
    "distribut", "wholesal", "importer", "import ", "supplier", "supply",
    "retailer", "reseller", "dealer", "merchant", "export", "trading",
    "manufactur", "oem", "odm", "bulk", "wholesale", "b2b",
)

# Service-business markers. A company that sells *treatments* is not a
# buyer of the machine or the electrode array — it is a competitor for the
# end user's money. These disqualify a candidate unless the company also
# shows an explicit buyer-role word (i.e. it sells devices, not services).
SERVICE_NOISE_WORDS: tuple[str, ...] = (
    "massage", "pedicure", "podiatr", "nail salon", "spa treatment",
    "therapist", "clinic", "yoga", "meditation", "psychic", "tarot",
    "astrolog", "hair removal", "electrolysis hair", "beauty salon",
    "nail bar", "barber", "hairdress",
    "treatment", "session", "reading", "readings", "classes", "class",
    "day spa", "spa company", "spa center", "spa centre", "med spa",
    "holistic center", "holistic centre", "wellness center", "wellness centre",
    "reflexology", "reiki", "chiropractic", "retreat", "services",
    "sauna", "facial", "manicure", "waxing",
    "medical spa", "iv therapy", "hangover recovery", "physiotherapy",
    "physio", "podiatry", "lymphoedema", "lymphedema", "occupational therapy",
    "dental", "physician", "veterinary",
)

# Words that mark a company as *selling the device* (still valid targets:
# they buy electrode arrays and rebrand).
DEVICE_ROLE_WORDS: tuple[str, ...] = (
    "foot detox", "ionic cleanse", "ion cleanse", "ionic detox", "detox foot",
    "foot cleanse", "aqua chi", "ionic foot bath", "electrolysis foot",
    "foot bath machine", "foot spa machine", "ion cleansing", "ionic machine",
)

# Noise: these businesses sell the *service*, not the device, and are not
# plausible buyers of electrode arrays or machines. A spa parlour, a
# pedicure shop or a hair-removal studio must never become a lead.
# (Defined once, above, together with BUYER_ROLE_WORDS.)

# Marketplace / aggregator hosts — these are product listings, not companies
# that would buy wholesale.
_MARKETPLACE_HOSTS = (
    "amazon.", "ebay.", "walmart.", "alibaba.", "aliexpress.", "etsy.",
    "shopify.", "pinterest.", "reddit.com", "quora.com", "youtube.com",
    "facebook.com", "instagram.com", "linkedin.com", "twitter.com",
    "tiktok.com", "medium.com", "blog.", "wikipedia.", "indeed.com",
    "glassdoor.", "yelp.com", "yellowpages.", "mapquest.", "tripadvisor.",
)

# Domains we never accept as a company website (platform/CDN/noise).
_JUNK_DOMAINS = {
    "w3.org", "schema.org", "sentry.io", "googleapis.com", "gstatic.com",
    "google.com", "googleusercontent.com", "cloudflare.com", "jsdelivr.net",
    "unpkg.com", "bootstrapcdn.com", "jquery.com", "adobe.com",
    "gravatar.com", "wordpress.org", "blogger.com", "example.com",
    "example.org", "example.net", "localhost", "amazon.com", "ebay.com",
    "alibaba.com", "aliexpress.com", "walmart.com", "shopify.com",
    "stripe.com", "paypal.com", "yelp.com", "yellowpages.com",
    "facebook.com", "instagram.com", "twitter.com", "linkedin.com",
    "pinterest.com", "youtube.com", "tiktok.com", "reddit.com",
    "quora.com", "medium.com", "wikipedia.org", "goo.gl", "bit.ly",
    "cdn.", "static.", "assets.", "images.", "img.", "fonts.",
}

# Generic mailbox local-parts we accept as a valid company contact.
_GENERIC_MAILBOXES = {
    "info", "contact", "sales", "hello", "hi", "enquiries", "enquiry",
    "office", "admin", "support", "mail", "email", "service", "services",
    "export", "exporting", "import", "importing", "purchase", "purchasing",
    "sales@", "buy", "order", "orders", "wholesale", "general", "team",
    "business", "b2b", "book", "booking", "inquiry", "inquiries",
}

_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")

# Volza product slugs, ordered most-specific first. These were measured:
#   ion-cleanse        37 buyers / 10 countries
#   foot-detox-machine 34 / 10      detox-foot-bath  26 / 10
#   ionic-foot-bath    17 /  5      foot-bath-machine 84 / 21
# The generic "foot-bath" slug (2,426 buyers) is deliberately excluded — it is
# dominated by towels, furniture and massage tables.
_VOLZA_SLUGS: dict[str, list[str]] = {
    "ionic cleanse": ["ion-cleanse", "ionic-foot-bath", "foot-bath-machine"],
    "ion cleanse": ["ion-cleanse", "ionic-foot-bath", "foot-bath-machine"],
    "ionic foot bath": ["ionic-foot-bath", "ion-cleanse", "foot-bath-machine"],
    "ionic foot bath machine": ["ionic-foot-bath", "foot-bath-machine", "ion-cleanse"],
    "detox footspa": ["detox-foot-bath", "foot-detox-machine", "foot-bath-machine"],
    "detox foot spa": ["detox-foot-bath", "foot-detox-machine", "foot-bath-machine"],
    "detox foot bath": ["detox-foot-bath", "foot-detox-machine", "foot-bath-machine"],
    "foot detox": ["foot-detox-machine", "detox-foot-bath", "foot-bath-machine"],
    "foot detox machine": ["foot-detox-machine", "detox-foot-bath", "foot-bath-machine"],
    "foot cleanse": ["foot-detox-machine", "detox-foot-bath", "foot-bath-machine"],
    "electrolysis foot bath": ["ionic-foot-bath", "foot-bath-machine", "ion-cleanse"],
    "foot bath machine": ["foot-bath-machine", "foot-detox-machine"],
    "aqua chi": ["foot-detox-machine", "foot-bath-machine", "detox-foot-bath"],
}

# Google Maps / yellow-pages category terms that carry device sellers. These
# are *category* words, not device words — Maps indexes business categories.
_LOCAL_CATEGORY_TERMS = [
    "Spa Equipment",
    "Massage Equipment Supplier",
    "Beauty Equipment",
    "Pool And Spa Supply",
    "Medical Equipment Supplier",
]

# B2B directory hosts worth parsing for buyer-side companies.
_B2B_DOMAINS = (
    "kompass.com", "thomasnet.com", "europages.co.uk", "europages.com",
    "made-in-china.com", "indiamart.com", "globalsources.com", "tradeindia.com",
    "52wmb.com", "importyeti.com", "volza.com", "tradeatlas.com",
)

# Hosts that carry trade-show exhibitor rosters.
_EXHIBITOR_HINTS = ("exhibitor", "exhibitors", "aussteller", "liste-exposants")

# City seeds for the local-business (maps / yellow-pages) source.
_CITIES_BY_COUNTRY: dict[str, list[str]] = {
    "US": ["Miami, FL", "Los Angeles, CA", "Chicago, IL"],
    "GB": ["London", "Manchester", "Birmingham"],
    "AU": ["Sydney", "Melbourne", "Brisbane"],
    "CA": ["Toronto, ON", "Vancouver, BC", "Montreal, QC"],
    "DE": ["Düsseldorf", "Berlin", "Hamburg"],
    "FR": ["Paris", "Lyon", "Marseille"],
    "NL": ["Amsterdam", "Rotterdam", "Utrecht"],
    "IT": ["Milan", "Rome", "Bologna"],
    "ES": ["Madrid", "Barcelona", "Valencia"],
    "PL": ["Warsaw", "Poznan", "Gdansk"],
    "IN": ["Mumbai", "Delhi", "Chennai"],
    "MX": ["Mexico City", "Monterrey", "Guadalajara"],
}


def cities_for_country(country: str, limit: int = 3) -> list[str]:
    """City seeds for the local-business source."""
    if not country:
        return []
    return list(_CITIES_BY_COUNTRY.get(country.upper()[:2], []))[:limit]


# ── pure helpers ───────────────────────────────────────────────────────────

def _normalize_domain(value: str) -> str:
    """Extract a bare hostname from a URL, host, or e-mail domain."""
    if not value:
        return ""
    text = str(value).strip().lower()
    text = re.sub(r"^[a-z0-9+.\-]+://", "", text)
    text = text.split("/")[0].split("?")[0].split("#")[0]
    text = text.split("@")[-1]
    text = text.split(":")[0]
    if text.startswith("www."):
        text = text[4:]
    return text.strip(".")


def _is_junk_domain(domain: str) -> bool:
    """True when a domain is a platform/CDN/noise host, not a company."""
    if not domain:
        return True
    if domain in _JUNK_DOMAINS:
        return True
    for bad in _JUNK_DOMAINS:
        if bad.endswith(".") and domain.startswith(bad):
            return True
        if domain.endswith("." + bad):
            return True
    if "." not in domain:
        return True
    if domain.endswith(".local") or domain.endswith(".internal"):
        return True
    return False


def _website_for(domain: str) -> str:
    return f"https://{domain}" if domain else ""


def _slugify(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")


def _volza_slugs_for(keyword: str, limit: int = 3) -> list[str]:
    """Map a hunt keyword onto Volza product slugs, best match first.

    Volza URLs are keyed by product slug (``/p/ion-cleanse/buyers-directory/``),
    so the hunt keyword has to be translated into one. Two mechanisms:

    1. A known-slug table for the products we have measured. It is scored by
       token overlap, so the hunt keyword may be phrased any way.
    2. A generic fallback: slugify the product phrase straight out of the
       keyword. This is what makes the source work for *any* product the
       user asks for — no code change, no table entry.

    The noisy generic ``foot-bath`` slug is never in the table and never
    returned — it is dominated by towels and massage furniture.
    """
    kw = (keyword or "").lower().strip()
    if not kw:
        return []

    # 1. Measured slugs for known products.
    exact = _VOLZA_SLUGS.get(kw)
    if exact:
        return list(exact)

    kw_tokens = {t for t in re.split(r"[^a-z0-9]+", kw) if len(t) > 2}
    scored: list[tuple[int, list[str]]] = []
    for phrase, slugs in _VOLZA_SLUGS.items():
        phrase_tokens = {t for t in re.split(r"[^a-z0-9]+", phrase) if len(t) > 2}
        if not phrase_tokens:
            continue
        overlap = len(kw_tokens & phrase_tokens)
        if overlap:
            scored.append((overlap, slugs))
    scored.sort(key=lambda x: -x[0])

    out: list[str] = []
    for _, slugs in scored:
        for slug in slugs:
            if slug not in out:
                out.append(slug)
            if len(out) >= limit:
                return out

    # 2. Generic fallback — slugify the product phrase from the keyword.
    if out:
        return out
    for phrase in _keyword_phrases(kw):
        slug = _slugify(phrase)
        if slug and slug not in out:
            out.append(slug)
        if len(out) >= limit:
            break
    if not out:
        out.append(_slugify(kw))
    return out


def _extract_emails(text: str, domain: str) -> list[str]:
    """Pull company e-mail addresses out of text, preferring generic boxes."""
    if not text:
        return []
    base = _normalize_domain(domain)
    found: list[str] = []
    for match in _EMAIL_RE.findall(text):
        addr = match.lower().strip(".")
        if not addr or addr in found:
            continue
        mail_domain = _normalize_domain(addr.split("@")[-1])
        if not mail_domain or _is_junk_domain(mail_domain):
            continue
        if base and not (mail_domain == base or mail_domain.endswith("." + base)):
            continue
        found.append(addr)
    generic = [a for a in found if a.split("@")[0] in _GENERIC_MAILBOXES]
    personal = [a for a in found if a not in generic]
    return generic + personal


def _headline(text: str, limit: int = 220) -> str:
    text = re.sub(r"\s+", " ", (text or "").strip())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _tokens(text: str) -> set[str]:
    """Split text into lowercase alphanumeric tokens."""
    if not text:
        return set()
    return {t for t in re.split(r"[^a-z0-9]+", text.lower()) if t}


# Suffixes that turn a generic product word into a compound that still
# names the product: "footbath" is a foot bath, "footspa" is a foot spa.
# "footprint" and "footwear" are NOT compounds of this kind, so they are
# deliberately absent.
_COMPOUND_SUFFIXES = frozenset({
    "bath", "baths", "spa", "spas", "care", "pad", "pads", "wrap", "wraps",
    "kit", "kits", "machine", "machines", "unit", "units", "device",
    "devices", "system", "systems", "cleanse", "cleansing", "massage",
    "therapy", "powder", "gel", "brush", "sock", "socks", "towel", "towels",
    "cream", "oil", "salt", "scrub", "soap", "brush", "soak", "soaks",
    "detox", "cleaner", "solution", "liquid", "fluid", "bathroom",
})

# Prefixes that turn a generic product word into a compound where the
# query word is the *tail*: "footbath" contains "bath". Only known
# product prefixes count, so "footwear" never matches "wear".
_COMPOUND_PREFIXES = frozenset({
    "foot", "feet", "hand", "ionic", "ion", "electrolysis", "detox",
    "cleansing", "aqua", "sun", "uv", "led", "laser", "steam", "air",
    "water", "salt", "body", "spa", "hydro", "electric",
})


def _word_in(text: str, word: str) -> bool:
    """Whole-word containment check, compound-aware.

    Substring matching is far too loose: "footprint" matched "foot" and
    "footwear" matched "foot", which is how a footwear brand and a
    psychic-reading shop ended up in the candidate list.

    This version accepts:
      * an exact token ("foot" in "the foot bath"),
      * a compound token where the query word is the prefix
        ("footbath" for "foot", "footspa" for "foot"),
      * a compound token where the query word is the suffix
        ("footbath" for "bath", "electrolytemachine" for "machine"),
      * a plural or progressive form ("inverters", "detoxing").

    It rejects unrelated words that merely start with the same letters
    ("footprint", "footwear").
    """
    if not text or not word:
        return False
    low = text.lower()
    if re.search(r"(?<![a-z0-9])" + re.escape(word) + r"(?![a-z0-9])", low):
        return True
    for token in _tokens(low):
        if token == word:
            return True
        if token.startswith(word):
            tail = token[len(word):]
            if tail in _COMPOUND_SUFFIXES or tail in {"s", "es", "ing"}:
                return True
        # The query word is the tail of the compound: "footbaths" ends
        # with "baths" (plural), which is the query word "bath" plus an
        # "s". Only known product prefixes count, so "footwear" never
        # matches "wear".
        if token.endswith(word):
            head = token[: -len(word)]
        elif token.endswith(word + "s"):
            head = token[: -len(word) - 1]
        else:
            continue
        if head in _COMPOUND_PREFIXES:
            return True
        if head and head in _COMPOUND_SUFFIXES:
            return True
    return False


def _spec_word_in(text: str, word: str) -> bool:
    """Match a *specific* product word, allowing a short stem.

    A hunt keyword of "ionic cleanse" must match a company that writes
    "Ion Cleanse" — "ionic" and "ion" are the same word to a human. Stem
    tolerance of three characters is enough for that without opening the
    door to unrelated words.
    """
    if _word_in(text, word):
        return True
    toks = _tokens(text)
    if not toks:
        return False
    for token in toks:
        if word.startswith(token) and len(token) >= 3:
            return True
        if token.startswith(word) and len(token) - len(word) <= 3:
            return True
    return False


def _split_compound(word: str) -> list[str]:
    """Split a compound product word into its parts.

    ``"footspa"`` -> ``["foot", "spa"]``, ``"footbath"`` -> ``["foot",
    "bath"]``, ``"footbaths"`` -> ``["foot", "bath"]``.

    Without this, "detox footspa" would leave "footspa" as an opaque
    specific word and a company called "Florida Detox" would match the
    hunt on the strength of "detox" alone — the foot/spa context would be
    lost.
    """
    if word in GENERIC_PRODUCT_WORDS or len(word) < 6:
        return [word]
    for prefix in sorted(_COMPOUND_PREFIXES, key=len, reverse=True):
        if not word.startswith(prefix):
            continue
        rest = word[len(prefix):]
        if not rest:
            continue
        # singularise the tail before looking it up
        for tail in (rest, rest[:-1] if rest.endswith("s") else None):
            if tail and tail in GENERIC_PRODUCT_WORDS:
                return [prefix, tail]
    return [word]


def _keyword_core(keyword: str) -> list[str]:
    """Reduce a hunt keyword to its product-identifying words.

    A hunt keyword looks like ``"ionic cleanse foot bath machine"`` or
    ``"foot detox machine"``. The buyer-role words ("distributor",
    "wholesaler") and the generic device words ("machine", "device") carry
    no product identity, so they are dropped. What is left is the phrase
    that names the thing being sold — and that is what the free sources
    should be queried with.

    This is what makes the keywords *variables*: nothing here knows about
    foot baths, it just works on whatever the hunt was asked to look for.
    """
    text = (keyword or "").lower().strip()
    if not text:
        return []
    words = re.split(r"[^a-z0-9]+", text)
    out: list[str] = []
    for word in words:
        if len(word) < 3:
            continue
        if word in DEVICE_NOUN_WORDS:
            continue
        if any(word.startswith(rw) for rw in BUYER_ROLE_WORDS if len(rw) > 4):
            continue
        if word in {"the", "and", "for", "with", "near", "of", "in"}:
            continue
        out.extend(_split_compound(word))
    # Keep the original order but drop duplicates.
    seen: set[str] = set()
    deduped = [w for w in out if not (w in seen or seen.add(w))]
    return deduped


def _keyword_phrases(keyword: str) -> list[str]:
    """Query phrases derived from a hunt keyword, most specific first.

    For ``"ionic cleanse foot bath machine"`` this yields
    ``["ionic cleanse foot bath", "ionic cleanse foot", "foot bath"]`` —
    the full product phrase first, then progressively shorter tails, so a
    source that needs a short phrase still gets the product identity.
    """
    words = _keyword_core(keyword)
    if not words:
        return []
    phrases: list[str] = []
    for size in range(len(words), 1, -1):
        phrase = " ".join(words[:size])
        if phrase not in phrases:
            phrases.append(phrase)
    return phrases


def _roster_mentions_product(title: str, snippet: str, keyword: str) -> bool:
    """Does this roster/directory page look like it is about our product?

    A trade-show roster is a list of hundreds of unrelated exhibitors. If
    the page is a "medical spa show" roster, every podiatrist in the
    country passes the product filter, because the page was found through
    a product-shaped search.

    Two conditions:

    * the page must name the product (identity + physical context), and
    * the page must NOT be a *service* show — a medical-spa or
      physiotherapy conference lists clinics, not device makers.
    """
    blob = f"{title or ''} {snippet or ''}".lower()
    if not blob.strip():
        return False
    # A service show is never the right roster for a device hunt.
    if any(_word_in(blob, w) for w in SERVICE_NOISE_WORDS):
        return False
    core = _keyword_core(keyword)
    if not core:
        return False
    specific = [w for w in core if w not in GENERIC_PRODUCT_WORDS]
    context = [w for w in core if w in DEVICE_CONTEXT_WORDS]
    if specific:
        spec_hit = any(_spec_word_in(blob, w) for w in specific)
        if not spec_hit:
            spec_hit = any(_spec_word_in(blob, syn) for syn in PRODUCT_SYNONYMS)
        if not spec_hit:
            return False
    if context:
        # The page must also carry the product context, otherwise "detox"
        # alone matches a juice cleanse brand.
        if not any(_word_in(blob, w) for w in context):
            return False
    return True


def _is_relevant_device_company(
    name: str,
    description: str,
    website: str,
    keyword: str = "",
    *,
    require_product: bool = False,
) -> bool:
    """Does this company plausibly buy/sell the product we are hunting?

    The product identity comes from ``keyword`` — so the same code works
    for foot baths, solar inverters or herbal supplements without a code
    change. A company qualifies when its own text names the product (or
    carries a buyer-role word), and is rejected when it is plainly a
    *service* business (massage parlour, pedicure shop, hair studio).

    ``require_product`` distinguishes two kinds of source:

    * ``True``  — the source returns free-text company records that were
      *not* pre-filtered by a product query (the structured company
      database). A buyer-role word alone is not enough: "we wholesale pv
      inverters" must not pass a foot-bath hunt just because it says
      "wholesale".
    * ``False`` — the source already filtered by the product (a web search
      for the keyword, a Maps category query). Here a buyer-role word is
      enough on its own, because the product match happened upstream.
    """
    blob = f"{name} {description} {website}".lower()
    if not blob.strip():
        return False

    buyer_hit = any(w in blob for w in BUYER_ROLE_WORDS)
    # Noise matching is plural/compound aware: "treatments" must match the
    # marker "treatment", "saunas" must match "sauna".
    noise_hit = any(
        _word_in(blob, w) for w in SERVICE_NOISE_WORDS
    )

    # 1. Product identity — from the hunt keyword when given, else the
    #    device vocabulary (the foot-bath default).
    product_hit = False
    if keyword:
        core = _keyword_core(keyword)
        # Three tiers, not two:
        #   specific — product identity (ionic, electrolysis, cleanse, detox)
        #   context  — a physical thing (foot, bath, machine, pad)
        #   weak     — a marketing adjective (therapy, wellness, power)
        #
        # A company qualifies when it shows BOTH identity and context: a
        # device maker says "foot" or "bath" or "machine" AND "ionic" or
        # "detox". A juice cleanse brand says "cleanse" and "detox" but
        # never names the device — so it must not pass.
        specific = [w for w in core if w not in GENERIC_PRODUCT_WORDS]
        context = [w for w in core if w in DEVICE_CONTEXT_WORDS]
        weak = [w for w in core if w in WEAK_MARKETING_WORDS]

        spec_hit = any(_spec_word_in(blob, w) for w in specific)
        ctx_hit = any(_word_in(blob, w) for w in context)
        weak_hit = any(_word_in(blob, w) for w in weak)

        # Trade-name bridge: "ionic cleanse" and "detox footbath" are the
        # same device, so a hunt for one must match the other. A synonym
        # only substitutes for the *identity* half of the phrase — the
        # context half (foot/bath/machine) still has to be there, or a
        # juice cleanse brand sails through.
        if not spec_hit and specific:
            spec_hit = any(_spec_word_in(blob, syn) for syn in PRODUCT_SYNONYMS)

        if context:
            # Identity + physical context — the device is named.
            product_hit = spec_hit and ctx_hit
        elif weak:
            # Identity + a marketing adjective — weaker, so also accept
            # the identity alone when the company carries a buyer role.
            product_hit = spec_hit and (weak_hit or buyer_hit)
        elif specific:
            # Identity only ("solar inverter"): every identity word must
            # be present — "detox footspa" must not match "Florida Detox".
            if len(specific) > 1:
                product_hit = all(_spec_word_in(blob, w) for w in specific)
            else:
                product_hit = spec_hit
        else:
            # Nothing but context words ("foot bath") — cannot discriminate.
            product_hit = any(p in blob for p in _keyword_phrases(keyword))

        if not product_hit:
            # A compound phrase (e.g. "foot detox", "ionic cleanse") counts
            # as a hit on its own — it is unambiguous.
            product_hit = any(p in blob for p in _keyword_phrases(keyword))
    else:
        product_hit = any(w in blob for w in DEVICE_ROLE_WORDS)

    if require_product:
        if not product_hit:
            return False
    elif not (product_hit or buyer_hit):
        return False

    # 2. Service businesses are never buyers of the device — unless they
    #    also name the product (then they are a legitimate reseller).
    if noise_hit and not (product_hit and buyer_hit):
        return False
    return True


# Assets that are never a contact page. "wholesale" appears in CSS file
# names ("checkout-grouped-savings.css") and would otherwise rank as a
# contact link — a guaranteed wasted scrape on a binary.
_NON_PAGE_SUFFIXES = (
    ".css", ".js", ".mjs", ".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp",
    ".ico", ".woff", ".woff2", ".ttf", ".eot", ".pdf", ".zip", ".gz", ".mp4",
    ".mp3", ".avi", ".webm", ".xml", ".rss", ".json",
)


def _contact_links(html: str, domain: str) -> list[str]:
    """Find the contact page URL from a homepage's HTML.

    Guessing contact paths wastes a paid scrape on a 404 — the real path
    is almost always linked from the homepage. Measured examples:
    ``/contact-us.php``, ``/pages/contact``, ``/contact``, ``/about-us/``.

    Returns absolute URLs, contact-ish links first, de-duplicated.
    """
    if not html:
        return []
    hrefs = re.findall(r"""href=["']([^"'>]+)["']""", html, re.I)
    base = f"https://{domain}"
    scored: list[tuple[int, str]] = []
    seen: set[str] = set()

    for href in hrefs:
        href = href.strip()
        if not href or href.startswith(("javascript:", "mailto:", "tel:", "data:")):
            continue
        low = href.lower()
        # A bare "#anchor" points at the current page — not a new page to
        # scrape. Same for the homepage spelled with a fragment.
        if low.startswith("#"):
            continue
        path = low.split("?", 1)[0].split("#", 1)[0]
        if path in ("", "/"):
            continue
        if path.endswith(_NON_PAGE_SUFFIXES):
            continue
        # Same-site only.
        if low.startswith("http"):
            if domain not in low:
                continue
            url = low.split("?", 1)[0].split("#", 1)[0]
        elif low.startswith("/"):
            url = base + path
        else:
            continue
        if url in seen or url == base:
            continue
        seen.add(url)

        # Rank: an explicit contact page beats a generic about page.
        if "contact" in low or "kontakt" in low or "impressum" in low:
            score = 0
        elif any(h in low for h in ("get-in-touch", "enquir", "inquir", "support", "wholesale")):
            score = 1
        elif "about" in low or "faq" in low:
            score = 2
        else:
            continue
        # A URL that is itself a product category page is not a contact page.
        if "/categories/" in low or "/product" in low or "/collections/" in low:
            continue
        # WooCommerce customer pages (login, cart, checkout) carry no address.
        if any(bad in low for bad in ("/my-account", "/cart", "/checkout", "/login", "/wp-login")):
            continue
        scored.append((score, url))

    scored.sort(key=lambda x: x[0])
    return [url for _, url in scored]


def _is_marketplace(host: str) -> bool:
    return any(bad in host for bad in _MARKETPLACE_HOSTS)


# ── budget ─────────────────────────────────────────────────────────────────

class Budget:
    """Hard USD ceiling shared by every routed call in one hunt.

    Two independent pools:

    * ``total`` — every routed call. Ceiling is
      ``free_discovery_max_cost_per_hunt``.
    * ``email`` — only the address-resolution calls, which are ~12x more
      expensive than the cheap probes. Ceiling is
      ``free_discovery_email_max_cost``.

    The split matters: without it, three registry lookups would eat the
    entire discovery budget and the free sources would stop before they
    had found anything.
    """

    def __init__(self, limit_usd: float = 0.05, email_limit_usd: float = 0.0) -> None:
        self.limit_usd = float(limit_usd or 0.0)
        self.email_limit_usd = float(email_limit_usd or 0.0)
        self.spent_usd = 0.0
        self.email_spent_usd = 0.0
        self.calls = 0
        # Amount already committed to calls that are in flight. A concurrent
        # caller must fit in ``limit - spent - reserved``; without this the
        # ceiling is only advisory, because every coroutine that passes
        # ``allow()`` before the first response lands will go on to spend.
        self.reserved_usd = 0.0
        self.email_reserved_usd = 0.0

    # ── pool selection ──────────────────────────────────────────────────

    def _pool(self, pool: str) -> tuple[float, float]:
        if pool == "email":
            return self.email_limit_usd, self.email_spent_usd
        return self.limit_usd, self.spent_usd

    def _reserved(self, pool: str) -> float:
        return self.email_reserved_usd if pool == "email" else self.reserved_usd

    def allow(self, cost_usd: float, pool: str = "total") -> bool:
        """May this call proceed?

        The pools are nested, not independent: the email pool is a
        *sub-limit* of the total ceiling. When they were independent a
        hunt could spend ``max_cost_per_hunt`` plus the whole email pool
        — $0.08 with the shipped defaults — which is more than the
        account balance and drained it. Every call must fit BOTH the
        pool it charges and the hunt-wide ceiling.

        The check includes money already reserved for in-flight calls.
        ``allow()`` returning True does NOT spend — call ``reserve()``
        immediately after, or the ceiling is not enforced under
        concurrency (measured: $0.0571 spent against a $0.05 ceiling).
        """
        limit, spent = self._pool(pool)
        cost = float(cost_usd or 0.0)
        reserved = self._reserved(pool)
        if limit <= 0:
            # An unlimited pool still has to fit the hunt-wide ceiling.
            return self.total_committed + cost <= self.limit_usd \
                if self.limit_usd > 0 else True
        if (spent + reserved + cost) > limit:
            return False
        if self.limit_usd > 0 and (self.total_committed + cost) > self.limit_usd:
            return False
        return True

    def reserve(self, cost_usd: float, pool: str = "total") -> bool:
        """Commit ``cost_usd`` up front so concurrent calls cannot overrun.

        Returns False (and reserves nothing) when the ceiling would be
        exceeded. The reservation must later be settled by ``charge()``
        with the real cost, or released by ``release()`` if the call
        never happened.
        """
        if not self.allow(cost_usd, pool):
            return False
        cost = float(cost_usd or 0.0)
        if pool == "email":
            self.email_reserved_usd += cost
        else:
            self.reserved_usd += cost
        return True

    def settle(self, reserved_usd: float, actual_usd: float, pool: str = "total") -> None:
        """Replace a reservation with the real cost.

        The real cost is usually lower than the reservation (the cap is the
        worst case), so the difference goes back to the pool. If the real
        cost somehow exceeds the reservation, the extra is still charged —
        the ceiling may then be exceeded by a hair, but the money is
        already spent and hiding it would only make the ledger wrong.
        """
        reserved = float(reserved_usd or 0.0)
        actual = float(actual_usd or 0.0)
        if pool == "email":
            self.email_reserved_usd = max(0.0, self.email_reserved_usd - reserved)
            self.email_spent_usd += actual
        else:
            self.reserved_usd = max(0.0, self.reserved_usd - reserved)
            self.spent_usd += actual
        self.calls += 1

    def release(self, reserved_usd: float, pool: str = "total") -> None:
        """Give a reservation back — the call never happened."""
        reserved = float(reserved_usd or 0.0)
        if pool == "email":
            self.email_reserved_usd = max(0.0, self.email_reserved_usd - reserved)
        else:
            self.reserved_usd = max(0.0, self.reserved_usd - reserved)

    def charge(self, cost_usd: float, pool: str = "total") -> None:
        """Charge a cost with no prior reservation (legacy path)."""
        if pool == "email":
            self.email_spent_usd += float(cost_usd or 0.0)
        else:
            self.spent_usd += float(cost_usd or 0.0)
        self.calls += 1

    def remaining(self, pool: str = "total") -> float:
        limit, spent = self._pool(pool)
        if limit <= 0:
            return float("inf")
        return max(0.0, limit - spent - self._reserved(pool))

    @property
    def total_spent(self) -> float:
        """Everything spent, both pools."""
        return self.spent_usd + self.email_spent_usd

    @property
    def total_committed(self) -> float:
        """Everything spent OR already reserved for an in-flight call."""
        return self.spent_usd + self.email_spent_usd + self.reserved_usd + self.email_reserved_usd


# ── hunt-level spend ledger ───────────────────────────────────────────────
# A hunt runs up to max_rounds rounds, and each round calls search_node
# again. If the budget were recreated per round, a 10-round hunt would
# authorise 10 x the ceiling and blow the account balance. The ledger
# keeps ONE budget per hunt_id for the whole hunt.

_hunt_budgets: dict[str, Budget] = {}


def get_hunt_budget(
    hunt_id: str,
    limit_usd: float = 0.05,
    email_limit_usd: float = 0.0,
) -> Budget:
    """Return the shared Budget for a hunt, creating it on first use.

    The ceilings are refreshed from the current settings on every call, so
    a config change takes effect without restarting the hunt.
    """
    if not hunt_id:
        return Budget(limit_usd=limit_usd, email_limit_usd=email_limit_usd)
    budget = _hunt_budgets.get(hunt_id)
    if budget is None:
        budget = Budget(limit_usd=limit_usd, email_limit_usd=email_limit_usd)
        _hunt_budgets[hunt_id] = budget
    else:
        budget.limit_usd = float(limit_usd or 0.0)
        budget.email_limit_usd = float(email_limit_usd or 0.0)
    return budget


def release_hunt_budget(hunt_id: str) -> None:
    """Drop the hunt's budget (call when the hunt finishes)."""
    _hunt_budgets.pop(hunt_id, None)


def hunt_budget_status(hunt_id: str) -> dict:
    """Current spend state for a hunt — used by the API and diagnostics."""
    budget = _hunt_budgets.get(hunt_id)
    if budget is None:
        return {"hunt_id": hunt_id, "spent_usd": 0.0, "calls": 0, "active": False}
    return {
        "hunt_id": hunt_id,
        "spent_usd": round(budget.total_spent, 6),
        "discovery_spent_usd": round(budget.spent_usd, 6),
        "email_spent_usd": round(budget.email_spent_usd, 6),
        "limit_usd": budget.limit_usd,
        "email_limit_usd": budget.email_limit_usd,
        "calls": budget.calls,
        "active": True,
    }


# ── candidate ──────────────────────────────────────────────────────────────

@dataclass
class Candidate:
    """One discovered company, before/after e-mail enrichment."""

    company: str
    website: str = ""
    domain: str = ""
    country: str = ""
    snippet: str = ""
    source: str = ""
    evidence: str = ""
    phone: str = ""
    address: str = ""
    category: str = ""
    email: str = ""
    emails: list[str] = field(default_factory=list)
    # How many addresses are known for this domain, when a free source
    # already told us (the structured search returns this for free).
    known_emails: int = 0
    # The roster/directory page this row came from, with its own title and
    # snippet. A roster is topical by construction only if the PAGE passed
    # the product gate, so the provenance is kept to make that auditable.
    roster_page_title: str = ""
    roster_page_snippet: str = ""

    def to_result(self, position: int) -> dict:
        out: dict[str, Any] = {
            "title": self.company or self.domain,
            "link": self.website,
            "url": self.website,
            "snippet": self.snippet or self.evidence,
            "position": position,
            "source": self.source,
        }
        # maps_data is the hand-off slot the downstream lead extractor already
        # understands: it merges maps_data.email into the lead's contact list
        # and uses address/phone/description as company context.
        maps_data = {
            "title": self.company,
            "address": self.address,
            "phone_number": self.phone,
            "website": self.website,
            "description": self.snippet,
            "email": self.email,
            "type": self.category,
        }
        if self.email or self.phone or self.address:
            out["maps_data"] = maps_data
        return out


# ── the tool ───────────────────────────────────────────────────────────────

class FreeDiscoveryTool:
    """Free-only company discovery. Never escalates to a paid provider."""

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        budget: Budget | None = None,
    ) -> None:
        self._settings = settings or get_settings()
        if not (isinstance(self._settings.treg_api_key, str) and self._settings.treg_api_key):
            raise ValueError("FreeDiscoveryTool requires TREG_API_KEY.")
        self.budget = budget or Budget(
            limit_usd=float(getattr(self._settings, "free_discovery_max_cost_per_hunt", 0.05)),
            email_limit_usd=float(getattr(self._settings, "free_discovery_email_max_cost", 0.03)),
        )
        self._client: Any = None

    # ── transport ──────────────────────────────────────────────────────────

    async def _get_client(self) -> Any:
        if self._client is None:
            from tools.treg_web_search import _make_http_client
            # The free sources hit slow endpoints (Maps SERP, crawl4ai
            # scrape) that routinely take 35-60s through the proxy path.
            # The shared 30s default times out on those.
            timeout = float(getattr(self._settings, "free_discovery_http_timeout", 120) or 120)
            self._client = _make_http_client(timeout=timeout)
        return self._client

    async def close(self) -> None:
        if self._client is not None:
            try:
                await self._client.aclose()
            except Exception:
                pass
            self._client = None

    async def _route(
        self,
        endpoint: str,
        *,
        params: dict | None = None,
        body: dict | None = None,
        method: str = "GET",
        max_cost: float | None = None,
        budget: Budget | None = None,
        pool: str = "total",
    ) -> tuple[dict | None, float]:
        """Call a treg endpoint. Returns (payload, cost_usd); payload is None on failure.

        ``pool`` selects which budget ceiling this call is charged against:
        "total" for discovery, "email" for the (much pricier) address
        resolution calls.
        """
        if budget is None:
            budget = self.budget
        cap = float(
            max_cost
            if max_cost is not None
            else getattr(self._settings, "free_discovery_max_cost_per_call", 0.003)
        )
        # Reserve BEFORE the call. `allow()` alone only inspects state, so
        # concurrent coroutines would all pass the check and then all spend
        # — that is how a $0.05 ceiling turned into $0.0571 of real charges.
        if not budget.reserve(cap, pool):
            logger.info(
                "[FreeDiscovery] %s skipped — %s budget exhausted ($%.6f/$%.6f)",
                endpoint, pool, budget.spent_usd, budget.limit_usd,
            )
            return None, 0.0

        base = self._settings.treg_base_url.rstrip("/")
        headers = {
            "X-Treg-Token": self._settings.treg_api_key,
            "X-Treg-Route-Max-Cost": f"{cap}",
        }
        url = f"{base}/call/{endpoint}"
        try:
            client = await self._get_client()
            resp = await client.request(method, url, headers=headers, params=params, json=body)
        except Exception as exc:
            logger.warning("[FreeDiscovery] %s transport error: %s", endpoint, exc)
            budget.release(cap, pool)
            return None, 0.0

        if resp.status_code != 200:
            logger.info("[FreeDiscovery] %s HTTP %d: %.160s", endpoint, resp.status_code, resp.text)
            budget.release(cap, pool)
            return None, 0.0

        try:
            micro = int(resp.headers.get("X-Treg-Cost-Micro") or 0)
        except ValueError:
            micro = 0
        cost = micro / 1_000_000
        budget.settle(cap, cost, pool)
        try:
            return resp.json(), cost
        except Exception:
            return None, cost

    # ── source: structured company search (tomba reveal) ──────────────────

    async def _source_company_db(
        self,
        keyword: str,
        country: str,
        fragments: list[str],
        *,
        limit: int = 50,
        pages: int = 2,
    ) -> list[Candidate]:
        """Structured company search over the device vocabulary.

        The endpoint matches a company's own description text, so the query
        fragments are device words ("foot detox", "ionic cleanse"), not
        service words. Rows carry website, country, industry and a free
        e-mail count — enough to score and enrich without any paid call.
        """
        out: list[Candidate] = []
        filters: dict[str, Any] = {"keywords": {"include": fragments}}
        if country:
            filters["location_country"] = {"include": [country.upper()[:2]]}

        for page in range(1, pages + 1):
            payload, cost = await self._route(
                "tomba.companies.search.reveal",
                body={"filters": filters, "page": page},
                method="POST",
                max_cost=0.0005,
            )
            if not payload:
                break
            rows = ((payload.get("data") or {}).get("companies")) or []
            for row in rows:
                if not isinstance(row, dict):
                    continue
                name = str(row.get("name") or "").strip()
                website = str(row.get("website_url") or "").strip()
                if not name and not website:
                    continue
                domain = _normalize_domain(website)
                if domain and _is_junk_domain(domain):
                    domain, website = "", ""
                description = str(row.get("description") or "").strip()
                if not _is_relevant_device_company(
                    name, description, website, keyword, require_product=True
                ):
                    continue
                industry = str(row.get("industry") or "").strip()
                size = str(row.get("company_size") or "").strip()
                state = str(row.get("state") or "").strip()
                city = str(row.get("city") or "").strip()
                address = " ".join(p for p in (city, state, str(row.get("street_address") or "")) if p)
                total_emails = int(row.get("total_emails") or 0)
                role = ""
                blob = f"{description} {industry}".lower()
                if any(w in blob for w in BUYER_ROLE_WORDS):
                    role = "Distributor / importer / reseller"
                out.append(Candidate(
                    company=name or domain,
                    website=_website_for(domain) if domain else website,
                    domain=domain,
                    country=str(row.get("country") or country or "").upper()[:2],
                    snippet=(
                        f"{name} — {description}" if description else
                        f"{name} — company record matching '{keyword}'"
                    ),
                    source="free_companies",
                    category=industry or role or "Company record",
                    address=address,
                    known_emails=total_emails,
                    evidence=(
                        f"structured company search '{keyword}'"
                        f"{f' ({industry})' if industry else ''}"
                        f"{f' [{size} staff]' if size else ''}"
                        f"; {total_emails} known e-mail address(es)"
                    ),
                ))
            if len(rows) < 10:
                break
        logger.info("[FreeDiscovery] company_db[%s] -> %d ($%.6f)", keyword, len(out), cost)
        return out

    # ── source: free web search → vendor websites ─────────────────────────

    async def _serp(self, query: str, limit: int = 10) -> list[dict]:
        payload, cost = await self._route(
            "litescrape.duckduckgo.serp.organic", params={"q": query}, max_cost=0.0005,
        )
        if not payload:
            return []
        rows = payload.get("organic_results") or payload.get("results") or []
        out: list[dict] = []
        for row in rows[:limit]:
            if not isinstance(row, dict):
                continue
            link = str(row.get("link") or row.get("url") or "").strip()
            if not link:
                continue
            out.append({
                "title": str(row.get("title") or "").strip(),
                "link": link,
                "snippet": str(row.get("snippet") or row.get("description") or "").strip(),
            })
        logger.info("[FreeDiscovery] serp[%s] -> %d ($%.6f)", query, len(out), cost)
        return out

    async def _source_serp_vendors(self, keyword: str) -> list[Candidate]:
        """Find companies whose own website sells the device.

        This is the highest-yield source for the real ICP: a distributor or
        wellness-equipment retailer that sells an ionic detox foot bath will
        also buy electrode arrays. Marketplaces and blogs are filtered out.
        """
        queries = [
            f'"{keyword}" distributor OR wholesale OR supplier',
            f'"{keyword}" -amazon -ebay -alibaba',
            f'{keyword} distributor company',
        ]
        out: list[Candidate] = []
        seen: set[str] = set()
        for query in queries:
            for row in await self._serp(query, limit=10):
                link = row["link"]
                host = _normalize_domain(link)
                if not host or _is_junk_domain(host) or _is_marketplace(host):
                    continue
                if host in seen:
                    continue
                seen.add(host)
                title = row["title"]
                snippet = row["snippet"]
                if not _is_relevant_device_company(title, snippet, host, keyword):
                    continue
                out.append(Candidate(
                    company=_company_from_title(title, host),
                    website=_website_for(host),
                    domain=host,
                    source="free_serp",
                    category="Vendor / distributor website",
                    snippet=_headline(f"{title} — {snippet}" if snippet else title),
                    evidence=f"web search hit for '{keyword}'",
                ))
        logger.info("[FreeDiscovery] serp_vendors[%s] -> %d", keyword, len(out))
        return out

    # ── source: customs / trade records (Volza) ───────────────────────────

    async def _source_customs(self, keyword: str, country: str) -> list[Candidate]:
        """Real importers of the device, from free customs/trade data."""
        slugs = _volza_slugs_for(keyword, limit=3)
        if not slugs:
            return []

        candidates: list[Candidate] = []
        for slug in slugs:
            if not self.budget.allow(0.00025):
                break
            url = f"https://www.volza.com/p/{slug}/buyers-directory/"
            payload, cost = await self._route(
                "crawl4ai.web.scrape", body={"url": url, "format": "md"}, method="POST",
                max_cost=0.0005,
            )
            if not payload:
                continue
            md = payload.get("markdown") or ""
            if isinstance(md, dict):
                md = md.get("raw_markdown") or ""
            candidates.extend(self._parse_volza(md, slug, keyword))
            logger.info("[FreeDiscovery] volza[%s] -> %d cumulative ($%.6f)", slug, len(candidates), cost)
            if len(candidates) >= 40:
                break
        return candidates

    @staticmethod
    def _parse_volza(md: str, slug: str, keyword: str) -> list[Candidate]:
        """Parse the Volza buyers-directory markdown into candidate companies.

        Layout (measured on volza.com/p/ion-cleanse/buyers-directory/):

            ### TOO BONANZA TRADING
            Last active April 2024
            **12**import shipments of ion cleanse
            **2**suppliers in 1 country
            #### Recent shipments
        """
        if not md:
            return []
        out: list[Candidate] = []
        current = ""
        shipments = 0
        suppliers = 0
        countries = 0
        last_active = ""

        def flush() -> None:
            nonlocal current, shipments, suppliers, countries, last_active
            if not current:
                return
            label = slug.replace("-", " ")
            snippet = (
                f"{current} is a documented importer of {label}: "
                f"{shipments} import shipment(s) from {suppliers} supplier(s) in "
                f"{countries} country/countries (Volza trade data, Jan-2022→Jul-2025)."
            )
            if last_active:
                snippet += f" Last active {last_active}."
            out.append(Candidate(
                company=current,
                source="free_customs",
                category="Importer / buyer (customs records)",
                snippet=snippet,
                evidence=snippet,
            ))
            current, shipments, suppliers, countries, last_active = "", 0, 0, 0, ""

        for line in md.split("\n"):
            stripped = line.strip()
            if stripped.startswith("### "):
                flush()
                current = stripped[4:].strip()
                continue
            if stripped.startswith("#### "):
                continue
            if stripped.lower().startswith("last active"):
                last_active = stripped.replace("Last active", "").strip(" :")
                continue
            m = re.search(r"\*\*(\d[\d,]*)\*\*\s*import shipments?\b", stripped, re.I)
            if m:
                shipments = int(m.group(1).replace(",", ""))
                continue
            m = re.search(r"\*\*(\d[\d,]*)\*\*\s*suppliers?\s+in\s+(\d[\d,]*)", stripped, re.I)
            if m:
                suppliers = int(m.group(1).replace(",", ""))
                countries = int(m.group(2).replace(",", ""))
                continue
        flush()
        return out

    # ── source: local business / yellow pages (Google Maps) ───────────────

    async def _source_local(self, keyword: str, cities: list[str]) -> list[Candidate]:
        """Local distributors and equipment suppliers via Google Maps.

        Maps indexes *business categories*, so the query mixes the device
        keyword with a category term and a city. (DuckDuckGo's maps endpoint
        was measured to ignore lat/lon and return random places — removed.)
        """
        out: list[Candidate] = []
        for city in cities[:3]:
            queries = [f"{keyword} {city}"] + [
                f"{cat} {city}" for cat in _LOCAL_CATEGORY_TERMS[:2]
            ]
            for query in queries:
                payload, cost = await self._route(
                    "litescrape.google.serp.maps",
                    params={"q": query, "type": "search"},
                    max_cost=0.0005,
                )
                if not payload:
                    continue
                for row in payload.get("local_results") or []:
                    if not isinstance(row, dict):
                        continue
                    title = str(row.get("title") or "").strip()
                    if not title:
                        continue
                    website = str(row.get("website") or "").strip()
                    domain = _normalize_domain(website)
                    if domain and (_is_junk_domain(domain) or _is_marketplace(domain)):
                        domain, website = "", ""
                    types = row.get("types") or []
                    type_names = [str(t) for t in types if isinstance(t, str)]
                    if not _is_relevant_device_company(
                        title, " ".join(type_names), website, keyword
                    ):
                        continue
                    address = str(row.get("address") or "").strip()
                    phone = _phone_from_extensions(row.get("extensions"))
                    out.append(Candidate(
                        company=title,
                        website=website or (_website_for(domain) if domain else ""),
                        domain=domain,
                        country=str(row.get("country") or "").upper()[:2],
                        source="free_maps",
                        phone=phone,
                        address=address,
                        category="; ".join(type_names[:3]),
                        snippet=(
                            f"{title} — local business listed for '{query}'"
                            + (f" in {address}" if address else "")
                            + ". Sells or distributes wellness/spa equipment."
                        ),
                        evidence=f"local business listing ({query})",
                    ))
            logger.info("[FreeDiscovery] local[%s] -> %d", city, len(out))
        return out

    # ── source: B2B directories ───────────────────────────────────────────

    async def _source_directory(self, keyword: str, country: str) -> list[Candidate]:
        """Find B2B directory pages via the free search engine, then parse them."""
        candidates: list[Candidate] = []
        seen_pages: set[str] = set()
        queries = [
            f'"{keyword}" site:kompass.com OR site:thomasnet.com OR site:europages.co.uk',
            f'"{keyword}" distributor OR wholesaler OR importer site:kompass.com',
            f'"{keyword}" buyers directory import shipments site:volza.com OR site:importyeti.com',
        ]
        pages: list[str] = []
        for query in queries:
            for row in await self._serp(query, limit=8):
                link = row["link"]
                host = _normalize_domain(link)
                if _is_junk_domain(host):
                    continue
                if not any(host.endswith(d) for d in _B2B_DOMAINS):
                    continue
                if link in seen_pages:
                    continue
                seen_pages.add(link)
                pages.append(link)
                if len(pages) >= 4:
                    break
            if len(pages) >= 4:
                break

        for link in pages:
            candidates.extend(await self._scrape_directory_page(link, keyword))
        return candidates

    @staticmethod
    def _roster_row_is_service(name: str, website: str) -> bool:
        """Is this roster entry a service business rather than a product company?

        A trade-show roster is topical by construction — the page passed
        the product check. The individual entry may still be a clinic, a
        physiotherapy practice or a medical-spa operator, which are not
        buyers of the machine. Their own name and website are the only
        evidence available, so that is what the check uses.
        """
        blob = f"{name} {website}".lower()
        if not blob.strip():
            return False
        return any(_word_in(blob, w) for w in SERVICE_NOISE_WORDS)

    async def _scrape_directory_page(
        self,
        url: str,
        keyword: str,
        page_title: str = "",
        page_snippet: str = "",
    ) -> list[Candidate]:
        payload, cost = await self._route(
            "crawl4ai.web.scrape", body={"url": url, "format": "md"}, method="POST",
            max_cost=0.0005,
        )
        if not payload:
            return []
        md = payload.get("markdown") or ""
        if isinstance(md, dict):
            md = md.get("raw_markdown") or ""
        out = self._parse_directory_markdown(md, keyword, page_title, page_snippet)
        if out:
            logger.info("[FreeDiscovery] directory[%s] -> %d companies ($%.6f)", url, len(out), cost)
        return out

    @staticmethod
    def _parse_directory_markdown(
        md: str,
        keyword: str,
        page_title: str = "",
        page_snippet: str = "",
    ) -> list[Candidate]:
        """Parse company names + their own website out of a directory page."""
        if not md:
            return []
        out: list[Candidate] = []
        seen: set[str] = set()
        lines = md.split("\n")
        for i, line in enumerate(lines):
            stripped = line.strip()
            if not (stripped.startswith("#### ") or stripped.startswith("### ")):
                continue
            name = stripped.lstrip("#").strip()
            if not name or len(name) > 90:
                continue
            website = ""
            for nxt in lines[i + 1:i + 5]:
                nxt = nxt.strip()
                if not nxt:
                    continue
                m = re.match(r"^(https?://[^\s)]+)", nxt)
                if m:
                    website = m.group(1)
                    break
            domain = _normalize_domain(website)
            if _is_junk_domain(domain):
                domain = ""
                website = ""
            key = (name.lower(), domain)
            if key in seen:
                continue
            seen.add(key)
            # A roster entry that is a clinic or a physiotherapy practice is
            # not a buyer of the device — drop it before it costs a scrape.
            if FreeDiscoveryTool._roster_row_is_service(name, website):
                continue
            out.append(Candidate(
                company=name,
                website=website,
                domain=domain,
                source="free_b2b",
                category="B2B directory listing",
                snippet=(
                    f"{name} — listed in a free B2B directory."
                    + (f" Website: {website}." if website else "")
                ),
                evidence=f"B2B directory listing",
                roster_page_title=page_title,
                roster_page_snippet=page_snippet,
            ))
        return out

    # ── source: trade-show exhibitor rosters ──────────────────────────────

    async def _source_exhibitors(self, keyword: str, country: str) -> list[Candidate]:
        """Find trade-show exhibitor rosters and parse them.

        The queries are derived from the hunt keyword — nothing here knows
        what product is being hunted. A generic trade-show roster contains
        thousands of unrelated exhibitors, so the roster's own relevance to
        the product is checked BEFORE it is scraped: the SERP snippet for
        the roster page has to mention the product too, otherwise we would
        spend a paid scrape on "medical spa show 2026" and return every
        podiatrist in the country.
        """
        candidates: list[Candidate] = []
        pages: list[tuple[str, str, str]] = []
        seen: set[str] = set()
        queries = [
            f'"{keyword}" exhibitor list 2026 trade show',
            f'"{keyword}" trade show exhibitors directory suppliers',
            f'"{keyword}" buyers directory import shipments site:volza.com',
        ]
        for query in queries:
            for row in await self._serp(query, limit=8):
                link = row["link"]
                host = _normalize_domain(link)
                if _is_junk_domain(host):
                    continue
                lowered = link.lower()
                if not any(hint in lowered for hint in _EXHIBITOR_HINTS):
                    continue
                if link in seen:
                    continue
                # The roster page itself must be about our product. The URL
                # alone is not enough — "foot spa" turns up medical-spa
                # shows full of podiatrists.
                if not _roster_mentions_product(row.get("title"), row.get("snippet"), keyword):
                    continue
                seen.add(link)
                pages.append((link, row.get("title") or "", row.get("snippet") or ""))
                if len(pages) >= 4:
                    break
            if len(pages) >= 4:
                break

        for link, page_title, page_snippet in pages:
            candidates.extend(
                await self._scrape_directory_page(link, keyword, page_title, page_snippet)
            )
        for c in candidates:
            c.source = "free_exhibitors"
            c.category = "Trade show exhibitor"
        return candidates

    # ── domain + e-mail resolution ────────────────────────────────────────

    async def _resolve_domain(self, company: str) -> str:
        """Company name → website domain via free domain finders."""
        if not company:
            return ""
        payload, _ = await self._route(
            "hunter.x.domain-finder",
            params={"company": company, "limit": 3}, max_cost=0.0002,
        )
        rows: list[dict] = []
        if payload:
            data = payload.get("data")
            if isinstance(data, list):
                rows = [r for r in data if isinstance(r, dict)]
        best = self._best_domain_match(company, rows)
        if best:
            return best

        # Second free finder — different index, different misses.
        payload, _ = await self._route(
            "companyenrich.companies.autocomplete",
            params={"query": company}, max_cost=0.0002,
        )
        if payload:
            data = payload.get("data")
            if isinstance(data, list):
                rows = [r for r in data if isinstance(r, dict)]
            elif isinstance(payload, list):
                rows = [r for r in payload if isinstance(r, dict)]
            best = self._best_domain_match(company, rows)
            if best:
                return best
        return ""

    @staticmethod
    def _best_domain_match(company: str, rows: list[dict]) -> str:
        tokens = {t for t in re.split(r"[^a-z0-9]+", company.lower()) if len(t) > 2}
        best = ""
        best_score = 0
        for row in rows:
            domain = _normalize_domain(str(row.get("domain") or ""))
            if not domain or _is_junk_domain(domain):
                continue
            name = str(row.get("company_name") or row.get("name") or "").lower()
            score = len(tokens & {t for t in re.split(r"[^a-z0-9]+", name) if len(t) > 2})
            if score > best_score:
                best, best_score = domain, score
        if best_score >= 1:
            return best
        if len(rows) == 1:
            single = _normalize_domain(str(rows[0].get("domain") or ""))
            return "" if _is_junk_domain(single) else single
        return ""

    async def _email_triage(self, domain: str) -> int:
        """Free check: how many e-mail addresses are known for this domain?"""
        if not domain:
            return 0
        payload, _ = await self._route(
            "tomba.companies.emails.count",
            params={"domain": domain}, max_cost=0.0002,
        )
        if not payload:
            return 0
        data = payload.get("data")
        if not isinstance(data, dict):
            return 0
        try:
            return int(data.get("total") or 0)
        except (TypeError, ValueError):
            return 0

    async def _emails_from_website(self, domain: str) -> list[str]:
        """Fetch the company's own site and pull e-mails out of it.

        Two things matter here, both measured:
          * ``format="md"`` drops ``mailto:`` links, and contact pages are
            where the address actually lives — so try the common contact
            paths, not just the homepage.
          * ``format="html"`` keeps raw ``mailto:`` links, so it is the
            better extractor, but it costs the same per call.
        """
        if not domain:
            return []
        homepage = f"https://{domain}"

        async def scrape(url: str) -> tuple[str, float]:
            # Site probes charge the TOTAL pool, NOT the email pool.
            #
            # The email pool exists to cap the registry lookups
            # (tomba.companies.emails.list, $0.0089 each). A site probe
            # costs $0.00025 but there can be 25 of them x 3 URLs = $0.019,
            # which drained the whole email pool before a single registry
            # lookup could run — the hunt then returned zero addresses.
            #
            # The registry is the ONLY source that reliably yields a real
            # address, so the email budget must be reserved for it.
            payload, cost = await self._route(
                "crawl4ai.web.scrape",
                body={"url": url, "format": "html"}, method="POST",
                max_cost=0.0005,
                pool="total",
            )
            if not payload:
                return "", cost
            html = payload.get("html") or ""
            if isinstance(html, dict):
                html = html.get("raw_html") or ""
            return html, cost

        # 1. The homepage itself — it often carries a ``mailto:`` footer.
        html, cost = await scrape(homepage)
        if html:
            found = _extract_emails(html, domain)
            if found:
                logger.info("[FreeDiscovery] site emails[%s] -> %d ($%.6f)", domain, len(found), cost)
                return found

        # 2. The contact page the homepage actually links to. Guessing
        #    "/contact" on a site whose contact page is "/contact-us.php"
        #    is a guaranteed 404 and a wasted $0.00025, so follow the
        #    real link instead. Up to two candidates, because the first
        #    link is sometimes an FAQ page rather than the contact form.
        for link in _contact_links(html, domain)[:2]:
            html2, cost2 = await scrape(link)
            if not html2:
                continue
            found2 = _extract_emails(html2, domain)
            if found2:
                logger.info(
                    "[FreeDiscovery] site emails[%s] via %s -> %d ($%.6f)",
                    domain, link, len(found2), cost2,
                )
                return found2

        # 3. Last resort: the conventional path, for splash-page sites
        #    that link to nothing useful.
        for url in self._contact_urls(domain)[1:]:
            html3, cost3 = await scrape(url)
            if not html3:
                continue
            found3 = _extract_emails(html3, domain)
            if found3:
                logger.info(
                    "[FreeDiscovery] site emails[%s] via %s -> %d ($%.6f)",
                    domain, url, len(found3), cost3,
                )
                return found3

        logger.info("[FreeDiscovery] site emails[%s] -> 0", domain)
        return []

    @staticmethod
    def _contact_urls(domain: str) -> list[str]:
        """Homepage first, then the single most likely contact path.

        The homepage is what carries ``mailto:`` links on most sites and it
        is also the page we parse for the real contact URL, so it is always
        first. The guess is a fallback for sites whose homepage is a splash
        page.
        """
        return [
            f"https://{domain}",
            f"https://{domain}/contact",
        ]

    async def _emails_from_registry(self, domain: str) -> list[str]:
        """Real e-mail addresses from the registry.

        Measured: the response key is ``email`` (hunter's variant uses
        ``value``), and the price is flat at $0.0089 whether you ask for 1
        address or 10 — so always ask for 10.
        """
        if not domain:
            return []
        payload, cost = await self._route(
            "tomba.companies.emails.list",
            params={"domain": domain, "limit": 10},
            max_cost=float(getattr(self._settings, "free_discovery_email_max_cost_per_call", 0.01)),
            pool="email",
        )
        if not payload:
            return []
        data = payload.get("data") or {}
        rows = data.get("emails") if isinstance(data, dict) else None
        out: list[str] = []
        for item in rows or []:
            if isinstance(item, dict):
                value = str(item.get("email") or item.get("value") or "").lower().strip()
            else:
                value = str(item or "").lower().strip()
            if value and "@" in value and value not in out:
                out.append(value)
        logger.info("[FreeDiscovery] registry emails[%s] -> %d ($%.6f)", domain, len(out), cost)
        return out

    async def _enrich_email(self, cand: Candidate) -> str:
        """Cheapest-first e-mail resolution for one candidate.

        Cost order (measured):
          1. tomba.companies.emails.count  $0.000000  — is it worth digging?
          2. crawl4ai.web.scrape (site)    $0.000750  — the company's own site
             (homepage + contact paths, ``format="html"`` so ``mailto:``
             links survive)
          3. tomba.companies.emails.list  $0.008900  — registry, last resort
             (flat price: 1 address costs the same as 10)

        Step 3 is ~12x the price of step 2, so it only runs for domains the
        free triage says have addresses, and only after the site itself
        came up empty.
        """
        if not cand.domain:
            return ""
        known = await self._email_triage(cand.domain)
        if not known and not getattr(self._settings, "free_discovery_email_probe_without_triage", True):
            return ""
        mails = await self._emails_from_website(cand.domain)
        if mails:
            cand.email = mails[0]
            cand.emails = mails
            cand.snippet = _headline(f"{cand.snippet} Contact e-mail: {mails[0]}.")
            return mails[0]
        if known:
            mails = await self._emails_from_registry(cand.domain)
            if mails:
                cand.email = mails[0]
                cand.emails = mails
                cand.snippet = _headline(f"{cand.snippet} Known contact e-mail: {mails[0]}.")
                return mails[0]
        return ""

    # ── orchestration ──────────────────────────────────────────────────────

    async def search(
        self,
        query: str,
        *,
        num: int = 10,
        gl: str = "",
        hl: str = "",
    ) -> list[dict]:
        """Channel-compatible entry point.

        Mirrors the other web-search tools (``search(query, num, gl, hl) ->
        [{title, link, snippet, position}]``) so it can be dropped into
        ``_web_channel_search`` without any special-casing.
        """
        country = (gl or "").upper()[:2]
        results = await self.discover(
            query,
            country=country,
            cities=cities_for_country(country),
            limit=max(1, int(num or 10)) * 2,
        )
        return results

    async def discover(
        self,
        keyword: str,
        *,
        country: str = "",
        cities: Optional[list[str]] = None,
        limit: int = 25,
    ) -> list[dict]:
        """Discover companies for one keyword using only free sources.

        Sources run concurrently — the per-call latency of these endpoints is
        seconds, so serial execution would blow the hunt's wall-clock budget.
        """
        s = self._settings
        cities = cities or []
        fragments = self._fragments_for(keyword)

        tasks: list[asyncio.Future] = []
        if getattr(s, "free_discovery_use_companies", True):
            tasks.append(self._guard(self._source_company_db(keyword, country, fragments), "companies"))
        if getattr(s, "free_discovery_use_serp", True):
            tasks.append(self._guard(self._source_serp_vendors(keyword), "serp"))
        if getattr(s, "free_discovery_use_customs", True):
            tasks.append(self._guard(self._source_customs(keyword, country), "customs"))
        if getattr(s, "free_discovery_use_maps", True):
            tasks.append(self._guard(self._source_local(keyword, cities), "local"))
        if getattr(s, "free_discovery_use_directories", True):
            tasks.append(self._guard(self._source_directory(keyword, country), "directory"))
        if getattr(s, "free_discovery_use_exhibitors", True):
            tasks.append(self._guard(self._source_exhibitors(keyword, country), "exhibitors"))

        gathered = await asyncio.gather(*tasks)
        collected: list[Candidate] = []
        for group in gathered:
            collected.extend(group)

        # De-duplicate by domain, then by company name for domain-less rows.
        by_domain: dict[str, Candidate] = {}
        by_name: dict[str, Candidate] = {}
        for cand in collected:
            key = cand.domain or f"name:{cand.company.strip().lower()}"
            if cand.domain:
                by_domain.setdefault(cand.domain, cand)
            else:
                by_name.setdefault(key, cand)
        candidates = list(by_domain.values()) + list(by_name.values())

        # Customs rows have no website — resolve their domain for free.
        for cand in candidates:
            if cand.domain or not cand.company:
                continue
            if len(cand.company) < 3 or len(cand.company) > 80:
                continue
            try:
                cand.domain = await self._resolve_domain(cand.company)
            except Exception:
                cand.domain = ""
            if cand.domain and not cand.website:
                cand.website = _website_for(cand.domain)

        # Rank: a website we can e-mail beats a name-only row.
        candidates.sort(key=lambda c: (0 if c.domain else 1))
        candidates = candidates[:limit]

        # E-mail enrichment, cheapest source first, best candidates first.
        await self._enrich_emails(candidates)

        logger.info(
            "[FreeDiscovery] keyword=%r country=%s -> %d candidates "
            "(%d with e-mail), spend=$%.6f in %d calls",
            keyword, country or "(any)", len(candidates),
            sum(1 for c in candidates if c.email), self.budget.spent_usd, self.budget.calls,
        )
        return [c.to_result(i) for i, c in enumerate(candidates)]

    async def _enrich_emails(self, candidates: list[Candidate]) -> None:
        """Resolve e-mails for the candidates, cheapest source first, best candidates first.

        The registry route costs $0.0089 per domain — roughly 12-35x a site
        scrape — so it is only spent on candidates that (a) are the strongest
        ICP match and (b) have a domain at all. Everything else gets the
        cheap website probe, and the hunt budget stops us if it runs out.

        ORDER MATTERS (measured 2026-11-29)
        ------------------------------------
        A hunt that scraped 63 sites produced **zero** addresses: the site
        probes consumed the whole email pool before a single registry call
        could run. The registry, by contrast, returned a real address for
        every domain the free triage flagged (3/3, measured live).

        So the flow is now:

          1. FREE triage (``tomba.companies.emails.count``, $0) on the top
             candidates — this tells us which domains have addresses at
             all, and it costs nothing.
          2. The registry FIRST for the domains triage flagged. This is the
             only reliable source of a real address, and it gets the email
             pool to itself.
          3. Only then the cheap site probe, for domains triage did NOT
             flag — those are the ones where the site's own contact page is
             the only hope.

        Site probes charge the TOTAL pool (not the email pool) so they can
        never starve the registry again.

        The probes run concurrently: each scrape takes 3-5s through the
        proxy, so 25 candidates fetched one after another would blow the
        hunt's wall-clock budget. Concurrency is bounded so we do not
        hammer the endpoint.
        """
        s = self._settings
        max_site_probes = int(getattr(s, "free_discovery_email_site_probes", 8) or 8)
        max_registry = int(getattr(s, "free_discovery_email_registry_max", 3) or 3)
        concurrency = int(getattr(s, "free_discovery_email_concurrency", 6) or 6)

        # Strongest ICP first: known addresses + buyer role + own website.
        def priority(cand: Candidate) -> tuple:
            blob = f"{cand.snippet} {cand.category}".lower()
            buyer = 1 if any(w in blob for w in BUYER_ROLE_WORDS) else 0
            return (-cand.known_emails, -buyer, 0 if cand.domain else 1)

        ordered = sorted(candidates, key=priority)
        targets = [c for c in ordered if c.domain][:max_site_probes]
        if not targets:
            return

        sem = asyncio.Semaphore(max(1, concurrency))

        # ── Step 1: FREE triage on every target ──────────────────────────
        # $0 per call and it tells us exactly who the registry can serve.
        async def triage(cand: Candidate) -> None:
            async with sem:
                cand.known_emails = cand.known_emails or await self._email_triage(cand.domain)

        await asyncio.gather(*(triage(c) for c in targets), return_exceptions=True)

        # ── Step 2: registry first, for the domains triage flagged ───────
        # This runs BEFORE any site scrape so the email pool is spent on
        # the only source that reliably yields an address.
        registry_targets = [c for c in targets if c.known_emails][:max_registry]
        for cand in registry_targets:
            reg_mails = await self._emails_from_registry(cand.domain)
            if reg_mails:
                cand.email = reg_mails[0]
                cand.emails = reg_mails
                cand.snippet = _headline(f"{cand.snippet} Known contact e-mail: {reg_mails[0]}.")

        resolved = {c.domain for c in targets if c.email}

        # ── Step 3: cheap site probe for the rest ────────────────────────
        # Only domains the triage did NOT flag — for those the site's own
        # contact page is the remaining hope.
        async def probe(cand: Candidate) -> None:
            """Cheap path: scrape the site."""
            async with sem:
                mails = await self._emails_from_website(cand.domain)
                if mails:
                    cand.email = mails[0]
                    cand.emails = mails
                    cand.snippet = _headline(f"{cand.snippet} Contact e-mail: {mails[0]}.")

        pending = [c for c in targets if c.domain not in resolved]
        await asyncio.gather(*(probe(c) for c in pending), return_exceptions=True)

    async def _guard(self, coro, label: str) -> list[Candidate]:
        """Run a source, swallowing its failures so one bad source cannot
        take down the whole hunt."""
        try:
            return await coro
        except Exception as exc:
            logger.warning("[FreeDiscovery] source %s failed: %s", label, exc)
            return []

    @staticmethod
    def _fragments_for(keyword: str) -> list[str]:
        """Search fragments for the structured company search.

        Derived from the hunt keyword, so the same code searches for any
        product. For ``"ionic cleanse foot bath machine"`` this gives
        ``["ionic cleanse foot bath", "ionic cleanse foot", "foot bath"]``.

        The structured endpoint matches a company's own *description* text,
        so the fragment must be the product phrase — never the buyer role
        ("distributor") and never the generic noun ("machine").
        """
        kw = (keyword or "").lower().strip()
        if not kw:
            return list(COMPANY_SEARCH_FRAGMENTS[:4])

        phrases = _keyword_phrases(kw)
        # Keep the fragments that carry at least two product words — those
        # are the ones that actually discriminate in a description field.
        out = [p for p in phrases if len(p.split()) >= 2]
        if not out:
            out = phrases[:1]
        # A known device fragment that literally appears in the keyword is
        # the highest-precision filter there is — put it first.
        known = [f for f in COMPANY_SEARCH_FRAGMENTS if f in kw]
        merged = known + [p for p in out if p not in known]
        return merged[:4] or list(COMPANY_SEARCH_FRAGMENTS[:4])


def _company_from_title(title: str, host: str) -> str:
    """Best-effort company name from a SERP title."""
    if not title:
        return host
    name = re.split(r"\s+[|\-–—:]\s+|\s+-\s+", title)[0].strip()
    name = re.sub(r"\s*[-|]\s*(amazon|ebay|alibaba|aliexpress).*$", "", name, flags=re.I).strip()
    return name or host


def _phone_from_extensions(extensions: Any) -> str:
    """Pull a phone number out of a Google Maps row's extensions blob."""
    if not extensions:
        return ""
    if isinstance(extensions, dict):
        for key in ("phone", "phone_number", "telephone"):
            value = extensions.get(key)
            if value:
                return str(value)
        for value in extensions.values():
            if isinstance(value, str) and re.fullmatch(r"\+?[\d\s\-().]{7,}", value):
                return value.strip()
    elif isinstance(extensions, list):
        for item in extensions:
            text = str(item)
            if re.fullmatch(r"\+?[\d\s\-().]{7,}", text):
                return text.strip()
    return ""


# The module-level logger is resolved lazily so importing this module never
# depends on the logging configuration being initialised yet.
import logging  # noqa: E402
logger = logging.getLogger("ai_hunter.free_discovery")
