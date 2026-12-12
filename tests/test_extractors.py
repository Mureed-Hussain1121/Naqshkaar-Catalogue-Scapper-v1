import json

from catalogue.core.extractors import extract_structured_product


def page(head="", body=""):
    return f"<html><head>{head}</head><body>{body}</body></html>"


def jsonld(data):
    return f'<script type="application/ld+json">{json.dumps(data)}</script>'


URL = "https://shop.test/p/elena"


def test_json_ld_product_basic():
    html = page(
        jsonld(
            {
                "@context": "https://schema.org",
                "@type": "Product",
                "name": "Elena Sofa",
                "sku": "EL-1",
                "description": "Comfy",
                "brand": {"@type": "Brand", "name": "Habitt"},
                "image": ["https://shop.test/a.jpg", "https://shop.test/b.jpg"],
                "offers": {
                    "@type": "Offer",
                    "price": "45999",
                    "priceCurrency": "PKR",
                    "availability": "https://schema.org/InStock",
                },
            }
        )
    )
    p = extract_structured_product(html, URL)
    assert (p.name, p.sku, p.brand, p.price_raw, p.currency_raw) == (
        "Elena Sofa",
        "EL-1",
        "Habitt",
        "45999",
        "PKR",
    )
    assert p.availability_raw.endswith("InStock")
    assert p.image_urls == ["https://shop.test/a.jpg", "https://shop.test/b.jpg"]
    assert p.sources == ["json-ld"]


def test_json_ld_inside_graph_with_other_nodes():
    html = page(
        jsonld(
            {
                "@context": "https://schema.org",
                "@graph": [
                    {"@type": "WebSite", "name": "Shop"},
                    {
                        "@type": "Product",
                        "name": "Graph Chair",
                        "offers": {"price": 100, "priceCurrency": "PKR"},
                    },
                ],
            }
        )
    )
    p = extract_structured_product(html, URL)
    assert p.name == "Graph Chair" and p.price_raw == "100"


def test_offers_list_and_aggregate_offer():
    many = page(
        jsonld(
            {
                "@type": "Product",
                "name": "A",
                "offers": [
                    {"@type": "Offer", "availability": "OutOfStock"},
                    {"@type": "Offer", "price": "500"},
                ],
            }
        )
    )
    assert extract_structured_product(many, URL).price_raw == "500"
    agg = page(
        jsonld(
            {
                "@type": "Product",
                "name": "B",
                "offers": {
                    "@type": "AggregateOffer",
                    "lowPrice": "300",
                    "highPrice": "900",
                    "priceCurrency": "PKR",
                },
            }
        )
    )
    assert extract_structured_product(agg, URL).price_raw == "300"


def test_price_specification_nested():
    html = page(
        jsonld(
            {
                "@type": "Product",
                "name": "C",
                "offers": {
                    "@type": "Offer",
                    "priceSpecification": {"price": "750", "priceCurrency": "PKR"},
                },
            }
        )
    )
    p = extract_structured_product(html, URL)
    assert p.price_raw == "750" and p.currency_raw == "PKR"


def test_image_object_and_string_brand():
    html = page(
        jsonld(
            {
                "@type": "Product",
                "name": "D",
                "brand": "Interwood",
                "image": {"@type": "ImageObject", "url": "https://shop.test/x.jpg"},
            }
        )
    )
    p = extract_structured_product(html, URL)
    assert p.brand == "Interwood" and p.image_urls == ["https://shop.test/x.jpg"]


def test_product_group_uses_first_variant_and_fills_gaps_from_group():
    html = page(
        jsonld(
            {
                "@type": "ProductGroup",
                "name": "Group Sofa",
                "description": "Group desc",
                "hasVariant": [
                    {
                        "@type": "Product",
                        "name": "Sofa Grey",
                        "sku": "G1",
                        "offers": {"price": "10"},
                    }
                ],
            }
        )
    )
    p = extract_structured_product(html, URL)
    assert (p.name, p.sku, p.price_raw, p.description) == ("Sofa Grey", "G1", "10", "Group desc")


def test_breadcrumb_list_gives_category_path():
    html = page(
        jsonld(
            [
                {"@type": "Product", "name": "E", "offers": {"price": "1"}},
                {
                    "@type": "BreadcrumbList",
                    "itemListElement": [
                        {"@type": "ListItem", "position": 3, "name": "Sofas"},
                        {"@type": "ListItem", "position": 1, "name": "Home"},
                        {"@type": "ListItem", "position": 2, "name": "Living Room"},
                    ],
                },
            ]
        )
    )
    assert extract_structured_product(html, URL).category_path == ["Home", "Living Room", "Sofas"]


def test_category_string_on_product():
    html = page(jsonld({"@type": "Product", "name": "F", "category": "Living Room > Sofas"}))
    assert extract_structured_product(html, URL).category_path == ["Living Room", "Sofas"]


def test_additional_property_and_quantitative_dimensions_become_spec_table():
    html = page(
        jsonld(
            {
                "@type": "Product",
                "name": "G",
                "additionalProperty": [
                    {"@type": "PropertyValue", "name": "Material", "value": "Teak"}
                ],
                "width": {"@type": "QuantitativeValue", "value": 200, "unitCode": "CMT"},
                "height": {"@type": "QuantitativeValue", "value": 800, "unitCode": "MMT"},
                "depth": "90 cm",
                "color": "Grey",
            }
        )
    )
    spec = extract_structured_product(html, URL).spec_table
    assert spec["Material"] == "Teak" and spec["Width"] == "200 cm" and spec["Height"] == "800 mm"
    assert spec["Depth"] == "90 cm" and spec["Color"] == "Grey"


def test_microdata_product():
    html = page(
        body="""
      <div itemscope itemtype="http://schema.org/Product">
        <span itemprop="name">Micro Table</span>
        <div itemprop="offers" itemscope itemtype="http://schema.org/Offer">
          <meta itemprop="price" content="2500"/><meta itemprop="priceCurrency" content="PKR"/>
        </div></div>"""
    )
    p = extract_structured_product(html, URL)
    assert (p.name, p.price_raw, p.currency_raw, p.sources) == (
        "Micro Table",
        "2500",
        "PKR",
        ["microdata"],
    )


def test_opengraph_only_page():
    html = page(
        '<meta property="og:title" content="OG Lamp"/><meta property="og:type" content="product"/>'
        '<meta property="og:image" content="https://shop.test/l.jpg"/>'
        '<meta property="product:price:amount" content="1200"/>'
        '<meta property="product:price:currency" content="PKR"/>'
    )
    p = extract_structured_product(html, URL)
    assert (p.name, p.price_raw, p.currency_raw, p.image_urls) == (
        "OG Lamp",
        "1200",
        "PKR",
        ["https://shop.test/l.jpg"],
    )
    assert p.sources == ["opengraph"]


def test_later_sources_only_fill_gaps_never_overwrite():
    html = page(
        jsonld({"@type": "Product", "name": "LD Name", "offers": {"price": "100"}})
        + '<meta property="og:title" content="OG Name"/><meta property="og:description" content="OG desc"/>'
        '<meta property="product:price:amount" content="999"/>'
        '<meta property="og:image" content="https://shop.test/og.jpg"/>'
    )
    p = extract_structured_product(html, URL)
    assert p.name == "LD Name" and p.price_raw == "100"  # JSON-LD wins
    assert p.description == "OG desc" and p.image_urls == [
        "https://shop.test/og.jpg"
    ]  # gaps filled
    assert p.sources == ["json-ld", "opengraph"]


def test_invalid_json_ld_is_ignored_not_fatal():
    html = page(
        '<script type="application/ld+json">{ not json </script>'
        '<meta property="og:title" content="Fallback"/>'
    )
    assert extract_structured_product(html, URL).name == "Fallback"


def test_no_product_data_returns_none():
    assert extract_structured_product(page(body="<p>About us</p>"), URL) is None
    assert extract_structured_product("", URL) is None
    assert (
        extract_structured_product(page(jsonld({"@type": "Organization", "name": "Shop"})), URL)
        is None
    )


def test_habitt_style_opengraph_gives_price_original_price_sku_and_availability():
    """Meta tags exactly as seen on a real Habitt (Shopify) product page."""
    html = page(
        '<meta property="og:title" content="Osborne Sofa - Habitt"/><meta property="og:type" content="product"/>'
        '<meta property="og:image" content="https://habitt.com/cdn/shop/files/20.jpg?v=1"/>'
        '<meta property="og:availability" content="instock"/>'
        '<meta property="og:price:standard_amount" content="78000.0"/>'
        '<meta property="product:price:amount" content="52260.0"/>'
        '<meta property="product:price:currency" content="PKR"/>'
        '<meta property="product:retailer_item_id" content="3206000350"/>'
        '<meta property="product:availability" content="instock"/>'
    )
    p = extract_structured_product(html, "https://habitt.com/products/osborne-sofa-hld-24-1")
    assert (p.name, p.price_raw, p.original_price_raw, p.currency_raw) == (
        "Osborne Sofa - Habitt",
        "52260.0",
        "78000.0",
        "PKR",
    )
    assert (p.sku, p.availability_raw) == ("3206000350", "instock")
    assert p.image_urls == ["https://habitt.com/cdn/shop/files/20.jpg?v=1"]
