# amazon-orders-invoices

Pulls Amazon orders and their invoices through a real browser (Playwright), matches each order to its invoice and payment, and files them into folders.

Amazon's Business API needs approval, so this drives the website instead.

## First-time setup

Commands are for Windows PowerShell, run in the project folder. Requires [uv](https://docs.astral.sh/uv/), which installs Python 3.12 for you.

```powershell
uv sync
```

```powershell
uv run playwright install chromium
```

```powershell
Copy-Item .env.example .env
```

Skip that last command if you already have a `.env`; it would overwrite it. Then edit `.env`:

```
AOI_OUTPUT_DIR=G:\My Drive\Amazon
AOI_SIGNATURE=Your Name
AOI_SIGNATURE_STYLE=print
```

Styles are `print`, `cursive`, `flowing` (slanted, thin pen) and `rounded` (looped).

## The checklist window

Double-click `Amazon invoices.cmd` in the project folder, or run:

```powershell
uv run amazon-invoices ui
```

A checklist opens in Chrome, grouped by your Drive folders. A PowerShell window stays open behind it; closing that one stops the tool. Google Drive for desktop must be running.

1. **Log in** opens Amazon in its own window. Sign in there, then click "I'm signed in" in the checklist. The login is saved, so you only repeat this when it expires.
2. **Fetch from Amazon** gets new invoices and payments and downloads their PDFs to this PC. Drive isn't touched.
3. **Preview filing** lists every change to Drive. Nothing moves until you click File.
4. Click an invoice to see its PDF, with tabs for the payment receipt and detail. Sign it there, or tick several and use **Sign selected**.

Invoices initialed by hand in colored ink show as "By hand" and are left alone. **Refresh** looks at Drive again after you change something there yourself.

Only this PC can open the window. Close it before updating the tool.

## Regular run from PowerShell

The same steps as commands, if you prefer them or the window won't open.


`file` and `sign` only preview until you add `--apply`. Google Drive for desktop must be running.

### 1. Update the tool

```powershell
git switch main
```

```powershell
git pull
```

```powershell
uv sync
```

### 2. Sign in to Amazon

```powershell
uv run amazon-invoices login
```

A browser opens. Sign in, handle 2FA yourself, wait for your orders to load, then press Enter in PowerShell. The session is saved to `.data/storage_state.json` and reused, so you can skip this step while it's still valid.

### 3. Pull the latest from Amazon

Gets every invoice, payment and credit memo, downloads the PDFs you don't have yet into `.data/documents/`, and prints how payments match invoices:

```powershell
uv run amazon-invoices fetch
```

If it says you're not signed in, repeat step 2 and fetch again. Check any line marked `MISMATCH` or `problem` before going on.

### 4. File into Google Drive

Preview, then apply:

```powershell
uv run amazon-invoices file
```

```powershell
uv run amazon-invoices file --apply
```

New unpaid invoices land in `Unpaid invoices`. Invoices that have since been paid move to their payment's folder, and signed ones stay signed.

### 5. Review the unpaid invoices

Open the folder, read each PDF and note the numbers you approve:

```powershell
ii "G:\My Drive\Amazon\Unpaid invoices"
```

### 6. Sign the ones you approve

Close the PDFs first. Preview with your invoice numbers (as many as you like, separated by spaces), then apply:

```powershell
uv run amazon-invoices sign 1ABC-23DE-FGH4 1XYZ-98WV-UTS7
```

```powershell
uv run amazon-invoices sign 1ABC-23DE-FGH4 1XYZ-98WV-UTS7 --apply
```

If you approve every unpaid invoice, use `--unpaid` instead of the numbers. `--all` includes paid ones too.

The signature goes under "Amount due" on page 1. PDFs are signed in place, and already signed invoices are skipped, and so are ones initialed by hand in colored ink.

### Redo a signature

Untouched originals are kept in `.data/originals/`. Copy the original back over the signed PDF, then repeat step 6:

```powershell
Copy-Item ".data\originals\AmazonBusiness_Invoice_1ABC-23DE-FGH4.pdf" "G:\My Drive\Amazon\Unpaid invoices"
```

If the invoice has been paid, use its payment folder as the destination.

## Folder layout

`Unpaid invoices/` and `Payments Processing/` stay at the top as working queues. Paid payments go to `Service Year <YYYY>/Q<n> (<months>)/Payment - <id>/` with the receipt, detail, invoices, credit memos and a summary. Service years run September to August and are named by the year they end in (Service Year 2026 = Sep 2025 to Aug 2026; Q1 = Sep-Nov). A payment's quarter comes from the date it was sent. `Amazon index.csv` links every order, invoice and payment. Existing hand-filed folders keep their names and are moved into place; nothing is deleted except folders the tool just emptied.

## Mapping the site

If Amazon changes its pages, `discover` opens a browser and saves HTML, a screenshot, and any downloads for every page you visit into `.data/discovery/<timestamp>/`:

```bash
uv run amazon-invoices discover
```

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
