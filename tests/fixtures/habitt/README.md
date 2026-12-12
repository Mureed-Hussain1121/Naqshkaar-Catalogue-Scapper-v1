# Habitt test fixtures

**These files are SYNTHETIC.** They were written to reproduce the structure observed on live Habitt
(Shopify) pages on 2026-11-25: the exact `<head>` meta tags (`product:price:amount`,
`og:price:standard_amount`, `product:retailer_item_id`, ...), the `<main id="site-main">` block, the
"About the Product" description with its "Product Details" list, and real dimension wording such as
`2 Seater Dimensions: 48 L × 30 W × 36 H Inches`.

They are NOT copies of real pages, so the adapter must still be checked against real ones:

    python -m catalogue.cli save-fixture https://habitt.com/products/<handle> real_<name> --store habitt

Any file named `real_*.html` in this folder is picked up automatically by
`tests/test_habitt_real_fixtures.py`.

| file | purpose |
|---|---|
| product_full.html | sale price, SKU, gallery, two size variants with dimensions in inches |
| product_no_dims.html | product whose details list has no dimensions |
| product_out_of_stock.html | `outofstock`, no sale price, one dimension set |
| product_jsonld.html | JSON-LD only, no "About the Product" block, packaging size in the text |
| collection_page1/2.html, collection_empty.html | category listing, pagination, repeated products |
