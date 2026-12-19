# Changelog

## 2.0.0

**One contract with the dashboard and the app** (`contract/catalogue-product/v1`)
- Category slugs are the app's own (`sofa`, `coffee_table`, `study_chair` ...). Migration 0005 converts existing rows and their review reasons.
- `catalogue targets` picks the first 60 products to model and says what holds the others back.

**Every colour and size is its own product**, with its own price, size, stock, picture and link (`line_id`, `variant_label`). A row from before
becomes its first variant's row and keeps its id, model and hand-set size. Sets become `components` with their own sizes, or are flagged.

**Size sanity:** a size that contradicts the name or the category is flagged and never published; it is never corrected silently.

**Politeness:** a store is refused unless its terms were read and recorded; Interwood's forbid scraping, so it is not collected. Three 429/403
answers end a run, and so does an unreadable robots.txt. Habitt's delay is 60 s. `save-fixture` follows the same rules.

**Nothing is switched off by accident:** a page that failed, or whose colours could not be read, leaves its products as they are. The weekly
run does switch off a colour or size the page no longer has. A database without the new categories is refused until `seed` ran.

**Shared Shopify adapter** (`adapters/shopify.py`); Habitt keeps only its own page layout. `scripts/start.ps1` sets everything up on Windows.
The database listens on port 5433, so it does not clash with the app's.

## 1.2.0

**Categories a store got wrong**
- Habitt lists other products in a collection ("Arlo Chair" and "Nora Coffee Table" in its Sofas grid), and the
  scraper filed them all as sofas. A title that names another category, and none of the filed one's, now adds
  `category_conflict:<suggested slug>` for review. The category is never changed silently. Matching uses new
  `keywords` per category in `config/categories.yaml`.
- `set-category <id> <slug>` files a product under the category a person chose (`category_source = 'manual'`,
  migration 0004). Scraping and reclean keep it and use it for placement and default sizes; the product is
  re-cleaned at once.

## 1.1.0

**Pictures are links, not copies; four reliability fixes**
- Removed Cloudinary. The scraper records picture links only; the 3D studio downloads what it needs and publishes one
  thumbnail per product to Supabase Storage. Removed `upload-test`, `upload-images`, `--no-images` and the `CLOUDINARY_*`
  settings. Migration 0003 drops the upload columns and clears the obsolete `image_upload_failed` review reason.
- A real run no longer reuses cached pages (it used to, by default, and they never expired): prices and stock were stale on
  every run after the first. `--dry-run` still caches; `--cache` / `--no-cache` override; entries expire after 24 hours.
- A category page that cannot be read no longer lets a complete run mark that page's products inactive. The run is
  `suspect` (exit 3) and the note names the page. Adapters report such pages in `discovery_warnings`.
- An unexpected error while cleaning or saving one product now costs that product only, not the whole run.
- A run that crashes or is interrupted (Ctrl+C) is closed as `failed` instead of staying `running` in `scrape_runs`.

## 1.0.0

**Sprint 6: reports and documentation**
- `report quality`, `sample-check`, `sample-score` (accuracy figures with 95% confidence intervals), `data-dictionary` (generated from the real tables, checked by a test).
- `docs/pipeline.md`, `docs/data_dictionary.md`, final README.

**Sprint 5: Cloudinary images**
- Image upload with retries, error classification, thumbnail URLs, deletion of replaced pictures, `upload-test`, `upload-images`, `--no-images`.
- Migration 0002 (`upload_attempts`, `last_upload_error`). A change in a product's pictures counts as an update.

**Sprint 4: saving to the database**
- Real `scrape`, change detection (new / updated / unchanged), protected manual sizes and 3D fields, discontinued products, run log with health checks, `reclean`, `set-dimensions`, `list-needs-review`.

**Sprint 3: Habitt adapter**
- Category-page discovery with pagination, product page extraction, `scrape --dry-run`, `save-fixture`, recon report.
- Dimension parser extended for `48 L x 30 W x 36 H Inches`.

**Sprint 2: core engine and cleaning**
- Polite fetcher, structured-data extractors, price / dimension / text / category cleaning, validation, `clean-check`, `robots-check`.

**Sprint 1: foundation**
- Project scaffold, Docker PostgreSQL, schema and migration 0001, seed data, `seed`, `db-check`.
