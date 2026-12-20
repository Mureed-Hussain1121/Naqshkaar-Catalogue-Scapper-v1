# Interwood recon report

interwood.pk is a Shopify store and is read through its Storefront API only (`docs/recon_storefront.md`).

## Permission

- Its **terms of service** (read on 2026-12-19) forbid "to spider, crawl, or scrape" (section 12) and to copy the service "without express
  written permission by us" (section 2). So until 2026-12-20 every command refused this store.
- On **2026-12-20** the owner of Naqshkaar confirmed that Interwood allows us to collect and show its products. This is recorded under
  `terms` in `config/stores/interwood.yaml`: confirmed by the owner, **written copy to be filed**. The permission stands on that letter:
  file it, and set `automated_collection: forbidden` again if it turns out to say less.
- **robots.txt** allows `/api/`, `/products/` and `/collections/`.

## What its products look like

- **Sizes** are in tables in the description, one row per piece and one column per axis ("Bed (inches) | 74.5 W | 83 D | 35 H"), sometimes with
  a letter I typed for the bar. `adapters/interwood.py` keeps the piece's name with its size, so a bed never takes its side table's size.
- **Variants** are mostly fabrics and colours, and sizes for beds.
- **Pictures:** many main pictures are 700 px wide. The 3D list asks for at least 1,000 px on the shortest side, so those products are
  collected but not offered for modelling. Ask Interwood for the originals.
- **Collections** are assigned to our categories in `config/stores/interwood.yaml`. A product in several takes the first, so the particular
  ones stand before the general ones.

## Not verified

- The layout of its product **pages**. `--missing-sizes` has no reader for Interwood's page text; its sizes come from the API.
