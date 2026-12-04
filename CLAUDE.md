# CLAUDE.md

Python 3.12+ project managed with uv. Browser automation via Playwright (sync or async API), CLI via Typer.

## Layout
- `src/amazon_orders_invoices/` — package code (`cli.py` entry point, `config.py` settings from `AOI_*` env vars)
- `tests/` — pytest; mark tests that launch a browser with `@pytest.mark.browser`

## Commands
- Install: `uv sync`
- Lint/format: `uv run ruff check . && uv run ruff format .`
- Types: `uv run mypy` (strict)
- Tests: `uv run pytest -m "not browser"`

## Rules
- Never commit login state, `.env`, or downloaded orders/invoices. These hold personal financial data.
- Never hardcode Amazon credentials. Login happens interactively once (headed browser), then the session is reused from `storage_state.json`.
- Keep scraping selectors isolated in one module so site changes are cheap to fix.
