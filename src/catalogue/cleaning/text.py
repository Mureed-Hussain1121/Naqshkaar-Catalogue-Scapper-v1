"""Text cleaning: HTML stripping, whitespace, URLs and stock availability."""

from __future__ import annotations

import html as html_lib
import re
import unicodedata
from urllib.parse import urldefrag, urljoin, urlsplit

from bs4 import BeautifulSoup

_TAG_RE = re.compile(r"</?[a-zA-Z!][^>]*>")
_BLOCK_TAGS = ["p", "div", "li", "ul", "ol", "tr", "table", "h1", "h2", "h3", "h4", "h5", "h6"]
_INVISIBLE = dict.fromkeys(map(ord, "\u200b\u200c\u200d\u2060\ufeff\u00ad"), None)
_TITLE_MAX = 250


def _strip_html(value: str) -> str:
    soup = BeautifulSoup(value, "lxml")
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()
    for br in soup.find_all("br"):
        br.replace_with("\n")
    for tag in soup.find_all(_BLOCK_TAGS):
        tag.insert_before("\n")
        tag.append("\n")
    return soup.get_text("")


def clean_text(value: object, *, max_len: int | None = None) -> str | None:
    """Plain text from messy input: strips HTML, decodes entities, normalises unicode and
    whitespace, keeps paragraph breaks. Returns None when nothing is left."""
    if value is None:
        return None
    text = str(value)
    if _TAG_RE.search(text):
        text = _strip_html(text)
    text = html_lib.unescape(text)
    text = unicodedata.normalize("NFC", text).translate(_INVISIBLE)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    lines = [re.sub(r"[^\S\n]+", " ", line).strip() for line in text.split("\n")]
    text = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
    if not text:
        return None
    if max_len and len(text) > max_len:
        text = text[:max_len].rstrip()
    return text


def clean_title(value: object, *, max_len: int = _TITLE_MAX) -> str | None:
    """Single-line text, trimmed to a sensible length at a word boundary."""
    text = clean_text(value)
    if not text:
        return None
    text = re.sub(r"\s+", " ", text)
    if len(text) > max_len:
        cut = text[: max_len - 1]
        cut = cut.rsplit(" ", 1)[0] if " " in cut[max_len // 2 :] else cut
        text = cut.rstrip(" ,;:-") + "…"
    return text


def cap(value: str | None, length: int) -> str | None:
    """Truncate to a database column length."""
    if value is None:
        return None
    return value[:length].rstrip()


def normalize_urls(urls: list[str], base: str | None = None) -> list[str]:
    """Absolute http(s) URLs only, de-duplicated (fragment ignored), original order kept."""
    seen: set[str] = set()
    result: list[str] = []
    for raw in urls:
        if not raw or not isinstance(raw, str):
            continue
        candidate = raw.strip()
        if candidate.lower().startswith("data:"):
            continue
        absolute = urljoin(base, candidate) if base else candidate
        absolute, _ = urldefrag(absolute)
        parts = urlsplit(absolute)
        if parts.scheme not in ("http", "https") or not parts.netloc:
            continue
        if absolute not in seen:
            seen.add(absolute)
            result.append(absolute)
    return result


_OUT_OF_STOCK = re.compile(
    r"out\s*of\s*stock|outofstock|sold\s*out|soldout|unavailable|not\s+available|"
    r"discontinued|no\s+longer\s+available"
)
_IN_STOCK = re.compile(r"in\s*stock|instock|available|limitedavailability|ready\s+to\s+ship")


def parse_availability(raw: str | None) -> bool | None:
    """True = in stock, False = out of stock, None = unknown (including pre-order)."""
    if not raw:
        return None
    value = raw.strip().lower().rsplit("/", 1)[-1]  # 'https://schema.org/InStock' -> 'instock'
    if _OUT_OF_STOCK.search(value):
        return False
    if re.search(r"pre\s*-?\s*order|preorder|backorder|back\s*order", value):
        return None
    if _IN_STOCK.search(value):
        return True
    return None
