# Changelog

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
