"""Interwood adapter (https://interwood.pk, a Shopify store), read through the Storefront API.

What was seen in real answers on 2026-12-20 (docs/recon_interwood.md): the description has an "About this
item" list, then "Specifications" with sizes in inches, in many spellings:

    Size: 75 W | 82 D | 48 H (Inches)          1-Seater Size: 46 W | 44 D | 30 H (Inches)
    Bed (inches): 74.5 W | 83 D | 35 H         Dresser: (inches) 39 W | 18 D | 32 H
    CHAISE LOUNGE: 72 W | 40 D I 35 H (Inches)

A bed's page also lists the matching bedside table, dresser and mirror. Each size line keeps the name of
the piece it is for, taken from the line itself or from the heading above it, so that cleaning can tell
them apart. Values stay as found.
"""

from __future__ import annotations

import re

from catalogue.adapters.shopify import ShopifyAdapter
from catalogue.cleaning.text import clean_text

_LINE = re.compile(r"^\s*[-•*·]?\s*(?P<key>[^:\n]{2,60}?)\s*:\s*(?P<value>\S.*)$")
# two or three "74.5 W" / "66″ L" next to each other
_SIZE = re.compile(r"\d\s*[″\"”]?\s*[WDHL]\b.{0,12}?\d\s*[″\"”]?\s*[WDHL]\b", re.I)
_PLAIN_KEY = re.compile(r"^(?:overall\s+)?(?:sizes?|dimensions?)\b", re.I)


class InterwoodAdapter(ShopifyAdapter):
    store_slug = "interwood"

    def about_section(self, main_text: str) -> str | None:
        return None  # its page layout has not been read: the API gives the same text

    def description_from(self, section: str | None) -> str | None:
        """The text without its size lines: those are in the spec table, with their piece's name."""
        lines = [x for x in (section or "").split("\n") if not _SIZE.search(x)]
        return clean_text("\n".join(lines))

    def spec_table(self, section: str | None) -> dict[str, str]:
        spec: dict[str, str] = {}
        heading = ""
        for line in (section or "").split("\n"):
            m = _LINE.match(line)
            if not m:
                # "Valen 2.0 Bedside Table": the piece whose lines follow
                text = line.strip()
                if (
                    3 <= len(text) <= 60
                    and not text.endswith((".", "!"))
                    and not _SIZE.search(text)
                ):
                    heading = text
                continue
            key, value = m.group("key").strip(), m.group("value").strip()
            if _SIZE.search(value):
                if _PLAIN_KEY.match(key) and heading and spec:
                    key = f"{heading} {key}"
                elif not re.search(r"size|dimension", key, re.I):
                    key = f"{key} Size"
            same, n = key, 1
            while key in spec and spec[key] != value:
                n += 1
                key = f"{same} ({n})"
            spec[key] = value
        return spec
