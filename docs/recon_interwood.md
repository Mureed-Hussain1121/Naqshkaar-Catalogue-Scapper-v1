# Interwood: not collected

Read on 2026-12-19, before any product page was requested: `https://interwood.pk/robots.txt` and
`https://interwood.pk/policies/terms-of-service`. Nothing else was fetched.

- **robots.txt** (Shopify's default) allows public product and collection pages.
- **Terms of service** do not allow what we would do with them:
  - Section 12, prohibited uses: "you are prohibited from using the site or its content: [...] (i) to spam, phish,
    pharm, pretext, spider, crawl, or scrape".
  - Section 2: "You agree not to reproduce, duplicate, copy, sell, resell or exploit any portion of the Service [...]
    without express written permission by us."

robots.txt says what a crawler may technically fetch; the terms say what we may do. The stricter one wins, so there is no
adapter, no fixture and no category list for Interwood, and `config/stores/interwood.yaml` makes every command refuse.

## If Interwood agrees

Ask for written permission to list their products (name, price, size, picture, link to their own page) in Naqshkaar; the
contact in their terms is esales@interwoodmobel.com. A product feed or spreadsheet from them would be better than
collecting pages. With permission in hand:

1. Keep the letter, and change `terms` in `config/stores/interwood.yaml` to `allowed`, with its date in `note`.
2. Subclass `ShopifyAdapter` (`src/catalogue/adapters/shopify.py`): discovery, variants, prices, stock and pictures are
   already shared; only the description and the size lines of Interwood's page layout are new.
3. Save a few real pages as fixtures, write the tests, fill in `collections`, then scrape slowly.
