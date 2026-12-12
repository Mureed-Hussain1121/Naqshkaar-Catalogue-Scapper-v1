"""Read product data that stores embed for search engines (JSON-LD, microdata, OpenGraph).

Priority is JSON-LD, then microdata, then OpenGraph. Each later source only FILLS GAPS: it
never overwrites a value found by an earlier source. Values are returned as found (strings);
cleaning happens later in `catalogue.cleaning`.

Adapters call `extract_structured_product(html, url)` first, and fall back to CSS selectors only
for the fields it did not provide.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import extruct

# schema.org unit codes (UN/CEFACT) -> text our dimension parser understands
_UNIT_CODES = {"CMT": "cm", "MMT": "mm", "MTR": "m", "INH": "in", "FOT": "ft"}
_DIMENSION_FIELDS = {"width": "Width", "height": "Height", "depth": "Depth", "length": "Length"}
_SOURCES = ("json-ld", "microdata", "opengraph")


@dataclass
class StructuredProduct:
    name: str | None = None
    description: str | None = None
    sku: str | None = None
    brand: str | None = None
    price_raw: str | None = None
    original_price_raw: str | None = None  # crossed-out / compare-at price, if published
    currency_raw: str | None = None
    availability_raw: str | None = None
    image_urls: list[str] = field(default_factory=list)
    category_path: list[str] = field(default_factory=list)
    spec_table: dict[str, str] = field(default_factory=dict)
    url: str | None = None
    sources: list[str] = field(default_factory=list)  # which syntaxes contributed data

    def has_data(self) -> bool:
        return bool(self.name or self.price_raw or self.image_urls)


# ---------- small helpers ----------


def _as_list(value: Any) -> list[Any]:
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def _text(value: Any) -> str | None:
    """Turn a schema.org value (str, number, {'name': ...}) into a plain string."""
    if value is None:
        return None
    if isinstance(value, dict):
        for key in ("name", "@value", "value", "url", "@id"):
            if value.get(key) not in (None, ""):
                return _text(value[key])
        return None
    if isinstance(value, list):
        for item in value:
            found = _text(item)
            if found:
                return found
        return None
    text = str(value).strip()
    return text or None


def _types(node: dict[str, Any]) -> set[str]:
    raw = node.get("@type") or node.get("type") or []
    names = {str(t).rsplit("/", 1)[-1].rsplit(":", 1)[-1].lower() for t in _as_list(raw)}
    return {n for n in names if n}


def _walk(node: Any):
    """Yield every dict inside a JSON-LD structure (handles @graph and nesting)."""
    if isinstance(node, dict):
        yield node
        for value in node.values():
            yield from _walk(value)
    elif isinstance(node, list):
        for item in node:
            yield from _walk(item)


def _images(value: Any) -> list[str]:
    urls: list[str] = []
    for item in _as_list(value):
        if isinstance(item, dict):
            url = _text(item.get("url") or item.get("contentUrl") or item.get("@id"))
        else:
            url = _text(item)
        if url and url not in urls:
            urls.append(url)
    return urls


def _quantity_text(label: str, value: Any) -> str | None:
    """schema.org QuantitativeValue -> 'Width: 200 cm' (or None)."""
    if isinstance(value, dict):
        number = _text(value.get("value"))
        unit = _text(value.get("unitCode")) or _text(value.get("unitText")) or ""
        unit = _UNIT_CODES.get(unit.upper(), unit)
        if number:
            return f"{label}: {number} {unit}".strip()
        return None
    text = _text(value)
    return f"{label}: {text}" if text else None


def _offer_fields(offers: Any) -> dict[str, str | None]:
    """Price, currency and availability from Offer / AggregateOffer / list of offers."""
    best: dict[str, str | None] = {"price": None, "currency": None, "availability": None}
    for offer in _as_list(offers):
        if not isinstance(offer, dict):
            continue
        spec = offer.get("priceSpecification")
        spec = spec[0] if isinstance(spec, list) and spec else spec
        spec = spec if isinstance(spec, dict) else {}
        price = (
            _text(offer.get("price"))
            or _text(spec.get("price"))
            or _text(offer.get("lowPrice"))  # AggregateOffer: the 'from' price
        )
        if price and not best["price"]:
            best["price"] = price
            best["currency"] = _text(offer.get("priceCurrency")) or _text(spec.get("priceCurrency"))
        if not best["availability"]:
            best["availability"] = _text(offer.get("availability"))
        if best["price"] and best["availability"]:
            break
    return best


# ---------- per-syntax extraction ----------


def _from_schema_node(node: dict[str, Any]) -> StructuredProduct:
    """Build a StructuredProduct from one schema.org Product-like dict."""
    offers = _offer_fields(node.get("offers"))
    spec: dict[str, str] = {}
    for prop in _as_list(node.get("additionalProperty")):
        if isinstance(prop, dict):
            name, value = _text(prop.get("name")), _text(prop.get("value"))
            if name and value:
                spec[name] = value
    for key, label in _DIMENSION_FIELDS.items():
        line = _quantity_text(label, node.get(key))
        if line:
            spec.setdefault(label, line.split(": ", 1)[1])
    for key in ("color", "material", "pattern"):
        value = _text(node.get(key))
        if value:
            spec.setdefault(key.capitalize(), value)

    category = node.get("category")
    category_path = (
        [c.strip() for c in category.replace(">", "/").split("/") if c.strip()]
        if isinstance(category, str)
        else [t for t in (_text(c) for c in _as_list(category)) if t]
    )
    return StructuredProduct(
        name=_text(node.get("name")),
        description=_text(node.get("description")),
        sku=_text(node.get("sku")) or _text(node.get("productID")) or _text(node.get("mpn")),
        brand=_text(node.get("brand")),
        price_raw=offers["price"],
        currency_raw=offers["currency"],
        availability_raw=offers["availability"],
        image_urls=_images(node.get("image")),
        category_path=category_path,
        spec_table=spec,
        url=_text(node.get("url")),
    )


def _product_from_nodes(nodes: list[Any]) -> StructuredProduct | None:
    """Pick the Product (or the first variant of a ProductGroup) out of JSON-LD / microdata."""
    candidates: list[dict[str, Any]] = []
    for root in nodes:
        for node in _walk(root):
            types = _types(node)
            if "product" in types or "individualproduct" in types:
                candidates.append(node)
            elif "productgroup" in types:
                variants = [v for v in _as_list(node.get("hasVariant")) if isinstance(v, dict)]
                group = _from_schema_node(node)
                if variants:
                    first = _from_schema_node(variants[0])
                    _fill_gaps(first, group)
                    return first
                return group
    for node in candidates:
        product = _from_schema_node(node)
        if product.has_data():
            return product
    return None


def _breadcrumbs(nodes: list[Any]) -> list[str]:
    for root in nodes:
        for node in _walk(root):
            if "breadcrumblist" in _types(node):
                items = [i for i in _as_list(node.get("itemListElement")) if isinstance(i, dict)]
                items.sort(key=lambda i: int(_text(i.get("position")) or 0))
                names = []
                for item in items:
                    name = _text(item.get("name")) or _text(item.get("item"))
                    if name:
                        names.append(name)
                if names:
                    return names
    return []


def _from_opengraph(og: list[dict[str, Any]]) -> StructuredProduct | None:
    for block in og:
        get = block.get
        if not (get("og:title") or get("product:price:amount")):
            continue
        return StructuredProduct(
            name=_text(get("og:title")),
            description=_text(get("og:description")),
            sku=_text(get("product:retailer_item_id")),
            price_raw=_text(get("product:price:amount")) or _text(get("og:price:amount")),
            original_price_raw=_text(get("og:price:standard_amount")),
            currency_raw=_text(get("product:price:currency")) or _text(get("og:price:currency")),
            availability_raw=_text(get("product:availability")) or _text(get("og:availability")),
            image_urls=_images(get("og:image")),
            brand=_text(get("product:brand")),
            url=_text(get("og:url")),
        )
    return None


def _fill_gaps(target: StructuredProduct, source: StructuredProduct) -> None:
    """Copy values from `source` only where `target` has none."""
    for name in ("name", "description", "sku", "brand", "price_raw", "original_price_raw",
                 "currency_raw", "availability_raw", "url"):  # fmt: skip
        if not getattr(target, name) and getattr(source, name):
            setattr(target, name, getattr(source, name))
    for name in ("image_urls", "category_path"):
        if not getattr(target, name) and getattr(source, name):
            setattr(target, name, list(getattr(source, name)))
    for key, value in source.spec_table.items():
        target.spec_table.setdefault(key, value)


# ---------- public API ----------


def extract_structured_product(html: str, url: str) -> StructuredProduct | None:
    """Return the merged product data found in `html`, or None if there is none."""
    try:
        data = extruct.extract(
            html, base_url=url, syntaxes=list(_SOURCES), uniform=True, errors="ignore"
        )
    except Exception:  # noqa: BLE001 - malformed pages must never crash a run
        return None

    json_ld = data.get("json-ld") or []
    microdata = data.get("microdata") or []
    opengraph = data.get("opengraph") or []

    result = StructuredProduct()
    for source_name, product in (
        ("json-ld", _product_from_nodes(json_ld)),
        ("microdata", _product_from_nodes(microdata)),
        ("opengraph", _from_opengraph(opengraph)),
    ):
        if product is not None and product.has_data():
            _fill_gaps(result, product)
            result.sources.append(source_name)

    if not result.category_path:
        result.category_path = _breadcrumbs(json_ld) or _breadcrumbs(microdata)

    return result if result.has_data() else None
