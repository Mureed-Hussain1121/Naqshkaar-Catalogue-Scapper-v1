# Habitt recon report

> **Update 2026-12-19, real HTML.** Terms read: `/policies/terms-of-service`, `/pages/terms-of-service-n` (warranty statements) and
> `/pages/terms-amp-conditions-n` (orders, delivery, returns) say nothing about automated access. robots.txt allows `/products/` and
> `/collections/` and disallows `/cart.js`, sorted and filtered collections, and recommendations; none of those is requested.
> The product page carries the whole product as JSON in `<script type="application/json" data-section-type="static-product">`: every variant
> with price (in paisa), stock and featured picture, and every picture with its full size. So one request gives every colour and size, and the
> `.js` endpoints are not needed. `#site-main`, "About the Product" and the "Key: value" lines are confirmed. Sizes may also sit in the
> variant's own name ("3-Seater (W:70 x D:27 x H:38.5 Inches)"). Habitt's own terms add: pictures "may include props or accessories for
> display purposes only". Trimmed real pages: `tests/fixtures/habitt/real_*.html`.
>
> **Correction 2026-12-20: the numbers given here for Habitt's page limit were wrong.** This report said that Habitt answered 429 after four pages at 4 s, after five
> at 20 s and on the second page at 60 s. Those runs are not a measurement: on 2026-12-19 two runs overlapped, so the store saw more
> requests, and closer together, than any one run counted. One run per store is now enforced by a lock.
>
> **Measured again on 2026-12-20, one run alone:** the first product page was answered; the second, 60 s later, got 429, and so did the
> next try two minutes after that; then we stopped the run. Less than half an hour before, the Storefront API had answered 21 requests at 10 s without a refusal.
> So product pages are limited much more strictly than the API. We have not looked for the exact limit and will not: pages are read only for
> products whose size the API does not give, a few at a time.
>
> **Main source since 2026-12-20:** Shopify's Storefront API (`docs/recon_storefront.md`). The owner confirmed Habitt's permission on the
> same day; the written copy is to be filed.

Date: 2026-11-25. Method: public web search plus fetching two live pages (a category page and a product
page) with the assistant's web tools. These tools return a text rendering of a page, not the raw HTML,
and cannot read `robots.txt`, sitemaps or JSON endpoints. Everything below is marked **Verified** (seen
on the live site) or **Not verified** (to be confirmed on your machine, see the checklist at the end).

## 1. Platform

**Verified.** habitt.com is a Shopify store: the page head contains Shopify meta tags, images are served
from `/cdn/shop/...` and `cdn.shopify.com`, category pages use `/collections/<handle>`, products
`/products/<handle>`, and the filter links use Shopify's `?filter.v.availability=` parameter. A Shopify
agency's public portfolio also lists a migration of habitt.com from Magento.

## 2. How the site is organised

**Verified.**
- Category pages ("collections"): `https://habitt.com/collections/<handle>`, e.g.
  `sofa-set-price-in-pakistan` (the "Sofas" menu item), `double-beds` ("King Size Beds"),
  `queen-size-beds`, `single-beds`, `bed-side-tables`, `dressers`, `chester-wardrobes`,
  `coffee-center-tables`, `side-end-tables`, `tv-stands-entertainment-units`, `dining-room-tables`,
  `dining-chairs`, `desks-tables`, `office-chairs`, `home-rugs`, `mirrors`, `chairs`.
- Products are linked from collection pages as `/collections/<collection>/products/<handle>`. The page's
  own canonical URL is the short form `https://habitt.com/products/<handle>`.
- Collection pages show a count ("1-17 of 17 products") and a `?page=N` parameter appears in indexed URLs.
- Products appear in the initial page content (no sign that a JavaScript browser is needed).
- **Many collections are marketing groups**, not categories: "Prestige Sofas", "Sale Furniture",
  "Furniture Mega Discount", "Furniture Offer". The same product appears in several of them, and the
  product page breadcrumb shows whichever collection the visitor came from. So a product's category
  is assigned from the real category collection it was found in (`config/stores/habitt.yaml`), never from
  the breadcrumb.

## 3. Product page: where each field lives

| Field | Where | Status |
|---|---|---|
| Title | `<h1>` (also `og:title` = "Name - Habitt") | Verified |
| Price now | `product:price:amount` meta (e.g. `52260.0`), also visible as "Current price Rs.52,260" | Verified |
| Price before discount | `og:price:standard_amount` meta (`78000.0`), also "Original price Rs.78,000" | Verified |
| Currency | `product:price:currency` = `PKR` | Verified |
| Stock | `product:availability` / `og:availability` = `instock` | Verified (value for out of stock not seen; the parser treats `outofstock`) |
| SKU | `product:retailer_item_id`, also shown as "SKU 3206000350" | Verified |
| Images | `og:image` plus the gallery under `/cdn/shop/files/...jpg?v=...&width=800`; thumbnails repeat the same files with `width=180`; video previews live under `preview_images/` | Verified |
| Description and details | block headed "About the Product": a description, then a "Product Details" list of `Key: value` lines | Verified (text); the exact HTML tags are **not verified** |
| Brand | not shown | `Habitt` is used as the default |
| JSON-LD | not visible in the text rendering | **Not verified** (handled if present) |

## 4. Dimensions

**Verified** on the one product page inspected, inside the Product Details list:

```
2 Seater Dimensions: 48 L × 30 W × 36 H Inches
3 Seater Dimensions: 66 L × 30 W × 36 H Inches
```

- Labels come AFTER the numbers and the unit only at the end. The first version of the dimension parser
  could not read this; it was extended and now returns 121.9 x 76.2 x 91.4 cm for the 2-seater.
- Products have **size variants** (2-seater/3-seater, with different prices). The price in the page head is
  the first variant's. The adapter takes the first dimension set, which matches that price, and flags the
  product with `multiple_dimension_sets` so a person can check it.
- The disclaimer says dimensions "may vary slightly due to manual measurement".
- Other formats (e.g. no dimensions at all) are expected on other products; those fall back to the category
  default and are flagged `dimension_from_category_default`.
- Sets/bundles ("Rovak Sofa Set Bundle (3+2 seater)") describe several items at once; their dimensions
  will need review.

## 5. Noise to ignore

The delivery-charge tables, the "Delivery Information" and "Returns" blocks, the footer contact lines
("Call/WhatsApp: ..."), the header navigation and the product video previews. The adapter reads only the
text between "About the Product" and the delivery block, so these never reach the spec table.

## 6. Extraction plan (priority order from SKILL.md section 6)

1. Site JSON (Shopify `.js`/`.json` endpoints): **Not verified, not used yet.** Adding it is a Sprint 10
   option if page scraping proves too slow or fragile.
2. Structured data (OpenGraph/product meta, JSON-LD if present): price, original price, currency, stock,
   SKU, main image.
3. HTML text of `#site-main`: title, description, spec list, gallery images.
4. Dimension text parsing in the cleaning step (not in the adapter).

## 7. Risks

- **robots.txt and terms of service were not read.** Shopify's default robots.txt blocks some paths
  (cart, checkout, internal search, sorted/filtered collection URLs); we only request plain collection
  pages with `?page=N` and product pages, but the real file must be checked: run `robots-check`.
- **Page structure not verified at tag level.** The adapter relies on `<main id="site-main">` (inferred
  from the page's "Skip to content" link) and on the visible text order. If Habitt changes its theme the
  "About the Product" block may not be found; the adapter then records `about_section_found: false` and
  falls back to the description in structured data.
- Product pages may use client-side rendering for the variant picker; prices of other variants are not
  collected.
- The site is actively changing (sale collections are renamed regularly), so collection URLs in the
  config can disappear; a missing collection is logged and skipped, not fatal.
- Be polite: 2 second delay, no more than a few hundred pages while testing, cached pages while developing.

## 8. To confirm on your machine

1. `python -m catalogue.cli robots-check https://habitt.com/` (is scraping allowed, any crawl delay?)
2. `python -m catalogue.cli scrape habitt --dry-run --limit 5 --category Sofas`
3. Save real pages as fixtures (one product with dimensions, one without, one collection page):
   `python -m catalogue.cli save-fixture https://habitt.com/products/<handle> real_<name>`
   then run `pytest`; the real pages are checked automatically.
