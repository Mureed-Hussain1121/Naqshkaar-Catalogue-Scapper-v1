"""Habitt adapter (https://habitt.com, a Shopify store).

What was verified on the live site (see docs/recon_habitt.md):
  * collection (category) pages list products as links like
    /collections/<collection>/products/<handle>; the canonical product URL is /products/<handle>
  * product page <head> carries OpenGraph/product meta: product:price:amount, product:price:currency,
    og:price:standard_amount (price before discount), product:availability,
    product:retailer_item_id (SKU), og:image, og:title ("Name - Habitt")
  * the page body has an "About the Product" block: a description followed by a "Product Details"
    list of "Key: value" lines, including dimensions such as
    "2 Seater Dimensions: 48 L × 30 W × 36 H Inches"
  * gallery images are served from /cdn/shop/... with a width parameter

Nothing here cleans data: values are returned as found; catalogue.cleaning does the rest.
"""

from __future__ import annotations

import re

from catalogue.adapters.shopify import ShopifyAdapter
from catalogue.cleaning.text import clean_text

_ABOUT_START = re.compile(r"^\s*about the product\s*$", re.I | re.M)
_ABOUT_END = re.compile(
    r"^\s*(?:delivery information|delivery\s*(?:&|and)\s*shipping|returns,?\s*exchanges.*|disclaimer)\s*$",
    re.I | re.M,
)
_KEY_VALUE = re.compile(r"^\s*[-•*·]?\s*(?P<key>[^:\n]{2,60}?)\s*:\s*(?P<value>\S.*)$")


class HabittAdapter(ShopifyAdapter):
    store_slug = "habitt"
    main_selector = "#site-main"

    def about_section(self, main_text: str) -> str | None:
        """Text between the 'About the Product' heading and the delivery/returns blocks."""
        start = _ABOUT_START.search(main_text)
        if not start:
            return None
        rest = main_text[start.end() :]
        end = _ABOUT_END.search(rest)
        section = rest[: end.start()] if end else rest
        return section.strip() or None

    def description_from(self, section: str | None) -> str | None:
        if not section:
            return None
        lines = section.split("\n")
        if lines and lines[0].strip().lower() == "description":
            lines = lines[1:]  # drop the 'Description' label
        return clean_text("\n".join(lines))

    def spec_table(self, section: str | None) -> dict[str, str]:
        """'Key: value' lines of the Product Details list ('2 Seater Dimensions: 48 L x ...')."""
        spec: dict[str, str] = {}
        for line in (section or "").split("\n"):
            m = _KEY_VALUE.match(line)
            if not m:
                continue
            key, value = m.group("key").strip(), m.group("value").strip()
            if key.lower() in {"note", "disclaimer", "description"} or key in spec:
                continue
            spec[key] = value
        return spec
