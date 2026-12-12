# How the scraper works

This document describes the catalogue scraper as built: the stages, the rules that protect the data,
how to add a store, how to run it regularly, and its known limitations. The column-level reference is
`docs/data_dictionary.md`; what was learned about Habitt is in `docs/recon_habitt.md`.

## 1. Where the scraper sits

```
Retailer websites (Habitt, ...)
        |   scraper: shared engine + one adapter per store
        v
raw_products ---> clean / normalise / validate ---> PostgreSQL: products, product_images
                                                        |            ^
        (picture links only)                            |            |  (separate program)
                                                                     |  3D pipeline reads products and
                                                                     |  images by product id and writes
                                                                     +- model3d_url / model_status
```

The scraper and the 3D pipeline never call each other. They meet only in the database, and
`docs/data_dictionary.md` ("Contract with the 3D pipeline") says exactly which columns each side reads and writes.

## 2. The stages of one run

```mermaid
flowchart LR
  A[Discover product URLs<br/>category pages + pagination] --> B[Fetch page<br/>polite, robots.txt, retries]
  B --> C[Extract<br/>adapter: raw strings]
  C --> D[Save raw record]
  D --> E[Clean and normalise]
  E --> F{Valid?}
  F -- no --> G[Rejected: reasons listed,<br/>raw record kept]
  F -- yes --> H[Upsert product<br/>new / updated / unchanged]
  H --> I[Record picture links]
```

| Stage | Module | What it does |
|---|---|---|
| Discover | `adapters/habitt.py` | Walks each configured category page and its `?page=N` pages until one has no new products. |
| Fetch | `core/fetcher.py` | Identifies itself, waits between requests to a host (at least `delay_seconds`, or the site's Crawl-delay), retries timeouts / 429 / 5xx with growing pauses, refuses to scrape if robots.txt is unreadable or forbids the page. |
| Extract | `core/extractors.py`, adapter | Structured data first (OpenGraph / JSON-LD / microdata), then the page text. Returns strings exactly as seen. |
| Clean | `cleaning/` | Price, dimensions in cm, text, category, validation (section 3). |
| Save | `db/repository.py` | One transaction per product; only changed columns are written; protected columns are never touched. |
| Run log | `core/runner.py` | One `scrape_runs` row per run, with a health verdict. |

## 3. Cleaning rules in short

- **Price:** `Rs. 45,999`, `1,29,999`, `45999.0` all become numbers. Two prices in one field: the lowest is used and the product is flagged.
- **Dimensions** are looked for in the store's spec list, then the description, then the title, and always stored in cm. Formats such as
  `200 x 90 x 80 cm`, `L200 W90 H80`, `48 L x 30 W x 36 H Inches`, `200cm (W) x 90cm (D)` are understood. Packaging sizes, seat heights and
  weights are ignored. A number with no unit is judged against the category's usual size (cm, mm or inches). Whatever is missing is filled from
  the category default and marked `low` confidence. Nothing is silently "fixed"; every doubt becomes a review reason.
- **Categories** come from the category page the product was found on (`config/stores/<store>.yaml`), because retailer breadcrumbs often name
  marketing groups ("Sale"). A store category name equal to one of ours maps automatically; others need a line in `config/category_map/<store>.yaml`.
- **Rejected** (not saved as a product): no title, price, link, image or product id. **Flagged** (saved, `needs_review`): everything else doubtful.
  All codes are in `docs/data_dictionary.md`.

## 4. Protections and run health

| Rule | Why |
|---|---|
| Sizes set with `set-dimensions` are never overwritten, and their dimension warnings disappear. | A person checked them against the store. |
| A title that names another category than the collection gives ("Arlo Chair" in Sofas) is flagged `category_conflict:<slug>`, never re-filed. A category set with `set-category` is never overwritten and drives placement and default sizes. | Stores mix products into collections; a person decides. |
| `model3d_url` and `model_status` are never written by the scraper. | They belong to the 3D pipeline. |
| `needs_model_refresh` is set only when the main picture or the size of a product that already has a model changes. | Tells the 3D pipeline to rebuild. |
| Products that vanish become `is_active = false`, never deleted, and only after a complete healthy run. | A broken run must not empty the catalogue. |
| A run is `suspect` (and deactivates nothing) if it finds no products, if more than 30% of products fail, if a complete run finds under half of the active products, or if any category page could not be read. | Detects layout changes, blocking and renamed collections. A product behind an unreadable page was never seen, so it must not be treated as gone. |
| A real run never reuses cached pages (unless `--cache`); cached pages expire after 24 hours. | Prices and stock must be today's. |
| A run is `failed` if robots.txt cannot be read or forbids the pages. | Never scrape without permission to read the rules. |
| A real run needs `--limit N` or `--all`. | A typo cannot start a huge scrape. |

Exit codes of `scrape`: 0 success, 1 failed, 2 wrong usage, 3 suspect.

## 5. Adding a store

1. `config/stores/<store>.yaml`: name, base URL, delay, and the category pages with the name of OUR category for each.
2. `config/category_map/<store>.yaml`: optional mapping of the store's own category names.
3. `src/catalogue/adapters/<store>.py`: a class with `discover_product_urls(fetcher, limit=None)` and `extract(url, fetcher) -> RawProduct`, registered in `adapters/registry.py`. Copy `habitt.py` as a starting point.
4. `tests/fixtures/<store>/`: real saved pages (`save-fixture`) and tests against them.

The core (`core/`, `cleaning/`, `db/`) must not need changes. If it does, the core is wrong; fix the core.
Start with a recon of the store (robots.txt, how pages are built, where dimensions appear), like `docs/recon_habitt.md`.

## 6. Running it regularly

Prices and stock change, so schedule a full run, for example weekly. PostgreSQL (Docker) must be running.

**Linux / macOS (cron):**
```
0 3 * * 1  cd /path/to/catalogue-scraper && .venv/bin/python -m catalogue.cli scrape habitt --all >> scrape.log 2>&1
```

**Windows (Task Scheduler):** action "Start a program": program `C:\path\to\catalogue-scraper\.venv\Scripts\python.exe`,
arguments `-m catalogue.cli scrape habitt --all`, "Start in" the project folder.

Afterwards look at `python -m catalogue.cli report quality` and `list-needs-review`. A non-zero exit code means the run needs attention.
Roughly 40 to 60 minutes per 1,000 products at the default 2 second delay.

## 7. Known limitations

These are real and should be stated in the project report.

1. **The Habitt adapter has not been verified against the live site.** It was built from the page structure observed on two live pages and tested
   against fixtures that reproduce that structure. robots.txt, the exact HTML tags and other products must be checked on first use (`README`, "First real run").
2. **Product variants:** a product with size variants (for example 2-seater and 3-seater) is stored once, with the first variant's price and size,
   and flagged `multiple_dimension_sets`. The other variants are not collected.
3. **Sets and bundles** describe several items at once; their sizes need review.
4. **Dimension reading is heuristic.** It is tested on over a hundred formats but cannot be exhaustive; it flags what it is unsure about, and
   `sample-check` / `sample-score` measure the real accuracy.
5. **Categories** depend on the configured category pages; a product that is in none of them is never scraped.
6. **No JavaScript rendering.** A store that builds its pages in the browser needs adapter work (Playwright is listed as an optional dependency, but no code uses it yet).
7. **Pictures are links, not copies.** The scraper stores where each picture is on the store's site. If the store changes or removes a picture before the 3D studio downloads it, the link breaks until the next scrape refreshes it.
8. **Single process, one page at a time**, deliberately.
9. **Currency** is read from the page, otherwise assumed to be PKR.
10. **Legal and ethical use** (terms of service, permission from retailers) is the team's responsibility; the scraper only obeys robots.txt and keeps volume low.
11. The database was tested on PostgreSQL 16; `docker-compose.yml` uses PostgreSQL 17 and has not been run in the development environment.
