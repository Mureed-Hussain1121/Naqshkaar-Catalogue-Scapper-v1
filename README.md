# Naqshkaar Catalogue Scraper

Collects buyable furniture from retailer websites (first: Habitt), cleans and normalises it, and stores it in
PostgreSQL with its pictures on Cloudinary. Every product keeps the link to the retailer's page, so the app's
"Buy" button sends the user to the real store.

**Version 1.0.** This is the catalogue data layer only. The 3D pipeline, the API and the design environment are separate
work; `docs/data_dictionary.md` describes the contract with the 3D pipeline.

| Document | What it is |
|---|---|
| `README.md` (this file) | Setup, daily use, command reference, troubleshooting |
| `docs/pipeline.md` | How the scraper works, protections, adding a store, scheduling, **known limitations** |
| `docs/data_dictionary.md` | Every table and column, allowed values, review codes, the 3D pipeline contract |
| `docs/recon_habitt.md` | What was learned about Habitt, and what was not verified |
| `SKILL.md` | The specification and rules the project was built to |
| `CHANGELOG.md` | What each sprint added |

## 1. Requirements
- Python 3.11 or newer
- Docker Desktop (runs PostgreSQL)
- A free Cloudinary account (only for pictures; everything else works without it)

## 2. Setup (once)

```bash
# 1. Configuration
cp .env.example .env            # Windows (cmd): copy .env.example .env
#    Edit .env: choose a POSTGRES_PASSWORD and use the SAME password inside DATABASE_URL.
#    Put a real team email in USER_AGENT (shown to the shops you scrape).
#    Add the three CLOUDINARY_* values from your Cloudinary dashboard (see section 7).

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

`db-check` should show PostgreSQL connected, `pg_trgm extension: installed`, `Migration revision: 0002`, 9 tables and the row counts.
`pytest` (about 520 tests) uses a separate database called `<your database>_test`, created automatically, so your data is never touched.
If PostgreSQL is not running, the database tests are skipped, not failed.

## 3. First real run (please do this before trusting the scraper)

The Habitt adapter was built from the page structure observed on two live pages and tested against fixtures that
reproduce it (`docs/recon_habitt.md`). It has not been run against the live site, so check it yourself:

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
python -m catalogue.cli scrape habitt --limit 20 --category Sofas            # save 20 sofas (and upload their pictures)
python -m catalogue.cli scrape habitt --limit 20 --category Sofas            # again: everything "unchanged"
python -m catalogue.cli list-needs-review                                    # what should a person check?
python -m catalogue.cli set-dimensions 7 -w 215 -d 92 -H 84                  # fix one size after checking the store page
python -m catalogue.cli report quality                                       # how good is the catalogue?
python -m catalogue.cli scrape habitt --all                                  # the whole configured store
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
| `robots-check <url>` | What a site's robots.txt allows for our bot, its crawl delay and sitemaps. |
| `scrape <store> --dry-run [--limit N] [--category X] [--json]` | Fetch, clean and print. Saves nothing. Default limit 5. |
| `scrape <store> --limit N` or `--all` `[--category X] [--no-images]` | Real run. Needs `--limit` or `--all`. Only `--all` without `--category` may mark vanished products inactive. |
| `reclean <store>` | Re-clean the saved raw records with your latest rules. Fetches nothing. |
| `list-needs-review [--store S] [--limit N]` | Products that need a human look: id, size, reasons, store link. |
| `set-dimensions <id> -w <cm> -d <cm> -H <cm>` | Record sizes checked by hand. The scraper never overwrites them. |
| `upload-test <image-url>` | Upload one image to Cloudinary (folder `catalogue/_test`) to prove the credentials work. |
| `upload-images [--store S] [--limit N] [--include-failed]` | Upload every picture not on Cloudinary yet. Safe to repeat. |
| `report quality [--store S] [--output FILE]` | Data-quality report (also saved to `reports/`). |
| `sample-check [--n 20] [--seed N]` | Pick random products to verify by hand; writes a CSV to fill in. |
| `sample-score <file.csv>` | Turn the filled CSV into accuracy figures with 95% confidence intervals. |
| `data-dictionary [--check]` | Regenerate (or verify) `docs/data_dictionary.md`. |
| `clean-check <json-file>` | Run one raw product (see `examples/raw_product_sample.json`) through the cleaning rules. |
| `save-fixture <url> <name>` | Save one real page into `tests/fixtures/` for the tests. |
| `alembic upgrade head` | Apply database migrations (run it after every update of the project). |

Exit codes of `scrape`: 0 success, 1 failed (e.g. robots.txt forbids it), 2 wrong usage, 3 suspect (the run looks wrong).

## 6. What a run does, and what it never overwrites

For every product: save the raw record, clean it, insert or update it, sync its pictures. Each product is saved in its own
transaction, so one failure never loses the others, and every run adds a row to `scrape_runs`.

- **Never overwritten by the scraper:** sizes you set with `set-dimensions` (and the warnings that went with them), and the 3D pipeline's
  `model3d_url` / `model_status`.
- **3D refresh flag:** if the main picture or the size of a product that already has a 3D model changes, `needs_model_refresh` is set.
- **Vanished products** become `is_active = false` (never deleted), and are reactivated if they return. Only after a complete healthy run.
- **Suspect runs** (nothing found, more than 30% failures, or a complete run finding under half of the known products) mark nothing inactive.
- **Rejected vs flagged:** a missing title, price, link, image or id rejects the record; everything doubtful (estimated size, unmapped category,
  missing description ...) saves it with `needs_review` and a reason code. See `docs/data_dictionary.md`.

Details and the reasoning are in `docs/pipeline.md`.

## 7. Cloudinary (pictures)

One-time setup:
1. Create a free account at cloudinary.com.
2. From the dashboard copy **Cloud name**, **API Key**, **API Secret** into your local `.env` (never into Git or a chat):
   ```
   CLOUDINARY_CLOUD_NAME=your-cloud-name
   CLOUDINARY_API_KEY=123456789012345
   CLOUDINARY_API_SECRET=your-secret
   ```
3. Check them: `python -m catalogue.cli upload-test <any real image link>`. It prints the original, a thumbnail and a medium URL: open them.

How it works:
- Right after a product is saved, its pending pictures (at most `MAX_IMAGES_PER_PRODUCT`, default 6) are uploaded. **Cloudinary downloads each picture itself
  from the retailer's image server**, so those requests do not go through our politeness delay.
- Each picture gets a permanent name `catalogue/<store>/<product>/<position>-<hash>`; repeating an upload is harmless and a replaced picture can never be
  confused with the old one. The old copy is deleted from Cloudinary.
- Thumbnails are not stored. Build them from the stored URL:
  ```python
  from catalogue.images.cloudinary_service import thumbnail_url, medium_url

  thumbnail_url(row.cloudinary_url)  # 300x300, cropped to fill, best format and quality
  medium_url(row.cloudinary_url, 800)  # whole picture, at most 800 px wide
  ```
- A failed upload never fails the product. Temporary problems are retried 3 times; a picture Cloudinary refuses is not retried; after 3 failed runs it is
  skipped until `upload-images --include-failed`. If the MAIN picture is not on Cloudinary, the product carries `image_upload_failed` until it is.
- Wrong credentials stop all uploading at once with a clear message; scraping continues and the pictures wait as "pending".
- Without credentials, pictures are saved as links and wait; run `upload-images` once they are set.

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
| `config/stores/habitt.yaml` | Base URL, delay, and the category pages ("collections") scraped, each with the name of OUR category. Disable or add collections here. |
| `config/categories.yaml` | Our category tree and each leaf's `placement_type` (floor / wall / ceiling / surface). |
| `config/category_defaults.yaml` | Approximate fallback size in cm per category, used only when a product has no dimensions. Edit freely. |
| `config/category_map/habitt.yaml` | Habitt category names that do not match ours, mapped to our slugs. |
| `.env` | Database URL, Cloudinary credentials, User-Agent, default delay, images per product. |

## 10. Troubleshooting

- **Port 5432 already in use** (a local PostgreSQL exists): set `POSTGRES_PORT=5433` in `.env`, use port `5433` in `DATABASE_URL`, run `docker compose up -d` again.
- **Docker complains about `POSTGRES_PASSWORD`:** it must be set in `.env`.
- **Password changed after the first start:** PostgreSQL keeps the password it was created with. Change it inside the database, or, only if you have no data yet,
  `docker compose down -v` and start again (`-v` deletes the stored data).
- **Special characters in the password** (`@ : / % #`) must be URL-encoded inside `DATABASE_URL`.
- **`Store 'habitt' is not in the database`:** run `python -m catalogue.cli seed`.
- **`Migration revision` is not 0002 / "column does not exist":** run `alembic upgrade head`.
- **`scrape` says `robots.txt ... refusing to scrape`:** the site forbids our bot, or it could not be read (no internet, site down). Run `robots-check <url>`.
- **A run ends `SUSPECT` (exit code 3):** it found nothing, many pages failed, or far fewer products than before. Nothing was marked inactive. Look at the notes
  printed under the summary; the site's layout may have changed (see "A selector broke" below).
- **`refused our credentials` (Cloudinary):** check the three values in `.env`; the cloud name is case-sensitive. `Cloudinary is not configured` means one is empty.
- **A selector broke / prices or sizes suddenly empty:** save the page (`save-fixture`), compare it with the saved fixtures, fix only the adapter, add the page as a
  new fixture with a test. Run `scrape --dry-run --limit 5` to confirm.
- A picture deleted by hand in the Cloudinary media library is not noticed by the scraper. Avoid deleting assets under `catalogue/` manually.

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
alembic/            database migrations (0001 schema, 0002 image upload tracking)
config/             stores, categories, default sizes, category maps (yaml)
docs/               pipeline.md, data_dictionary.md, recon_habitt.md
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
  adapters/         base.py, registry.py, habitt.py
  images/           cloudinary_service.py, pipeline.py
tests/              pytest; fixtures/habitt holds the page fixtures (synthetic until you save real ones)
```
