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
