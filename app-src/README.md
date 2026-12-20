# Warframe Trade Desk

A local Warframe inventory and Warframe.market listing manager for Linux/Proton.

## Features

- Read inventory from a running Warframe process (read-only memory access).
- Browse the captured inventory with search and tradable/listed filters.
- In-app How-to & FAQ page with a quick-start workflow, glossary, pricing explanations, and troubleshooting answers.
- Contextual question-mark tooltips on dashboard metrics and inventory/listing table columns.
- Sync your Warframe.market sell orders.
- Refresh live top buy/sell order snapshots for tradable owned items.
- Match game inventory identifiers to Warframe.market catalogue entries using the API's `gameRef` field, then compare owned quantity, listed quantity, shortfall, best sell, best buy, and a transparent competitive price suggestion.
- Update existing sell-order price and quantity from the dashboard.
- Create simple sell listings from inventory rows when the item has no rank/charge/subtype variant requirements.
- SQLite database and session token remain local.

## NixOS launch

```bash
nix-shell -p python313 python313Packages.fastapi python313Packages.uvicorn python313Packages.httpx python313Packages.python-multipart python313Packages.jinja2 --run 'python -m app'
```

Open http://127.0.0.1:8765. Use the **How-to & FAQ** navigation link for the quick-start guide, glossary, and explanations.

## First run / upgrade

Stop the old app with Ctrl+C, extract this version into a new folder, and launch it. The existing `data/inventory_manager.sqlite3` and `data/wfm_session.json` can be copied from the previous project folder into the new folder's `data/` directory to preserve local inventory, orders, and connection. The app adds new catalogue and price-cache tables automatically. This release also adds a `game_ref` catalogue column to existing databases without deleting your saved inventory, orders, prices, or market session.

## Price methodology

Prices come from Warframe.market's public v2 top-orders endpoint. `Best sell` is the lowest visible seller ask and `Best buy` is the highest visible buyer offer. The suggested price is one platinum below the lowest ask when multiple sell offers are returned; with one sell offer it uses that ask. This is a simple competitive starting point, not a sale-history average or a guarantee. The first version does not yet use historical sale statistics.

Refreshes are deliberately sequential and stay below the documented public rate limit of 3 requests/second. A full refresh can take several minutes depending on the number of tradable inventory items.

## Listing writes

Updating an existing order uses `PATCH /v2/order/{id}`. Creating a listing uses `POST /v2/order`. Warframe.market requires an authenticated, verified account for create/update actions. The app only submits a change when you explicitly click Save or List. For safety, the first release only offers one-click creation for simple tradable items without rank, charge, or subtype variants; complex variants are shown but not auto-listed.

The API is currently below 1.0 and may change. See https://docs.warframe.market/docs/intro/ and https://docs.warframe.market/docs/api/orders/.

## Security

The app binds to localhost using the default Uvicorn settings. JWT is stored in `data/wfm_session.json` with mode 0600. Do not expose this app to your LAN or internet. Disconnecting removes the saved token.


## v0.4.3 notes

- Price refresh queries order books by Warframe.market item ID first, with the slug endpoint as a 404 fallback.
- The Inventory page reports attempted, successful, empty, and failed price lookups; up to eight item-specific errors are expandable.
- The Tradeable only filter explicitly excludes confirmed non-tradeable items, catalogue entries with unknown tradeability, and inventory entries that could not be matched to the catalogue.
- Catalogue tradeability is tracked separately from an unknown/missing `tradable` field. Listing creation continues to fail closed unless the catalogue explicitly marks an item tradable.

The refresh still depends on Warframe.market availability and its public rate limit. It does not invent a price when an item has no visible orders.


## v0.4.4 notes

- Fixed tradeability detection for the Warframe.market `/v2/items` catalogue. The API commonly omits the contextual `tradable` field in list responses; catalogue membership is now treated as the positive signal unless the API explicitly returns `tradable: false`.
- Refresh prices now builds its target list from matched catalogue entries, so an omitted `tradable` field no longer filters every item out.
- A zero-target refresh now returns a clear diagnostic instead of recording a misleading 0/0 refresh.
- Existing inventory, market session, and SQLite data are preserved; refreshing prices fetches and saves the current catalogue before selecting targets.
- `Tradeable only` shows inventory entries matched to Warframe.market catalogue items. Unmatched game inventory is kept visible under `Everything` and is not offered for listing.

## v0.4.7 UX update

- Reworked Inventory into the same visual language as My Listings.
- Separated stock quantities (Owned, Listed, Available) from market prices (Best sell, Best buy, Suggested per unit).
- Listing form now labels **Price per unit (p)** and **Quantity to list (units)** and shows the available-stock maximum.
- Added inventory summary cards and a compact legend to reduce ambiguity.


## v0.4.8 listing reconciliation fix

- Update suggested now deletes unmatched sell orders instead of leaving them untouched.
- Overlisted items are reconciled against captured stock across all orders for the item.
- Orders that cannot retain at least one unit are deleted; no order quantities are increased.
- Uses the authenticated Warframe.market `DELETE /v2/order/{id}` endpoint and syncs orders after the operation.
- The Listings page confirmation explicitly warns that order deletion is permanent.

## v0.5.0

- Added inventory category filtering using Warframe.market item tags.
- Added catalogue-driven variant fields to create and edit sell orders: rank, charges, subtype, Ayatan star counts, and per-trade quantity.
- Variant values are validated against the catalogue before order submission.
- Variant-specific order-book lookups now pass the selected rank/charge/subtype/star filters to the Warframe.market top-orders endpoint.

## v0.5.1 changes
- Consolidated catalogue tags into a smaller set of broad inventory categories (Mods, Blueprints, Warframes, Weapons, Companions, Arcanes, Relics, Resources, Decorations, Other).
- Inventory parsing now records rank only when the game payload contains an explicit `ModRank`, `modRank`, `rank`, or `Rank` integer. Listing forms prefill that value when present; ambiguous fields such as `ItemLevel` are deliberately ignored.
- Added a local “Mark sold” action to subtract units after an in-game trade. The adjustment survives inventory refreshes until a later game snapshot reflects the corresponding decrease, avoiding a double subtraction.
- Added “Sold elsewhere · close order” for unmatched active market orders. This permanently deletes that Warframe.market sell order and does not change game inventory.
