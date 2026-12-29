# How the scraper works

This document describes the catalogue scraper as built: the stages, the rules that protect the data,
how to add a store, how to run it regularly, and its known limitations. The column-level reference is
`docs/data_dictionary.md`; what was learned about the stores is in `docs/recon_storefront.md` (the API both use), `docs/recon_habitt.md` and
`docs/recon_interwood.md`.

## 1. Where the scraper sits

```
Retailers (Habitt, Interwood)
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
  A[Ask the store's Storefront API<br/>category by category, 100 products at a time] --> B[Save how far we are<br/>after every answer]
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
| List | `adapters/storefront.py` | The main source: asks Shopify's Storefront API for each configured category, up to 100 products per request, with variants, prices, stock, pictures and the description. One request replaces about a hundred page visits. |
| List, by pages | `adapters/shopify.py` | The fallback (`--reader pages`, `--missing-sizes`): walks category pages and reads one product page at a time. |
| Fetch | `core/fetcher.py` | Identifies itself, waits between requests to a host (at least `delay_seconds`, or the site's Crawl-delay), retries timeouts / 429 / 5xx with growing pauses, refuses to scrape if robots.txt is unreadable or forbids the page. |
| One run per store | `core/gate.py` | A lock and a small state file per store in `~/.naqshkaar-catalogue`: a second run is refused, and the pause after a refusal is kept by the next run. |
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
- **Categories are the app's own slugs** (`sofa`, `coffee_table`, `bed_king`; `contract/catalogue-product/v1`). The store's own words pick the
  kind: "L Shape" makes a sofa a corner sofa, "King" a bed a king bed; a title naming several kinds keeps the general one. Ceiling and wall lights
  have no category in the app (`published: false`): they are kept here and never published.
- **Every colour and size is its own product** with its own price, size, stock, picture and link, joined by `line_id`. A variant gets its own
  picture; a picture another variant claims is never used for it, and one with no picture of its own is flagged `variant_picture_unknown`.
- **Sets** become `components`, each part with its own size from the page. One part without a size: `set_parts_missing`, never a guess. A dining table whose page also measures the chairs is held the same way: it is a set that its name does not admit.
- **What a page says in another way** (added 2026-12-29, `reports/parser_2026-12-29.md`): the page's own list ("Set Includes: Dining Table | 6
  Upholstered Chairs") with a size line for each piece; a nest of tables with one line per table; "2.5 Seater"; the line for the whole
  ("Desk with Side Rack Size") beside those of its parts; "Chair Dimensions" for the choice "Chair" of "Chair or Puff". A bed is turned when the
  mattress its page names fits only the other way round (`cleaning/beds.py`). A list without a number, a line without a unit, or two sizes for
  one piece decide nothing: the product stays held.
- **Size sanity** (`cleaning/sanity.py`, `config/size_ranges.yaml`): the size is compared with the name (seats, king/queen/single, doors, corner,
  modular, a dresser "with mirror") and with what the category can be. It catches swapped axes, inches read as cm, and one module's size on a whole sofa. A size that fails
  is kept as found, flagged, and never published until a person sets it with `set-dimensions`.

## 4. Protections and run health

| Rule | Why |
|---|---|
| Sizes set with `set-dimensions` are never overwritten, and their dimension warnings disappear. | A person checked them against the store. |
| A title that names another category than the collection gives ("Arlo Chair" in Sofas) is flagged `category_conflict:<slug>`, never re-filed. A category set with `set-category` is never overwritten and drives placement and default sizes. | Stores mix products into collections; a person decides. |
| `model3d_url` and `model_status` are never written by the scraper. | They belong to the 3D pipeline. |
| `needs_model_refresh` is set only when the main picture or the size of a product that already has a model changes. | Tells the 3D pipeline to rebuild. |
| Products that vanish become `is_active = false`, never deleted, and only after a complete healthy run. | A broken run must not empty the catalogue. |
| A change that cannot be right is held (`db/strange.py`): the price by more than 60 % or below Rs 500, another product's name, every picture replaced. The product keeps what it had and is flagged `change_held:<what>`; both values are in `attributes.held`. `accept-change <id>` takes it over, `refuse-change <id>` keeps ours until the store says something else. A page with **another product's name** is a page about another thing: nothing of it is taken over (price, sizes, pieces, category), and `accept-change` takes all of it. A price that waits keeps the day it was seen (`attributes.price_seen`), so the app never shows an old price as today's. | One wrong digit in the store must not reach the app. |
| `--known` switches off a page the store no longer has, at the end of the run. When more than 10 pages and more than 30 % of the run are "gone", that is not believed: nothing is switched off and the run is `suspect`. | An answer without most of our products is a fault of the store's. |
| Products of the store `own` ("Added by us") belong to the dashboard. No command reads, changes or switches them off. | A person wrote them down. |
| A run that was cut off, at whatever point, leaves the next one to the same result. `test_stop_and_events.py` ends a run at each of its 61 steps and compares. | The computer may go off at any time. |
| A run is `suspect` (and deactivates nothing) if it finds no products, if more than 30% of products fail, if a complete run finds under half of the active products, or if any category page could not be read. | Detects layout changes, blocking and renamed collections. A product behind an unreadable page was never seen, so it must not be treated as gone. |
| A real run never reuses cached pages (unless `--cache`); cached pages expire after 24 hours. | Prices and stock must be today's. |
| A run is `failed` if robots.txt cannot be read or forbids the pages. | Never scrape without permission to read the rules. |
| A real run needs `--limit N`, `--take`, `--known`, `--pages`, `--missing-sizes` or `--all`. | A typo cannot start a huge scrape. |
| A store is refused unless a person read its terms and recorded them (`terms` in its config); `forbidden` always refuses. | robots.txt says what a crawler can fetch; the terms say what we may do. |
| Three refusals (429, 430, 403, or the API's "throttled") in one run end it as `failed`. After the first one the run waits as long as `Retry-After` asks, or 30 s and 60 s, and stays twice as slow. After the third the store is left alone for an hour; a longer `Retry-After` is remembered and kept. | The store said no. There is no proxy, no disguise and no retry loop. |
| One run per store at a time. A second one is refused before its first request. | On 2026-12-19 two runs overlapped; the store saw double, and our measurement of its limit was spoiled. The lock works on one computer: agree in the team who runs the weekly job. |
| Progress is saved after every answer. `--all` started again within two days goes on from there. | A cut connection must not cost the store the same requests twice. |
| A size read from a product page is not replaced by a category's typical size when the API's text has none. | The page knew better. |
| The old single row of a product becomes its first variant's row. | Its id, model and hand-set size are kept. |

Exit codes of `scrape`: 0 success, 1 failed, 2 wrong usage, 3 suspect, 4 stopped by a person.

**Before a run:** `python -m catalogue.cli doctor` says in plain words whether the database, the tables, the store's terms, lock and pause, the
version of its API, the disk and the last run are in order (`--json` for a program). It asks no store; with `--ask` it reads robots.txt and asks which
version of the API the store really answers with. It warns 60 days before our version ends.

**Ending a run:** `python -m catalogue.cli stop habitt`. The run ends before its next request, what it has read is saved, and the same command goes on
from there within two days. **Watching a run:** `scrape ... --events` prints one JSON object per line (`core/events.py`); the dashboard's Stores page
uses both.

## 5. Adding a store

0. Read the store's terms of service. If they forbid automated collection, stop: record it like `config/stores/interwood.yaml` and
   `docs/recon_interwood.md`. Otherwise record the date and what they say under `terms`; without it every command refuses.
1. `config/stores/<store>.yaml`: name, base URL, delay, `terms`, and the category pages with the name of OUR category for each.
2. `config/category_map/<store>.yaml`: optional mapping of the store's own category names.
   A Shopify store gets an `api:` block (version, delay, page size) and needs no page reader: try `--dry-run --limit 5` first.
3. `src/catalogue/adapters/<store>.py`: a class with `discover_product_urls(fetcher, limit=None)` and `extract(url, fetcher) -> RawProduct`, registered in `adapters/registry.py`. A Shopify store subclasses `ShopifyAdapter` and adds only its page layout, like `habitt.py`.
4. `tests/fixtures/<store>/`: real saved pages (`save-fixture`) and tests against them.

The core (`core/`, `cleaning/`, `db/`) must not need changes. If it does, the core is wrong; fix the core.
Start with a recon of the store (robots.txt, how pages are built, where dimensions appear), like `docs/recon_habitt.md`.

## 6. Running it regularly

Prices, stock and sometimes sizes change. Once a week, read every configured category of every store. New products come in, and products the
store no longer sells are switched off:

**Windows:** `powershell -ExecutionPolicy Bypass -File scripts\weekly.ps1` (it also writes `candidates.json` for the dashboard).
**Linux / macOS:** `.venv/bin/python -m catalogue.cli scrape habitt --all`, the same for `interwood`, then `targets --candidates candidates.json`

About 75 requests and 15 minutes for both stores. A store that refuses three times ends its run; run it again the next day, never faster.

Some descriptions have no size while the product's page may. `scrape habitt --missing-sizes --limit 3` reads a few of those
pages, one a minute; Habitt refuses soon (section 7). Setting the size by hand (`set-dimensions`) is quicker.

### Candidates for the 3D models

`targets --candidates candidates.json` offers `count` + 10 products for each group of `config/targets.yaml`, spread over the prices. The
dashboard (`choose`) looks at their pictures and makes the final list. The scraper already leaves out:

- a product without one **real** picture of at least 1,000 px: `picture_too_small`, or `picture_only_ai` when only AI pictures are that large.
  The best usable picture counts, not the main one. The bar is never lowered.
- a picture that another colour or size of the line shows too, when it has no other: `picture_shared`.

A set ("King Bed & 2 Side Tables") is offered like any other product, with the number of its pieces: the dashboard makes one
model for each kind of piece. A set with a piece that has no size is held by `set_parts_missing`.

`product_images.ai_mark` is `named` when the file name says it ("ChatGPT_Image_..."), `probable` when the exact size does (1254 x 1254 is one that
ChatGPT makes and nothing else does). Pictures are only marked, never changed.

### A teammate's database

`python -m catalogue.cli import-dump their.dump --dry-run`, then without `--dry-run`. Ask for a dump made with
`docker exec <container> pg_dump -U <user> -Fc <database>`; a plain SQL dump works too.

- It is restored into a new database of its own, as a role with no rights elsewhere, and that copy is dropped afterwards (`--keep` leaves it).
  A plain dump is a script, so psql runs it in restricted mode: no shell commands.
- Their newest raw record of each product is cleaned with **our** rules. Their cleaned products are not copied.
- A product page that we read at the same time or later is left as it is. Imported products carry the date they were read on.
- Records of other stores, of other addresses or of another shape are left out. Links without a usable record go to
  `reports/import_links_<store>.txt`, ready for `scrape <store> --pages`.
- A product they have and we do not may be gone from the store. The next `--all` run switches it off.

Afterwards look at `python -m catalogue.cli report quality` and `list-needs-review`. A non-zero exit code means the run needs attention.

## 7. Known limitations

These are real and should be stated in the project report.

1. **Habitt limits product pages strictly.** The numbers this document gave before (4 s, 20 s, 60 s) are withdrawn: two of our runs overlapped on
   2026-12-19 and the store saw both. Measured again on 2026-12-20 with one run alone, the second page after 60 s was refused. So expect
   `--missing-sizes` to bring one or two pages a day. The Storefront API refused nothing (`docs/recon_storefront.md`).
2. **Pictures no variant claims** are kept aside (`attributes.extra.unassigned_images`): the store does not say which colour they show.
3. **Sets** are published only when the page gives every part's size, which few pages do.
4. **Dimension reading is heuristic.** It is tested on over a hundred formats but cannot be exhaustive; it flags what it is unsure about, and
   `sample-check` / `sample-score` measure the real accuracy.
5. **Categories** depend on the configured category pages; a product that is in none of them is never scraped.
6. **No JavaScript rendering.** A store that builds its pages in the browser needs adapter work (Playwright is listed as an optional dependency, but no code uses it yet).
7. **Pictures are links, not copies.** The scraper stores where each picture is on the store's site. If the store changes or removes a picture before the 3D studio downloads it, the link breaks until the next scrape refreshes it.
8. **One run per store, one request at a time**, deliberately. The lock does not reach another computer.
9. **Currency** is read from the page, otherwise assumed to be PKR.
10. **Legal and ethical use** (terms of service, permission from retailers) is the team's responsibility. Both stores' permission is the owner's word; the letters are to be filed.
11. The database was tested on PostgreSQL 16; `docker-compose.yml` uses PostgreSQL 17 and has not been run in the development environment.
