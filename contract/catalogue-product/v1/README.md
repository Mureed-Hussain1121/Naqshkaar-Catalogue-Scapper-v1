# The published product, version 1

What the 3D dashboard writes to the Supabase `products` table and the Naqshkaar app reads. The scraper fills the facts,
the dashboard adds the model and the thumbnail.

- `schema.json`: the JSON Schema (2020-12).
- `examples.json`: `valid` rows, and `invalid` changes to the first valid row that must be refused.
- `SHA256SUMS`: the checksums of both files (line endings normalised to LF).

The same folder is kept, byte for byte, in three repositories that never import each other:
`Naqshkaar-Catalogue-Scapper-v1/contract/`, `NaqshKaar-3D-pipeline-v1/naqshkaar-dashboard/contract/` and
`Naqshkaar-FYP/contracts/`. Each has a test that checks the files against the pinned checksums, and against the other two
copies when those folders are next to each other on disk. To change the contract: edit it once, copy the folder to all three,
update the pinned checksums in the three tests. If the meaning of a field changes, make a `v2` folder instead.

## Changes

- 2026-12-29: optional `model_path` in each entry of `components` (a part's own model). Nothing else changed its meaning,
  so this is still version 1: a reader that does not know the field ignores it.

## Products that no scraper brings

A product a person adds in the dashboard is a row of the scraper's database under one extra store with the slug `own`
("Added by us"). The scraper never reads, changes or switches off rows of that store. The published row carries the real
store's name in `retailer`, the real link and the day the price was seen; nothing in it says `own`.
