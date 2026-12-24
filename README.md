# amazon-orders-invoices

Pulls Amazon orders and their invoices through a real browser (Playwright), matches each order to its invoice and payment, and files them into folders.

Amazon's Business API needs approval, so this drives the website instead. Status: scaffolding only, no scraping logic yet.

## Setup

Requires [uv](https://docs.astral.sh/uv/) (it installs Python 3.12 for you). Commands below work in bash and PowerShell.

```bash
uv sync
```

```bash
uv run playwright install chromium
```

```bash
cp .env.example .env
```

## Usage

Sign in once (visible browser, handle 2FA yourself). The session is saved to `.data/storage_state.json`:

```bash
uv run amazon-invoices login
```

Map the site: opens a browser and saves HTML, a screenshot, and any downloads for every page you visit into `.data/discovery/<timestamp>/`:

```bash
uv run amazon-invoices discover
```

Pull every invoice, payment and credit memo, download missing PDFs into `.data/documents/`, and print how payments match invoices:

```bash
uv run amazon-invoices fetch
```

File everything into your Google Drive Amazon folder. Set `AOI_OUTPUT_DIR` in `.env` (or pass `--to`). The first command only shows what would change; `--apply` does it:

```bash
uv run amazon-invoices file
```

```bash
uv run amazon-invoices file --apply
```

Sign invoices you've approved. Put your initials or full name in `.env` as `AOI_SIGNATURE`; it's stamped in handwriting under "Amount due" on page 1. Set `AOI_SIGNATURE_STYLE` to `print` (default), `cursive`, `flowing` (slanted, thin pen) or `rounded` (looped). Name the invoices, or use `--unpaid` or `--all`. Like `file`, it only previews until you add `--apply`:

```bash
uv run amazon-invoices sign 1ABC-23DE-FGH4
```

```bash
uv run amazon-invoices sign 1ABC-23DE-FGH4 --apply
```

Filed PDFs are signed in place, wherever they are in the Amazon folder. Untouched originals are kept in `.data/originals/`. Already signed invoices are skipped. To redo one, copy its original back first.

Folders: `Unpaid invoices/` and `Payments Processing/` stay at the top as working queues. Paid payments go to `Service Year <YYYY>/Q<n> (<months>)/Payment - <id>/` with the receipt, detail, invoices, credit memos and a summary. Service years run September to August and are named by the year they end in (Service Year 2026 = Sep 2025 to Aug 2026; Q1 = Sep-Nov). A payment's quarter comes from the date it was sent. `Amazon index.csv` links every order, invoice and payment. Existing hand-filed folders keep their names and are moved into place; nothing is deleted except folders the tool just emptied.

## Development

```bash
uv run pre-commit install
```

```bash
uv run ruff check .
```

```bash
uv run ruff format --check .
```

```bash
uv run mypy
```

```bash
uv run pytest
```

Tests marked `browser` launch a real browser and are skipped in CI.

## Data and privacy

Login cookies (`.data/`), `.env`, and everything downloaded (`output/`, `*.pdf`) are git-ignored. Don't commit them.

## License

Apache-2.0. The bundled handwriting fonts (Nothing You Could Do, Cedarville Cursive, Mr De Haviland, Sacramento) are under the SIL Open Font License; see `src/amazon_orders_invoices/fonts/`.
