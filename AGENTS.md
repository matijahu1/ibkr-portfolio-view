# AGENTS.md

Guidance for AI coding agents and other contributors working in this repository.

## Project

`ibkr-portfolio-view` is a local, read-only web application for a single
Interactive Brokers (IBKR) account. It retrieves the current portfolio via TWS
or IB Gateway, stores the latest complete snapshot in SQLite, and renders a
German-language portfolio overview in a browser.

- Must remain compatible with Windows, macOS, and Linux.
- Must never submit, modify, cancel, or bind IBKR orders.

## Commands

This section gives contributors the standard commands for running automated
tests and starting the local web application without guessing paths or
environment variables. Always use the project's virtual environment (`venv`)
when available so dependencies and the expected Python interpreter are used.

### 1. Run automated tests (when changing code or verifying behavior)

Use this after code changes or TDD steps to verify that logic, storage, broker
handling, and web routes still pass. Automated tests never connect to a live
IBKR instance; they use fakes or mocks.

```powershell
# Windows PowerShell
.\venv\Scripts\python.exe -m unittest discover -s tests -v
```

```sh
# macOS / Linux
python -m unittest discover -s tests -v
```

### 2. Start the local web application (when testing or using the UI manually)

Use this when you want to open the German portfolio overview in your browser
and trigger a portfolio refresh against a running TWS or IB Gateway instance.
By default, the app listens on `http://127.0.0.1:8000`. Set `IB_PORT` to match
the API port configured in your TWS or IB Gateway (for example `7496` for TWS
live).

```powershell
# Windows PowerShell
$env:IB_PORT = "7496"
.\venv\Scripts\python.exe -m portfolio.web
```

```sh
# macOS / Linux
IB_PORT=7496 python -m portfolio.web
```

## Architecture & Module Boundaries

Read `docs/architecture.md` before making structural changes. Keep the
existing layer boundaries strict:

- `portfolio/domain.py`: immutable, broker-independent domain models.
- `portfolio/service.py`: application use cases and narrow protocols.
- `portfolio/broker.py`: `ib_async` adapter; isolate all IBKR-specific logic here.
- `portfolio/storage.py`: SQLite persistence.
- `portfolio/web.py`: Flask routes and dependency composition.
- `portfolio/templates/` & `portfolio/static/`: German user interface.

Keep user annotations and future transaction history in separate tables from the
replaceable current-position snapshot.

## Data Integrity & IBKR Safety Rules

- Persist a new snapshot only after the entire IBKR retrieval succeeds; retain
  the previous snapshot on any failure or timeout.
- Treat a successful empty snapshot as valid and clear previous positions.
- Support negative and fractional position quantities.
- Keep monetary values in their original currency and preserve `Decimal`
  precision (never convert currency amounts to `float`).
- Require a positive `IB_CLIENT_ID`; never use `0` (which binds manual TWS
  orders).
- Enforce read-only IBKR connections; never add order-related calls.
- Never commit account data, SQLite databases, API tokens, passwords, `.env`
  files, or virtual environments.

## Clean Code & Conventions

- **Clean Code:** Write clean, readable, maintainable code. Keep functions and
  methods small with a single clear responsibility, avoid duplication (DRY),
  favor shallow nesting with early returns, and handle errors explicitly.
- **Language:** Write all identifiers (variables, functions, methods, classes,
  modules), comments, tests, commit messages, and technical docs in **English**.
  - **Agent instruction files:** Write `AGENTS.md`, `CLAUDE.md`, and other
    agent-facing Markdown files in English.
  - *Exception:* Established German domain-specific financial terms (such as
    `kgv` / `KGV`) may be used directly in code, models, and schemas instead of
    awkward English translations.
- **UI and README Language:** Keep the user interface, `README.md`, and
  user-facing setup instructions in German.
- **Scope Discipline:** Prefer small, targeted changes over speculative
  abstractions. Do not incidentally implement planned features (historical
  trades, open orders, dividends, company detail pages, user-maintained `KGV` /
  rationale / forecast fields) while working on the current snapshot flow.
- **Testing (TDD):** For business rules and import behavior, write a focused
  failing test first, implement the minimal fix, and run the test suite. Stick
  to `unittest` unless there is a compelling reason to change.
- **Web Security:** Escape all data rendered into HTML. State-changing routes
  must use `POST` with session CSRF protection.

## Documentation

Update `README.md` when setup, runtime configuration, or user-visible behavior
changes.

- **Mandatory architecture documentation review:** After every code change,
  inspect `docs/architecture.md` to determine whether module boundaries,
  persistence models, or architectural invariants have changed. If any update
  is necessary, apply it in the same change; otherwise, explicitly confirm that
  no architecture documentation change is needed.
