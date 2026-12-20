# Shopify's Storefront API: what it gives us

Tested on 2026-12-20 against habitt.com and interwood.pk, one process, two API requests to each store, at least 10 s apart.
Docs read the same day: shopify.dev, "Storefront API", version 2026-10.

## What it is

Shopify's own, documented way for other programs to read a shop's public products. `POST <shop>/api/2026-10/graphql.json` with
a GraphQL question. It needs no token for products, variants, prices, stock, collections and pictures. Both stores' robots.txt
allow that path for every user agent. We ask with our usual User-Agent and no browser headers.

## Result

| Question | Habitt | Interwood |
|---|---|---|
| Answers without a token | yes | yes |
| Refusals in the test | none | none |
| Products in one request | 50 asked, 352 of the 1,000 "complexity" points used | the same |
| Variants, price, sale price, in stock | yes | yes |
| Every picture, with its size in pixels | yes | yes, the main one is often only 700 px |
| The variant's own picture | yes | yes |
| Size text | yes, in the description | yes, in the description's tables |
| Same as the product pages | yes: compared with the Habitt pages in `.cache`, every variant, price and picture agrees | no pages had been read |

Trimmed real answers are the fixtures in `tests/fixtures/storefront/`. Tests never use the network.

## Limits that matter

- A question may cost 1,000 points and list 250 things. Pictures (20) and variants (30) per product are asked with the list; the few
  products with more variants are asked for again by name. A question that is too large is halved, not repeated.
- "Too much", "throttled" and "too complex" come with HTTP 200 and an `errors` list, so they are read from the body.
- Shopify states no request limit for tokenless access and says that it limits automated traffic, unsigned most strictly. So we keep
  10 s between requests, obey `Retry-After`, wait twice as long after the first refusal and end the run after the third.
- When a variant has no picture of its own, the API gives the product's first picture instead. If several variants share that one it
  counts as no picture of their own (`variant_picture_unknown`).
- Tags, stock numbers and metafields need a token from the store. We use none of them.
- A version is supported for at least a year; 2026-10 until October 2027. Change `api.version` in `config/stores/*.yaml` before then.

## First full runs (2026-12-20)

| | Requests | Time | Product pages | Products (each colour and size) | Refusals |
|---|---|---|---|---|---|
| Habitt | 21 | 3 min 21 s | 758 | 816, of which 11 known ones were updated | 0 |
| Interwood | 54 | 8 min 51 s | 239 | 291 | 0 |

Requests include robots.txt. Interwood needs more because it has 53 small categories, and each is at least one request.

## Signed requests (Web Bot Auth), not built

Shopify lets a bot prove who it is by signing its requests, and says signed bots get a higher limit than anonymous ones. Two ways:

1. **The store makes a signature for us.** Shopify admin: Online Store > Preferences > Crawler access > Create signature. It is
   valid for at most 90 days and for one domain; a new one is made when it ends. We would receive three header values, keep them
   in `.env` like a password and send them with every request. No hosting, no cost named by Shopify. Each store must do this itself.
2. **We sign ourselves.** (shopify.dev, "Web Bot Auth", read on 2026-12-20.)
   - *Hosting:* an Ed25519 public key as a JSON key set at `https://<our domain>/.well-known/http-message-signatures-directory`, over public
     HTTPS, no redirect, answered within five seconds. Static hosting is enough; a domain is the only cost we can see.
   - *Registration:* a Shopify organization or store account with the permission "Register and manage web bots", under Settings > Users >
     Security > Web Bot Auth > Add web bot. Ownership is proved by signing a challenge within an hour. No fee, plan or waiting time is stated,
     nor whether a free partner account is enough.
   - *Every request:* three headers (`Signature-Agent`, `Signature-Input`, `Signature`), tag `web-bot-auth`, valid for at most an hour.
   - *Upkeep:* Shopify checks the key page daily; if it fails for seven days the registration ends. A new key is published 24 hours before use.
   - *Gain:* "higher rate limits than unverified automated traffic", for the storefront and the API. No numbers. Limits still apply.

Neither is needed at today's volume: a weekly run is about 75 requests and met no refusal. If refusals start, ask the stores for way 1.
