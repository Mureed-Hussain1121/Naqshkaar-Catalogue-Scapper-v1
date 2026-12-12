"""URL helpers used by adapters: canonical URLs and stable fallback product IDs."""

from __future__ import annotations

import hashlib
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

_TRACKING_PARAMS = {"fbclid", "gclid", "msclkid", "mc_cid", "mc_eid", "ref", "ref_src", "_ga"}


def canonical_url(url: str) -> str:
    """Lower-case scheme/host, drop the fragment and tracking parameters, sort the query,
    and remove a trailing slash. Variant parameters (e.g. ?variant=123) are kept, because
    a different variant URL can be a different product."""
    parts = urlsplit(url.strip())
    query = sorted(
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=True)
        if not k.lower().startswith("utm_") and k.lower() not in _TRACKING_PARAMS
    )
    path = parts.path.rstrip("/") or "/"
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), path, urlencode(query), ""))


def stable_id_from_url(url: str) -> str:
    """A short, stable product ID for stores that do not expose their own SKU/ID."""
    return hashlib.sha1(canonical_url(url).encode("utf-8")).hexdigest()[:16]
