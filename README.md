# amazon-orders-invoices

Pulls Amazon orders and their invoices through a real browser (Playwright), matches each order to its invoice and payment, and files them into folders.

Amazon's Business API needs approval, so this drives the website instead. Status: scaffolding only, no scraping logic yet.

## Setup

Requires [uv](https://docs.astral.sh/uv/) and Python 3.12+.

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

```bash
uv run amazon-invoices --help
```

## Development

```bash
uv run pre-commit install
```

```bash
uv run ruff check . && uv run ruff format --check . && uv run mypy && uv run pytest
```

Tests marked `browser` launch a real browser and are skipped in CI.

## Data and privacy

Login cookies (`.data/`), `.env`, and everything downloaded (`output/`, `*.pdf`) are git-ignored. Don't commit them.

## License

Apache-2.0
