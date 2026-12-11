# Architecture

The first increment of `ibkr-portfolio-view` provides a read-only
current-position snapshot. It intentionally does not reconstruct a transaction
ledger or retain snapshot history.

## System Boundaries & Responsibilities

- **`domain.py`**: Immutable, broker-independent value objects representing
  instruments, positions, and portfolio snapshots. Instrument metadata and
  position values are separate models.
- **`service.py`**: Coordinates the refresh use case via narrow source and
  repository protocols without depending on IBKR or SQLite details.
- **`broker.py`**: Provides a synchronous entry point wrapping an isolated
  `asyncio` session via `ib_async`. Enforces read-only mode, positive client
  IDs, per-instrument request timeouts, and explicit synchronization checks.
  Reads optional ISIN identifiers from contract details. Always disconnects on
  exit, including on mapping or timeout errors.
- **`storage.py`**: SQLite persistence adapter. Replaces snapshot metadata and
  all current positions atomically within a single transaction. Upserts IBKR
  instrument metadata, including an optional ISIN, into `instruments`, retaining
  instruments even after they are no longer held. Stores user-entered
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
- **`web.py`**: Flask presentation layer and composition root. `GET` endpoints
  read persisted data only; refresh and assessment changes require `POST` with
  a valid session CSRF token. Instrument detail pages show stored IBKR metadata
  and allow assessment fields to be edited. A read-only CSV download exports
  current stock positions joined with instrument metadata. An in-process lock
  rejects concurrent refresh requests (designed for a single local server process).
  The overview is led by `instruments`; it joins current positions and renders
  a quantity of `0` for instruments without a position row.

## Data Flow & Runtime Guarantees

```text
Browser POST (CSRF-validated)
  → Refresh Service (in-process lock)
  → IBKR Broker Adapter (isolated asyncio session, read-only)
  → Complete Snapshot (all contract details resolved)
  → SQLite Atomic Transaction (replace snapshot & positions)
  → HTTP Redirect → Render Saved Snapshot (HTML-escaped)

Overview link → Instrument detail (persisted instrument and assessment)
  → CSRF-validated POST → Save assessment with UTC update timestamp

Overview export link → CSV of current STK positions and instrument fields
```

- **Authentication & Valuation:** TWS / IB Gateway handles brokerage
  authentication; the application stores no credentials. Valuations come
  directly from IBKR account updates rather than an external quote feed. Missing
  valuation fields are stored as `NULL` rather than fabricated.
- **Atomicity & Failure Isolation:** Every instrument detail request has a
  timeout (total refresh time scales with portfolio size). Any timeout or error
  aborts the refresh before database writes occur, leaving the prior snapshot
  intact.
- **Empty Portfolios:** Snapshot metadata distinguishes a valid empty
  portfolio import from a state where no import has ever occurred.

## Evolution & Schema Design

- **Future Extensions:** Historical transactions should be stored in dedicated
  tables keyed by stable broker event IDs.
- **Migrations:** Creation of `instruments` backfills existing contract data
  from legacy `positions` rows. The legacy position metadata columns are
  removed from `positions` after instrument backfill. The optional `isin` column is added to existing
  `instruments` tables. `update_timestamp`, stability values, and `earnings_date`
  are added to existing `instrument_assessments` tables as needed. Existing
  KxV columns are renamed to the new buy columns, and sell columns and net
  margin columns are added. Use explicit schema migrations for subsequent
  schema changes.

## Verification Status

Core storage, broker, and web rules were developed test-first and are verified
by automated unit/integration tests covering:
- Idempotent snapshot replacement, closed positions, and empty portfolios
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

*Pending practical verification:* Live TWS / IB Gateway edge cases and native
execution on macOS and Linux.