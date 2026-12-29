# Naqshkaar Catalogue Scraper

Collects buyable furniture from retailers (Habitt and Interwood, through Shopify's Storefront API), cleans and normalises it, and stores it in
PostgreSQL, with links to its pictures on the store's site. Every product keeps the link to the retailer's page, so the app's
"Buy" button sends the user to the real store.

**Version 2.2.** This is the catalogue data layer only. The 3D studio, the API and the design environment are separate
work; `docs/data_dictionary.md` describes the contract with the 3D pipeline.

| Document | What it is |
|---|---|
| `README.md` (this file) | Setup, daily use, command reference, troubleshooting |
| `docs/pipeline.md` | How the scraper works, protections, adding a store, scheduling, **known limitations** |
| `docs/data_dictionary.md` | Every table and column, allowed values, review codes, the 3D pipeline contract |
| `docs/recon_storefront.md` | The Storefront API: what it gives, its limits, the first full runs, signed requests |
| `docs/recon_habitt.md`, `docs/recon_interwood.md` | What was learned about each store, its permission, and what was not verified |
| `SKILL.md` | The specification and rules the project was built to |
| `CHANGELOG.md` | What each sprint added |

## 1. Requirements
- Python 3.11 or newer
- Docker Desktop (runs PostgreSQL)

## 2. Setup (once)

```bash
# 1. Configuration
cp .env.example .env            # Windows (cmd): copy .env.example .env
#    Edit .env: choose a POSTGRES_PASSWORD and use the SAME password inside DATABASE_URL.
#    Put a real team email in USER_AGENT (shown to the shops you scrape).

# 2. Start PostgreSQL 17 (wait until it says "healthy")
docker compose up -d
docker compose ps

# 3. Python environment
python -m venv .venv
source .venv/bin/activate       # Windows: .venv\Scripts\activate
pip install -e ".[dev]"

# 4. Create the tables and load the category tree and default sizes
alembic upgrade head
python -m catalogue.cli seed

# 5. Check everything
python -m catalogue.cli db-check
pytest
```

`db-check` should show PostgreSQL connected, `pg_trgm extension: installed`, `Migration revision: 0008`, 10 tables and the row counts.
`pytest` (about 660 tests) uses a separate database called `<your database>_test`, created automatically, so your data is never touched.
If PostgreSQL is not running, the database tests are skipped, not failed.

## 3. First run on your machine

```bash
python -m catalogue.cli robots-check https://habitt.com/
python -m catalogue.cli scrape habitt --dry-run --limit 5 --category Sofas
```
1. If `robots-check` says `Allowed ... NO`, stop.
2. Read the dry-run lines: title, price, size in cm with its source and confidence, category, number of images. Compare two or three
   products with the website by eye. Nothing is saved by `--dry-run`.
3. Save a few real pages so the tests can check them (one product with dimensions, one without, one category page):
   ```bash
   python -m catalogue.cli save-fixture https://habitt.com/products/<handle> real_sofa_with_dims
   python -m catalogue.cli save-fixture https://habitt.com/collections/sofa-set-price-in-pakistan real_collection_sofas
   pytest
   ```
4. Expect small adapter fixes. Real pages almost always differ in some detail from what was observed.

## 4. Daily use

```bash
python -m catalogue.cli scrape habitt --dry-run --limit 5 --category Sofas   # look first, saves nothing
python -m catalogue.cli scrape habitt --limit 20 --category Sofas            # save 20 sofas
python -m catalogue.cli scrape habitt --limit 20 --category Sofas            # again: everything "unchanged"
python -m catalogue.cli list-needs-review                                    # what should a person check?
python -m catalogue.cli set-dimensions 7 -w 215 -d 92 -H 84                  # fix one size after checking the store page
python -m catalogue.cli set-category 6 armchair                             # a chair the store listed under Sofas
python -m catalogue.cli report quality                                       # how good is the catalogue?
python -m catalogue.cli scrape habitt --all                                  # the whole configured store, about 4 minutes
python -m catalogue.cli targets --candidates candidates.json                 # what could be modelled first
```

Each product of a run is reported as `NEW`, `UPDATED` (changed fields listed), `unchanged`, `REJECTED` (a hard failure, with reasons) or `ERROR`.
After you improve a cleaning rule, a category map or a default size in `config/`, run `reclean habitt` to apply it to the saved data without
contacting the website.

## 5. Command reference

Run everything as `python -m catalogue.cli <command>`; add `-v` after `cli` for progress logs (`python -m catalogue.cli -v scrape ...`).

| Command | What it does |
|---|---|
| `seed` | Loads stores, our category tree and default sizes from `config/`. Safe to repeat. |
| `db-check` | Connection, extension, migration revision, tables, row counts, image counts. |
| `doctor [--store S] [--ask] [--json]` | Is everything ready for a run? Database, tables, terms, lock, API version, disk, last run. Asks a store only with `--ask`. |
| `stop STORE` | Ends a running scrape before its next request. The same command goes on from there. |
| `accept-change ID` / `refuse-change ID` | A strange new price, name or all pictures: take it over, or keep ours (`--what price`, `name`, `pictures`). |
| `robots-check <url>` | What a site's robots.txt allows for our bot, its crawl delay and sitemaps. |
| `scrape <store> --dry-run [--limit N] [--category X] [--json]` | Fetch, clean and print. Saves nothing. Default limit 5. |
| `scrape <store> --limit N` or `--all` `[--category X] [--cache]` | Real run. Needs `--limit` or `--all`. Only `--all` without `--category` may mark vanished products inactive. Always fetches live pages unless you add `--cache`. |
| `scrape <store> --missing-sizes --limit N` | Read the product pages (one a minute) of products whose size the API does not give. |
| `scrape <store> --reader pages` | Read product pages instead of the API. Slow; for when the API is closed to us. |
| `targets [--candidates FILE]` | Candidates for the first 3D models, and what holds the others back. The dashboard's `choose` reads the file. |
| `import-dump <file> [--dry-run]` | Take raw records and links from a teammate's database dump. Never over newer data. `docs/pipeline.md`, section 6. |
| `reclean <store>` | Re-clean the saved raw records with your latest rules. Fetches nothing. |
| `list-needs-review [--store S] [--limit N]` | Products that need a human look: id, size, reasons, store link. |
| `set-dimensions <id> -w <cm> -d <cm> -H <cm>` | Record sizes checked by hand. The scraper never overwrites them. |
| `set-category <id> <slug>` | File a product under the category you chose (e.g. a chair the store listed under Sofas). Never overwritten; sizes from category defaults are recomputed at once. |
| `report quality [--store S] [--output FILE]` | Data-quality report (also saved to `reports/`). |
| `sample-check [--n 20] [--seed N]` | Pick random products to verify by hand; writes a CSV to fill in. |
| `sample-score <file.csv>` | Turn the filled CSV into accuracy figures with 95% confidence intervals. |
| `data-dictionary [--check]` | Regenerate (or verify) `docs/data_dictionary.md`. |
| `clean-check <json-file>` | Run one raw product (see `examples/raw_product_sample.json`) through the cleaning rules. |
| `save-fixture <url> <name>` | Save one real page into `tests/fixtures/` for the tests. |
| `alembic upgrade head` | Apply database migrations (run it after every update of the project). |

Exit codes of `scrape`: 0 success, 1 failed (e.g. robots.txt forbids it), 2 wrong usage, 3 suspect (the run looks wrong, or a category page could not be read).

`--dry-run` reuses pages saved in `.cache/http` so you can repeat it while tuning; a real run always fetches live pages so prices and stock are current. `--cache` / `--no-cache` override either. Cached pages expire after 24 hours.

## 6. What a run does, and what it never overwrites

For every product: save the raw record, clean it, insert or update it, record its picture links. Each product is saved in its own
transaction, so one failure never loses the others, and every run adds a row to `scrape_runs`.

- **Never overwritten by the scraper:** sizes you set with `set-dimensions`, categories you set with `set-category` (and the warnings that went with them), and the 3D pipeline's
  `model3d_url` / `model_status`.
- **3D refresh flag:** if the main picture or the size of a product that already has a 3D model changes, `needs_model_refresh` is set.
- **Vanished products** become `is_active = false` (never deleted), and are reactivated if they return. Only after a complete healthy run.
- **Suspect runs** (nothing found, more than 30% failures, a complete run finding under half of the known products, or a category page that could not be read) mark nothing inactive.
- **Rejected vs flagged:** a missing title, price, link, image or id rejects the record; everything doubtful (estimated size, unmapped category,
  missing description ...) saves it with `needs_review` and a reason code. See `docs/data_dictionary.md`.

Details and the reasoning are in `docs/pipeline.md`.

## 7. Pictures

The scraper **records links to each product's pictures; it downloads none of them.** For every product it keeps up to
`MAX_IMAGES_PER_PRODUCT` (default 20) picture links in `product_images`, in page order, the first being the main picture.

They are kept for the 3D studio: image-to-3D engines such as TRELLIS rebuild hidden sides better from 2-4 views, so a person
picks the best views there. The studio downloads only the pictures it uses, and when a product is published it uploads ONE
thumbnail to Supabase Storage, where the Naqshkaar app reads it.

(Up to version 1.0 every picture was copied to Cloudinary. That was removed in 1.1; `alembic upgrade head` drops the old
columns. Your existing Cloudinary account and files are not touched and can be deleted.)

## 8. Reports and measuring accuracy

```bash
python -m catalogue.cli report quality
```
Products and prices per category, prices that look wrong, how trustworthy the sizes are (high / medium / low / none, per category), image coverage,
the review queue, the 3D queue and the latest runs. Saved as `reports/quality_<date>.md`.

To measure how accurate the scraped data really is (a figure for the project report):
```bash
python -m catalogue.cli sample-check --n 20 --seed 1     # writes reports/sample_check_<date>.csv
#  open it in Excel, compare each product with its store page, answer y or n in the *_correct columns
python -m catalogue.cli sample-score reports/sample_check_<date>.csv
```
`sample-score` prints, per field (dimensions, price, category, main image), `correct/checked`, the percentage and a 95% confidence interval, and
the dimension accuracy for each confidence label, which shows whether "high" really means more reliable than "low". With 20 products the interval
is wide (18 of 20 correct means 70% to 97%): say so in the report, or check more.

## 9. Configuration files (edit, then run `seed`, or `reclean` for cleaning rules)

| File | Purpose |
|---|---|
| `config/stores/<store>.yaml` | Base URL, permission, API version, delay, and the category pages ("collections") scraped, each with the name of OUR category. Disable or add collections here. |
| `config/categories.yaml` | Our category tree and each leaf's `placement_type` (floor / wall / ceiling / surface). |
| `config/category_defaults.yaml` | Approximate fallback size in cm per category, used only when a product has no dimensions. Edit freely. |
| `config/category_map/habitt.yaml` | Habitt category names that do not match ours, mapped to our slugs. |
| `.env` | Database URL, User-Agent, default delay, picture links kept per product. |

## 10. Troubleshooting

- **`another run is asking habitt.com now`:** one run per store at a time. Wait for it to end.
- **Port 5432 already in use** (a local PostgreSQL exists): set `POSTGRES_PORT=5433` in `.env`, use port `5433` in `DATABASE_URL`, run `docker compose up -d` again.
- **Docker complains about `POSTGRES_PASSWORD`:** it must be set in `.env`.
- **Password changed after the first start:** PostgreSQL keeps the password it was created with. Change it inside the database, or, only if you have no data yet,
  `docker compose down -v` and start again (`-v` deletes the stored data).
- **Special characters in the password** (`@ : / % #`) must be URL-encoded inside `DATABASE_URL`.
- **`Store 'habitt' is not in the database`:** run `python -m catalogue.cli seed`.
- **`Migration revision` is not 0008 / "column does not exist":** run `alembic upgrade head`.
- **`scrape` says `robots.txt ... refusing to scrape`:** the site forbids our bot, or it could not be read (no internet, site down). Run `robots-check <url>`.
- **A run ends `SUSPECT` (exit code 3):** it found nothing, many pages failed, far fewer products than before, or a category page could not be read (Habitt may have renamed a collection: fix its URL in `config/stores/habitt.yaml`). Nothing was marked inactive. Look at the notes
  printed under the summary; the site's layout may have changed (see "A selector broke" below).
- **A selector broke / prices or sizes suddenly empty:** save the page (`save-fixture`), compare it with the saved fixtures, fix only the adapter, add the page as a
  new fixture with a test. Run `scrape --dry-run --limit 5` to confirm.

## 11. Database backup and restore

```bash
docker exec naqshkaar-catalogue-db pg_dump -U catalogue -f /tmp/backup.sql catalogue
docker cp naqshkaar-catalogue-db:/tmp/backup.sql ./backup.sql

# restore into an empty database
docker cp backup.sql naqshkaar-catalogue-db:/tmp/backup.sql
docker exec naqshkaar-catalogue-db psql -U catalogue -d catalogue -f /tmp/backup.sql
```
(If you changed `POSTGRES_USER` / `POSTGRES_DB` in `.env`, use those names.) Back up before any `--all` run and before upgrading.
Scheduling regular runs is described in `docs/pipeline.md`.

## 12. Project layout

```
alembic/            database migrations (0001 schema, 0002-0003 image upload tracking added then removed, 0004 manual categories, 0005 the app's category names and variants, 0006 saved progress, 0007 AI pictures, 0008 stopped runs)
config/             stores, categories, default sizes, category maps (yaml)
docs/               pipeline.md, data_dictionary.md, recon_*.md
examples/           raw_product_sample.json for `clean-check`
src/catalogue/
  config.py         settings from .env
  schema.py         RawProduct (what adapters extract) and CleanProduct (what is saved)
  seed.py           idempotent seed
  cli.py            all commands
  reports.py        quality report         sampling.py   sample-check and scoring
  datadict.py       data dictionary generator
  db/               models.py (tables), repository.py (saving rules), session.py
  core/             fetcher.py, extractors.py, runner.py, dryrun.py, urls.py, logging.py
  cleaning/         price.py, dimensions.py, text.py, categories.py, validate.py, pipeline.py
  adapters/         base.py, registry.py, storefront.py (the API), shopify.py (pages), habitt.py, interwood.py
  importing.py      a teammate's dump
tests/              pytest; fixtures/habitt holds the page fixtures (synthetic until you save real ones)
```
