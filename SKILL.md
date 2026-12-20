---
name: catalogue-scraper
description: Build and maintain the product-catalogue scraper for our interior-design FYP. Use this skill whenever the task involves scraping furniture/product data from retailer websites (Habitt and others), cleaning or normalising scraped fields (price, dimensions, categories), storing products in PostgreSQL, recording product image links, writing a store adapter, or checking catalogue data quality. Use it even if the user only says "scraper", "catalogue", "adapter", "products table" or "scraped data".
---

# Catalogue Scraper — Project Skill

## 1. Project context (read first)

Our final-year project is an **interior-design web application**. Users place furniture in a 2D/3D room. This skill covers **only the catalogue data layer**: the scraper that fills our product database.

How the catalogue is used downstream:

- Products are **scraped from retailer websites** (first: Habitt; more stores later) and stored in **PostgreSQL**.
- Every product keeps its **retailer URL** (`product_url`). In the app, the "Buy" button opens that URL on the real store. We never sell anything ourselves.
- Product **images** are recorded as links to the store's own pictures. The scraper downloads none of them. The 3D studio downloads the few a person picks for generation, and publishes ONE thumbnail per product to **Supabase Storage**, where the app reads it.
- A **separate 3D pipeline** (built later, not part of this skill) reads our products and images by product `id`, generates GLB models, and writes `model3d_url` / `model_status` back. The scraper only has to leave good data for it.
- The design environment scales each product to its **real dimensions**, so correct `width_cm / depth_cm / height_cm` matter a lot.

This is a long-running project, not a one-off demo. Prefer maintainable, tested, re-runnable code over quick hacks.

## 2. Scope

**In scope**
- Scraping product listing pages and product pages from multiple stores through a shared engine plus one adapter per store.
- Cleaning and normalising: price, dimensions (to cm), text, category mapping, deduplication.
- Validation and data-quality flags (confidence, `needs_review`).
- Saving raw and clean data in PostgreSQL (upsert, change detection, discontinued products).
- Recording each product's image links, in order, with the first as the main picture.
- CLI to run scrapes, run logs, health checks, data-quality report.
- Unit tests using saved HTML/JSON fixtures.

**Out of scope (do not build, do not scaffold)**
- 3D generation, GLB handling, 3D storage.
- The REST API, frontend, catalogue panel, design environment.
- User accounts, carts, payments, recommendations.
- Anything not listed under "In scope".

If a task seems to need something out of scope, stop and ask.

## 3. Tech stack (fixed unless the user changes it)

| Concern | Choice |
|---|---|
| Language | Python 3.11+ |
| HTTP | `httpx` (sync is fine), with retry and delay |
| HTML parsing | `selectolax` (use the `selectolax.lexbor` engine; the old one was removed in 1.0) or `beautifulsoup4` + `lxml` |
| JS-rendered pages | `playwright`, **only** for stores that need it |
| Structured data | `extruct` (JSON-LD / microdata / OpenGraph) |
| Models and validation | `pydantic` v2 |
| Database | PostgreSQL 17 in Docker (named volume) |
| DB access | `SQLAlchemy 2.x` + `psycopg` (v3), migrations with `Alembic` |
| CLI | `typer` |
| Config | `pydantic-settings` reading `.env` |
| Tests | `pytest`, fixtures stored under `tests/fixtures/<store>/` |
| Lint/format | `ruff` |

Secrets (the database URL) live only in `.env`, which is git-ignored. Provide `.env.example`.

## 4. Repository layout

```
catalogue-scraper/
├── SKILL.md
├── docker-compose.yml            # postgres only
├── .env.example
├── pyproject.toml
├── alembic/                      # migrations
├── src/catalogue/
│   ├── config.py                 # settings from .env
│   ├── db/
│   │   ├── models.py             # SQLAlchemy tables
│   │   ├── session.py
│   │   └── repository.py         # upsert, queries
│   ├── schema.py                 # pydantic: RawProduct, CleanProduct
│   ├── core/
│   │   ├── fetcher.py            # httpx, retries, delay, robots, cache
│   │   ├── extractors.py         # JSON-LD / microdata / OG helpers
│   │   ├── runner.py             # orchestrates discover → fetch → extract → clean → save
│   │   └── logging.py
│   ├── adapters/
│   │   ├── base.py               # BaseAdapter interface
│   │   ├── habitt.py             # only Habitt-specific code
│   │   └── registry.py
│   ├── cleaning/
│   │   ├── price.py
│   │   ├── dimensions.py
│   │   ├── text.py
│   │   ├── categories.py         # store category → our category tree
│   │   └── validate.py
│   ├── cli.py
│   ├── reports.py                # quality report (Sprint 6)
│   ├── sampling.py               # sample-check and accuracy scoring (Sprint 6)
│   └── datadict.py               # generates docs/data_dictionary.md (Sprint 6)
├── config/
│   ├── stores/habitt.yaml        # base URL, delay, seed category URLs, flags
│   ├── category_map/habitt.yaml  # store category → our category
│   └── category_defaults.yaml    # fallback dimensions per subcategory
├── docs/                         # pipeline.md, data_dictionary.md (generated), recon_<store>.md
└── tests/
    ├── fixtures/habitt/
    └── ...
```

Adding a new store must mean: **one adapter file + one store config + one category-map file + fixtures**. It must not require changes to `core/`, `cleaning/` or `db/`. If it does, the core is wrong; fix the core.

## 5. Pipeline stages

```
discover URLs → fetch → save raw → extract → clean/normalise → validate → upsert product
                                                         └→ record image links
```

1. **Discover**: adapter yields product URLs from category pages/sitemap, following pagination.
2. **Fetch**: shared fetcher. Polite delay, retries with backoff, identifiable User-Agent, `robots.txt` respected, optional on-disk cache of responses for development.
3. **Save raw**: store the extracted raw record (JSONB) plus content hash in `raw_products`. Cleaning can then be re-run without re-scraping.
4. **Extract**: adapter returns a `RawProduct` (strings as found on the page).
5. **Clean/normalise**: shared `cleaning/` modules produce a `CleanProduct`.
6. **Validate**: reject records missing essentials; flag suspicious ones.
7. **Upsert**: insert or update by `(store_id, source_product_id)`.
8. **Images**: record the product's image links in `product_images` (nothing is downloaded).

## 6. Adapter contract

```python
class BaseAdapter(Protocol):
    store_slug: str

    def discover_product_urls(self, fetcher, *, limit: int | None = None) -> Iterator[str]: ...
    def extract(self, url: str, fetcher) -> RawProduct: ...
```

Rules for adapters:

- A store's own category pages ("collections") are listed in `config/stores/<store>.yaml` together with the name of OUR category for each. The adapter hands that name to the cleaner as `category_path`, because breadcrumbs often name marketing groups ("Sale", "Prestige") instead of real categories.
- Adapters only **find and extract**. They never clean, convert units or touch the database.
- Extraction order, using the first method that gives the field:
  1. The site's own JSON endpoint/API (check the browser Network tab).
  2. JSON-LD / microdata / OpenGraph (`extruct`).
  3. CSS/XPath selectors.
  4. For dimensions only: regex over the description/title (done in `cleaning/dimensions.py`, not in the adapter).
- Do not hard-code assumptions about a store's platform. Inspect the site first and record findings in `config/stores/<store>.yaml` comments.
- Return raw strings as seen. Include `source_product_id` (store SKU/ID if available, otherwise a stable hash of the canonical URL).

`RawProduct` fields: `store_slug, source_url, source_product_id, title, price_raw, currency_raw, description, brand, category_path (list of strings), image_urls (list), spec_table (dict of label→value), availability_raw, extra (dict)`.

## 7. Database schema (PostgreSQL)

Use migrations; never edit tables by hand.

```
stores
  id, slug (unique), name, base_url

categories                       -- OUR category tree
  id, name, slug (unique), parent_id (self-FK), placement_type
                                  -- floor | wall | ceiling | surface  (surface = sits on another object)

store_category_map
  store_id, store_category_path (text), category_id

category_defaults                -- fallback sizes per subcategory
  category_id (PK), width_cm, depth_cm, height_cm

raw_products
  id, store_id, source_product_id, source_url, payload (jsonb),
  content_hash, fetched_at

products
  id (PK, used by the 3D pipeline), store_id, source_product_id, source_url,
  title, description, brand,
  category_id, style, color, material,
  price NUMERIC(12,2), currency (default 'PKR'), in_stock,
  width_cm, depth_cm, height_cm,
  dimension_source      -- scraped_spec | parsed_text | category_default | manual
  dimension_confidence  -- high | medium | low
  needs_review BOOLEAN, review_reasons TEXT[],
  placement_type,
  product_url,                   -- retailer link used by the Buy button
  attributes JSONB,              -- extra store-specific fields
  is_active BOOLEAN,             -- false when product disappeared from store
  model3d_url, model_status, needs_model_refresh,   -- owned by the 3D pipeline, see §12
  first_seen_at, last_scraped_at, updated_at
  UNIQUE (store_id, source_product_id)

product_images
  id, product_id, source_url, position, is_primary, source_url_hash
  UNIQUE (product_id, source_url_hash)

scrape_runs
  id, store_id, started_at, finished_at, status,
  urls_found, products_new, products_updated, products_unchanged,
  products_failed, products_flagged, notes
```

Indexes: `products(category_id)`, `products(store_id)`, `products(price)`, `products(needs_review)`, GIN on `products.attributes`, and a text-search index on `title` (e.g. `pg_trgm`).

## 8. Cleaning and normalisation rules

### 8.1 Price
- Strip currency symbols, "Rs.", "PKR", thousands separators, whitespace; convert to `Decimal`.
- If a sale price and original price both exist, store the **current selling price** in `price` and the original in `attributes.original_price`.
- No price or price ≤ 0 → record is invalid (fail with a logged reason).

### 8.2 Dimensions → always centimetres
- Parse from, in priority order: structured spec table → description text → title.
- Accept units: `mm, cm, m, in, inch, inches, "` and `ft`. Convert to cm, round to 1 decimal.
- Accept formats such as `200 x 90 x 80 cm`, `200*90*80`, `L200 W90 H80`, `W: 200cm D: 90cm H: 80cm`, `78.7in`, `6ft`.
- **Labelled values beat positional ones.** For unlabelled `A x B x C`, assume L × W × H.
- Axis mapping for our columns:
  - `width_cm` = longest horizontal side (left-right) → usually "Length" or "Width"
  - `depth_cm` = front-to-back → usually "Depth" or "Width" when a length also exists
  - `height_cm` = vertical
- Ignore packaging/carton dimensions and weights.
- Record `dimension_source` and `dimension_confidence`:
  - `high`: all three axes from a structured spec field
  - `medium`: all three axes parsed from description/title text
  - `low`: any axis filled from `category_defaults`, or only some axes found
- Missing axes are filled from `category_defaults` for that subcategory, with `dimension_source='category_default'`, `confidence='low'`, `needs_review=true`.
- **Sanity check:** a value outside 0.4× to 2.5× of the category default, or any value outside 0.5–600 cm (0.5 and not 5, because rugs and mirrors are only a few cm thick), adds a `dimension_out_of_range:<axes>` review reason, sets `needs_review=true` and forces `dimension_confidence='low'`. Never silently "fix" an explicit value.
- **Unit-less numbers:** if the text gives no unit (and no hint such as "Dimensions (cm):"), compare cm, mm and inches against the category's usual size and keep the interpretation that fits best (ties keep cm). Add `dimension_unit_assumed_cm`, `dimension_unit_guessed_mm` or `dimension_unit_guessed_inches`, and lower `dimension_confidence` by one level.
- **Qualified sizes are not overall sizes:** seat/leg/arm/back/drawer/mattress/frame heights, and anything labelled package/packaging/carton/shipping, are ignored.
- **Other reason codes:** `dimension_from_category_default:<axes>`, `dimensions_missing:<axes>`, `dimension_range_value` (ranges such as 100-110 cm use the lower value), `multiple_dimension_sets` (the first set is used), `dimension_conflict`, `dimension_axes_ambiguous`.
- Never overwrite a product whose `dimension_source = 'manual'`.

### 8.3 Text
- Strip HTML, collapse whitespace, normalise unicode, trim titles to a sensible length.
- Keep `description` as plain text.
- Extract `color`, `material`, `style` when clearly present in spec table; otherwise leave `NULL` (do not guess).

### 8.4 Categories
- Map each store's category path to **our** category tree through `config/category_map/<store>.yaml` and the `store_category_map` table.
- Unmapped categories are not dropped: store the product with `category_id = NULL`, add `review_reasons: ['unmapped_category']`, and log the unmapped path so we can extend the map.
- `placement_type` comes from our category (not from the store).
- **Stores list other things in a collection** (Habitt shows "Arlo Chair" in its Sofas grid). Each leaf in `config/categories.yaml` has `keywords`: the words a title uses for it. When a title names another category and none of its own, the product keeps the collection's category but gets `category_conflict:<suggested slug>` and `needs_review`. Words a whole family shares (`chair`, `table`) are listed in every member, so "Zen Chair" in Office Chairs is never flagged. Never re-file a product silently.
- A person fixes a category with `set-category <id> <slug>`, which sets `category_source = 'manual'`. Scraping and reclean then pass that category INTO cleaning (`clean(..., category_override=...)`), so placement and default sizes follow it, and never overwrite it.

### 8.5 Deduplication
- Unique key is `(store_id, source_product_id)`.
- Every colour and size is its own product (`<handle>~<variant id>`, link `?variant=<id>`), joined by `line_id`. A product without variants keeps its handle as its id.

### 8.6 Validation (hard vs soft)
- **Hard fail** (record rejected, logged): no title, no price, no product URL, no usable image.
- **Soft flag** (record saved with `needs_review=true` and reasons): low-confidence dimensions, out-of-range values, unmapped category, missing description.

## 9. Images

The scraper **records where each picture is; it never downloads, copies or uploads one.** (Until
version 1.1 every picture was copied to Cloudinary. That was removed: the app serves thumbnails from
Supabase Storage, so a second image store had no reader.)

- `product_images` holds each picture's store url, in page order, first = `is_primary` (position 0),
  at most `MAX_IMAGES_PER_PRODUCT` (default 6). Duplicate urls are dropped. `source_url_hash` (SHA-256 of
  the url) identifies a picture, so a url that stays keeps its row and id across re-scrapes.
- The extra pictures are kept on purpose: image-to-3D engines such as TRELLIS take 1-4 views and
  reconstruct hidden sides better from several. A person picks them in the 3D studio.
- **Who downloads what:** the 3D studio downloads the pictures selected for a generation job. On
  publish, it converts the main picture to `.webp` and uploads it to Supabase Storage as
  `thumbnails/<category>/<slug>.webp`. The scraper is not involved in either.
- **The app never reads a store's image url.** It reads Supabase Storage. Store urls may change or
  block hotlinking; that only matters between scraping and generation, and re-scraping refreshes them.
- A changed set of image links counts as an update of the product and refreshes `updated_at`. A changed
  primary picture on a product that already has a model sets `needs_model_refresh` (§10).
- Having no usable source image is still a hard fail at cleaning time (§8.6).

## 10. Persistence rules

- **Upsert** by `(store_id, source_product_id)`.
- Compare new clean values with stored values; count each product as new / updated / unchanged.
- Update `last_scraped_at` on every successful visit.
- **Fields the scraper must never overwrite:**
  - anything with `*_source = 'manual'` (dimensions edited by hand, a category chosen by hand),
  - `model3d_url`, `model_status` (owned by the 3D pipeline).
- If the primary image or the dimensions of a product that ALREADY has a model (`model_status != 'needs_model'`) changed, set `needs_model_refresh = true`. Do not touch the model fields themselves. A product still waiting for its first model has nothing to refresh.
- `product_images` rows hold the SOURCE url only. A url that is still listed keeps its row (and id) across re-scrapes; images no longer listed are removed from the table.
- Raw records: a new `raw_products` row is added only when the content changed since the last saved version.
- Each product is saved in its own transaction; one failing product never rolls back the others.
- A run is `suspect` (and deactivates nothing) when it finds no products, when more than 30% of products are rejected or fail, when a complete run finds fewer than 50% of the products that are active in the database, or when any category page could not be read (its products were never seen, so they must not be treated as gone). Adapters report unreadable category pages in `discovery_warnings`. A run whose discovery stops (robots.txt unreadable or disallowed, network down) is `failed`.
- Only a COMPLETE run (`--all`, no `--category`, no `--limit`) may deactivate products. CLI exit codes: 0 success, 1 failed, 2 bad usage, 3 suspect.
- After a **complete** category/store run, products not seen in that run are set `is_active = false` (never deleted). Do this only if the run finished without a high failure rate (see §11).
- Every run writes a `scrape_runs` row.

## 11. Politeness, safety and robustness

- Check and respect `robots.txt`. If scraping is disallowed for a path, do not scrape it; report it.
- Read the store's terms of service before its first request and record them in its config (`terms`). `forbidden` means no request at all.
- At least 10 s between API requests and 60 s between product pages of a store, one run per store at a time. Obey `Retry-After`; slow down after the first refusal; three refusals end the run. Never a proxy, a disguised User-Agent or any other way around a block.
- Send a clear User-Agent identifying the project, e.g. `FYP-Catalogue-Bot/1.0 (contact: <team email>)`.
- Retry transient errors (429, 5xx, timeouts) with exponential backoff; give up after a configured number of attempts.
- Cache fetched pages locally in development so selectors can be tuned without re-hitting the site. The cache is ON by default for `--dry-run` and OFF for a real run (a real run must see today's prices and stock); entries expire after 24 hours either way.
- **Layout-change detection:** if a run returns 0 products, or a normally-filled field (title, price, image) is empty for more than 30% of products, mark the run `suspect`, skip the "mark inactive" step, and print a warning.
- Never log secrets.
- The scraper is for academic/project use. Keep volume modest and mention source store in the data (`stores` table).

## 12. Contract with the future 3D pipeline

The 3D pipeline is built later by us, as a separate program. The only interface is the database. The scraper must guarantee:

- `products.id` is stable.
- Products that are active, valid and have a primary image in `product_images` are ready for the pipeline.
- New products get `model_status = 'needs_model'`, `model3d_url = NULL`.
- Dimensions are in cm with `dimension_confidence` filled.
- `placement_type` is set from the category.

Do not implement anything about 3D beyond these columns.

## 13. Testing

- Save real HTML/JSON samples of each store under `tests/fixtures/<store>/` (listing page, product page with full specs, product page without dimensions, out-of-stock page).
- Unit-test cleaning functions with many cases (price strings, every dimension format and unit, mm-vs-cm mistakes, missing axes).
- Test each adapter against fixtures only (no live network in tests).
- Test upsert behaviour: new, unchanged, changed, manual-protected, discontinued.
- Run `ruff` and `pytest` before declaring any step done.

## 14. How to work (rules for Claude Code)

1. **Plan, then build.** For each task, state the plan in a few lines, then implement.
2. **One step at a time.** Do not jump ahead to later steps or add features that were not requested.
3. **Inspect before coding an adapter.** Look at the real site (robots.txt, sitemap, Network tab for JSON, JSON-LD) and summarise findings before writing selectors.
4. **Keep the core generic.** If code is store-specific, it belongs in that store's adapter or config.
5. **No silent guessing.** Anything estimated or uncertain must be flagged through `dimension_source`, `dimension_confidence`, `needs_review`, `review_reasons`.
6. **Small, reviewable changes** with clear commit-sized scope.
7. **Finish each step with**: what changed, how to run it, how it was tested, and open questions.
8. **Ask when unclear** (store behaviour, naming, category tree), instead of inventing.
9. Do not scrape live sites aggressively while developing; use the cache and fixtures.

## 15. Reports and evaluation (Sprint 6)

- `report quality [--store S] [--output FILE]` prints and saves `reports/quality_<date>.md`: products and prices per category, prices that look wrong (below 100, or more than 5x above/below the median of a category with at least 5 products), dimension confidence and source (overall and per category), image coverage, the review queue (reason codes without their details), the 3D queue (`model_status`, refresh requests), the latest runs and what the latest run of each store changed.
- `sample-check --n 20 [--seed N]` picks random ACTIVE products and writes `reports/sample_check_<date>.csv` (UTF-8 with BOM, for Excel) with empty columns for a person: `store_width_cm`, `store_depth_cm`, `store_height_cm`, `store_price`, `dimensions_correct`, `price_correct`, `category_correct`, `image_correct`, `notes`. Dimensions count as correct when all three are within about 2 cm of the store's page.
- `sample-score <file>` reads the filled file (comma, semicolon or tab separated; y/yes/1/true and n/no/0/false) and prints, per field, `correct/checked`, the percentage and a 95% Wilson confidence interval, plus dimension accuracy per `dimension_confidence` label. The interval is always reported: a small sample is wide, and that is the honest result.
- `data-dictionary [--check]` generates `docs/data_dictionary.md` from the real table definitions plus the descriptions in `datadict.py`. A test fails if a column has no description, a review/rejection code in the code is undocumented, or the committed file is out of date. Whenever a table, column or reason code changes, update `datadict.py` and regenerate.
- Known limitations are listed in `docs/pipeline.md` section 7 and must be kept honest as the code changes.
