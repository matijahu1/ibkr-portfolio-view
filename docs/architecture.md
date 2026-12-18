# Architecture

## System Boundaries & Responsibilities

- **`domain.py`**: Immutable, broker-independent value objects representing
  instruments, positions, open orders, and portfolio snapshots. Instrument
  metadata, position values, and open orders are separate models.
  `Instrument.underlying_contract_id` links options to their underlying
  instrument (`None` for all other security types).
  `Snapshot.open_orders` is `None` when open orders could not be retrieved.
- **`service.py`**: Coordinates the refresh use case via narrow source and
  repository protocols without depending on IBKR or SQLite details. Before a
  refresh, it passes the IDs of stored stock instruments to the source so the
  broker can avoid re-requesting known underlying stock metadata.
- **`broker.py`**: Provides a synchronous entry point wrapping an isolated
  `asyncio` session via `ib_async`. Enforces read-only mode, positive client
  IDs, per-instrument request timeouts, and explicit synchronization checks.
  Reads optional ISIN identifiers from contract details. Always disconnects on
  exit, including on mapping or timeout errors. For options, the underlying
  contract ID is read from `underConId` in the contract details (`0` maps to
  `None`). For each held option, it requests the underlying stock contract
  details only if that stock ID is not already stored or present in the current
  instrument set, and includes newly resolved stock metadata in the snapshot.
  After positions are complete,
  reads open orders of all clients via `reqAllOpenOrders` (never
  `reqAutoOpenOrders`, so no orders are bound) within the same connection.
  Contract details are requested once per contract and also resolve
  instruments that appear only in open orders. Unset IBKR order values
  (`UNSET_DOUBLE`) and zero prices map to `None`. Combo (`BAG`) orders are
  skipped and counted; orders of other accounts are ignored. A failure while
  reading open orders is logged and yields `open_orders=None` without adding
  order-only instruments, so the complete positions can still be saved.
- **`storage.py`**: SQLite persistence adapter. Replaces snapshot metadata and
  all current positions atomically within a single transaction. Upserts IBKR
  instrument metadata, including an optional ISIN and the optional
  `underlying_contract_id` (indexed, intentionally without a foreign key since
  the underlying need not be a known instrument), into `instruments`, retaining
  stocks after they are no longer held. Options with a zero or missing position
  are removed after each successful snapshot replacement only when no open order
  or assessment references them. A missing ISIN or underlying in a later refresh
  does not erase a stored value. Stores user-entered
  valuations and notes separately in `instrument_assessments`, keyed by
  contract ID so snapshot replacements do not overwrite them. The six personal
  KxV values distinguish buy and sell targets; old KxV values migrate to the
  corresponding buy fields. Net margins are entered as percentage numbers
  without the `%` symbol. Assessment stability values and numeric inputs are
  stored as text and validated before persistence; `earnings_date` uses ISO
  date format.
  The `positions` table contains only `contract_id`, quantity, average cost,
  and market values. Instrument metadata is read exclusively from `instruments`.
  Stores monetary `Decimal` values as text to avoid floating-point precision loss.
  `open_orders` (keyed by the stable IBKR `perm_id`, referencing `instruments`)
  and the single-row `open_orders_state` (retrieval timestamp, skipped combo
  order count) are replaced in the same transaction as the positions, but only
  when the snapshot carries open orders; otherwise the stored orders remain.
- **`web.py`**: Flask presentation layer and composition root. `GET` endpoints
  read persisted data only; refresh and assessment changes require `POST` with
  a valid session CSRF token. Instrument detail pages show stored IBKR metadata
  and current position valuation fields, and allow assessment fields to be edited.
  A read-only CSV download exports
  current stock positions joined with instrument metadata. A second CSV
  download exports each distinct stock underlying a non-zero current option
  position, with quantity `1` in the export only; it does not modify positions.
  An in-process lock
  rejects concurrent refresh requests (designed for a single local server process).
  The overview is led by `instruments`; it joins current positions and renders
  a quantity of `0` for instruments without a position row.
  `GET /orders` lists open orders joined with `instruments`. Detail pages of
  stocks additionally list current option positions whose underlying is the
  stock, and open orders on the stock or on such options, including the shared
  open-order status (not retrieved, outdated, skipped combo orders). Both pages share
  `base.html` with one refresh button and tab navigation; the refresh redirect
  target comes from a fixed allow-list. A warning shows both timestamps when the
  stored open orders are older than the positions.

## Data Flow & Runtime Guarantees

```text
Browser POST (CSRF-validated)
  → Refresh Service (in-process lock)
  → Existing stock contract IDs → IBKR Broker Adapter (isolated asyncio session, read-only)
  → Complete positions (all contract details resolved)
  → Missing stock-underlying details for held options (if required)
  → Open orders (all clients; on failure: None, positions continue)
  → SQLite Atomic Transaction (upsert instruments, replace positions,
    replace open orders if retrieved, remove unheld options without references)
  → HTTP Redirect → Render Saved Snapshot (HTML-escaped)

Overview link → Instrument detail (persisted instrument and assessment)
  → CSRF-validated POST → Save assessment with UTC update timestamp

Stock detail → option positions (instruments.underlying_contract_id)
  + open orders on the stock and its options (persisted data only)

Overview export links → CSV of current STK positions, or unique stock
underlyings of current OPT positions (dummy quantity `1` in that CSV only)

Open orders tab → GET /orders (persisted open orders and instruments)
```

- **Authentication & Valuation:** TWS / IB Gateway handles brokerage
  authentication; the application stores no credentials. Valuations come
  directly from IBKR account updates rather than an external quote feed. Missing
  valuation fields are stored as `NULL` rather than fabricated.
- **Atomicity & Failure Isolation:** Every instrument detail request has a
  timeout (total refresh time scales with portfolio size). Any timeout or error
  while reading positions aborts the refresh before database writes occur,
  leaving the prior snapshot intact (see *Partial Open-Order Failure* for the
  only exception).
- **Empty Portfolios:** Snapshot metadata distinguishes a valid empty
  portfolio import from a state where no import has ever occurred.
  `open_orders_state` does the same for open orders.
- **Partial Open-Order Failure:** Open orders are the only part of a refresh
  allowed to fail independently. Positions are then saved; open orders keep
  their previous state and timestamp. Options referenced by those stored orders
  are retained during zero-position cleanup. Any position-related failure still
  aborts the whole refresh.

## Evolution & Schema Design

- **Future Extensions:** Historical transactions should be stored in dedicated
  tables keyed by stable broker event IDs.
- **Migrations:** Creation of `instruments` backfills existing contract data
  from legacy `positions` rows. The legacy position metadata columns are
  removed from `positions` after instrument backfill. The optional `isin` and
  `underlying_contract_id` columns are added to existing `instruments` tables;
  existing options receive their underlying with the next successful refresh. `update_timestamp`, stability values, and `earnings_date`
  are added to existing `instrument_assessments` tables as needed. Existing
  KxV columns are renamed to the new buy columns, and sell columns and net
  margin columns are added. `open_orders` and `open_orders_state` are created
  if missing; no data backfill is required. Use explicit schema migrations for
  subsequent schema changes.

## Verification Status

Core storage, broker, and web rules were developed test-first and are verified
by automated unit/integration tests covering:
- Idempotent snapshot replacement, closed positions, and empty portfolios
- Zero-position option cleanup while retaining stocks, open-order instruments,
  and options with saved assessments
- Negative and fractional quantities, option multiplier conversion, and sorting
- Transaction rollback, account switching, and broker disconnect cleanup on failure
- HTTP `POST` refresh flow, in-process locking, CSRF protection, and HTML escaping
- Assessment persistence, UTC update timestamps, numeric validation, and links to
  instruments no longer held
- Assessment stability range checks and earnings-date validation
- Buy/sell KxV values, legacy buy-value migration, and net-margin percentage
  inputs
- Optional ISIN extraction from IBKR contract details and persistence in
  `instruments`
- CSV export column order, STK filtering, and download response
- Option-underlying CSV export deduplication, dummy quantity isolation, and
  conditional underlying metadata lookup using stored stock IDs
- Open-order mapping, unset prices, combo and foreign-account filtering,
  order-only instruments, single contract-detail request per contract, and
  partial failure keeping positions
- Option underlying mapping from contract details, retention of stored
  underlyings, option positions and open orders per underlying, and their
  rendering on stock detail pages (including empty and outdated states)
- Open-order replacement, empty order lists, retention when not retrieved,
  rollback, sorting, `/orders` rendering, refresh redirect allow-list, and
  outdated-order warning

*Pending practical verification:* Live TWS / IB Gateway edge cases and native
execution on macOS and Linux.