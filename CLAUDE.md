# CLAUDE.md

Python 3.12+ project managed with uv. Browser automation via Playwright (sync or async API), CLI via Typer.

## Layout
- `src/amazon_orders_invoices/` — package code
  - `cli.py` entry point, `config.py` settings from `AOI_*` env vars
  - `amazon_api.py` JSON endpoints behind amazon.com/b2b/invoices; `site.py` URLs (all Amazon-specific knowledge lives in these two)
  - `models.py` LedgerEntry/Stage, `matching.py` payment→invoice matching, `fetch.py` ledger + document download
  - `filing.py` plans then applies moves into the Drive folder layout (plan is shown before `--apply`)
  - `signing.py` stamps `AOI_SIGNATURE` (font per `AOI_SIGNATURE_STYLE`) under the page 1 total (`sign` command; only on invoices the user names)
  - `status.py` read-only snapshot of where each invoice stands (downloaded/filed/signed) for the window
  - `web.py` checklist window (`ui` command): local server, one job at a time; `ui/` holds its page. Everything needs the per-run secret; keep the Host/Origin checks
  - `browser.py` login and `discover` (records pages + network for reverse-engineering)
- `docs/amazon-business-model.md` — how Amazon's invoices/payments/credits relate, and the API
- `tests/` — pytest; mark tests that launch a browser with `@pytest.mark.browser`

## Commands
- Install: `uv sync`
- Lint/format: `uv run ruff check . && uv run ruff format .`
- Types: `uv run mypy` (strict)
- Tests: `uv run pytest -m "not browser"` (browser tests need Chromium; set `AOI_BROWSER_PATH` if Playwright's own isn't installed)

## Rules
- Never commit login state, `.env`, a real signature or initials, or downloaded orders/invoices. These hold personal financial data.
- Never hardcode Amazon credentials. Login happens interactively once (headed browser), then the session is reused from `storage_state.json`.
- Keep Amazon-specific knowledge (URLs, endpoints, field names) in `site.py` / `amazon_api.py` so site changes are cheap to fix.
- Never write request headers to disk; they carry session cookies and CSRF tokens.
