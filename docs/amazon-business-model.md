# Amazon Business pay-by-invoice: how the records fit together

Derived from the hand-filed Google Drive folder (`Amazon/`). Example IDs below are made up but use the real formats.

## Records

| Record | ID format | Example | Where it lives on amazon.com |
|---|---|---|---|
| Order | `NNN-NNNNNNN-NNNNNNN` | `114-1234567-1234567` | `/gp/your-account/order-details?orderID=...` |
| Invoice | `XXXX-XXXX-XXXX` (alnum) | `1ABC-23DE-FGH4` | `/b2b/invoices/details?sid=amzn1.stmt...` |
| Payment | `YYMMDD-HHMMSS-hex6` | `260321-011506-a1b2c3` | `/b2b/invoices/application/.../details?invoicePaymentId=...` |

## Relationships

- **Invoice → orders is one-to-many.** One invoice can bill several orders (each line item carries its `Order #`).
- **Payment → invoices is one-to-many.** One payment (ACH deposit from the bank) is applied across several invoices. The payment's "Application details" page lists each invoice and the amount applied.
- Terms are Net 30. Each invoice has a "Payment due by" date and an "Amount due".

## Invoice PDF (`AmazonBusiness_Invoice_<invoice#>.pdf`)

Fields: invoice #, invoice date, payment due date, purchase date, purchased by, item subtotal, shipping, promos, tax, amount due, line items (description, ASIN, qty, unit price, seller, order #).

## Payment receipt

Fields: payment reference, issued by (bank + last digits), deposit amount, unapplied balance, paid by, **status** (e.g. `Applied`), and an event log:

```
Deposit requested -> Deposit initiated -> Application
```

A payment is fully settled when status is `Applied` and unapplied balance is `$0.00`.

## Payment application details

Table of `Type | Reference ID | Applied`: one `Payment` row (total) and one `Invoice` row per invoice paid.

## Current manual filing (Google Drive `Amazon/`)

```
Amazon/
├── Unpaid invoices/                       invoice PDFs not yet paid
├── Payments Processing/
│   └── <invoice#>/                        payment sent, not yet applied
│       ├── AmazonBusiness_Invoice_<invoice#>.pdf
│       └── AmazonBusiness_Payment_<invoice#>.pdf
└── Payments & Invoices/
    └── Payment - <payment-id>/            payment applied (paid)
        ├── Payment <payment-id> receipt.pdf
        ├── <payment-id> detail.pdf        (application details)
        └── AmazonBusiness_Invoice_<invoice#>.pdf   one per invoice covered
```

Lifecycle: **Unpaid → Processing → Paid.** Files move forward as the payment status changes.

## Live site findings (discovery run 1)

**Invoice list** `/b2b/invoices`: one ARIA grid (`[role=grid] [role=row]`) mixing invoices, payments and credit memos, 25 per page, paginated. CSS classes are hashed, so parsing uses roles and visible text (`site.py`).

Status label → meaning:

| Row type | Label | Folder |
|---|---|---|
| Invoice | `PENDING` (no invoice # yet) | ordered, not invoiced |
| Invoice | `Due <date>` | Unpaid |
| Invoice | `Payment processing` | Processing |
| Invoice | `Closed <date>` | Paid |
| Payment | `Applied <date>` / `Processing` / `Failed` | |
| Credit memo | `Applied <date>` | |

Links per row: invoice/credit memo → `/b2b/invoices/allocation-history?statementId=...`, payment → `/b2b/invoices/payments/<payment-id>/receipt`, order → `/gp/your-account/order-details?orderID=...`.

**Payment receipt** `/b2b/invoices/payments/<id>/receipt`: summary (reference, bank, deposit amount, unapplied balance, status) and event log. "Download" queues a document that appears in `/b2b/invoices/download/history`.

**PDF downloads** are JS buttons with no href ("Download PDF", "Download CSV (Detail)"). The resulting file is served from `/documents/download/<uuid>/AmazonBusiness_Invoice_<invoice#>.pdf`; the uuid is not in the page, so the tool must click and catch the response.

## JSON API (discovery run 2)

The invoice page is a front end over JSON endpoints. The tool loads the page once with the saved session, copies the headers the page's own request sends (CSRF token, kept in memory only), and calls these directly. `{group}` is the business group id, read from the page's own request.

| Purpose | Request |
|---|---|
| List everything | `POST /b2b/invoices/transactions/{group}` body `{offset, limit, sortDescriptor, filterValues, ...}` → `{totalTransactionsCount, transactionSummaries[]}` |
| Payment receipt | `GET /b2b/invoices/api/receipt?groupId&invoicePaymentId&invoicePaymentType=Online` |
| Start document job | `POST /b2b/invoices/api/report/downloads/{group}/initiateReportDownload` → `{jobId}` |
| Poll job | `GET .../getReportDownloadStatus?jobId` → `{status: IN_PROGRESS | ...}` |
| Get files | `GET .../getDownloadLinks?jobId&groupId` → `{downloadLinks: ["/documents/download/<uuid>/<name>.zip"]}` |

Job types:
- `PDFBulkDownload`: invoice/credit memo PDFs. Body carries `transactionsSearchRequest.filterValues.id = [{type: INVOICE, value: [<transactionIdentifier>...]}]`. Returns a zip of `AmazonBusiness_Invoice_<invoice#>.pdf`.
- `AllocationHistoryDownload` (not used: slow, CSV only): payment applications. Body `{allocationHistoryParams: {documentId: <payment-id>, documentType: "directDebit"}}`.

Transaction `type`/`status` values: `INVOICE` (PENDING, CURRENT, PAST_DUE, PAYMENT_PROCESSING, CLOSED), `CREDITS` (UNAPPLIED, PENDING, APPLIED), `PAYMENTS` (UNAPPLIED, REVIEW_ALLOCATION, ALLOCATION_UNDER_REVIEW, PROCESSING, APPLIED, FAILED), `REFUNDS` (DISBURSING, PROCESSED, ABORTED).

Useful fields: `id` (invoice/payment #), `transactionIdentifier` (statement id for PDF jobs), `statementAmount` / `originalBalance`, `balance`, `issueDate`, `dueDate`, `closedDate`, `orderId`, `originalInvoice` (credit memos), `paymentFrom`, `isBulkPdfDownloadEligible`.

## Matching payments to invoices

Authoritative: each payment's **Application details** page lists the invoices (and credit memos) it paid. Its URL comes from the receipt API: the application row with `hasApplicationDetail: true` gives `applicationId`, and the page is `/b2b/invoices/application/<applicationId>/details?groupId&invoicePaymentId&invoicePaymentType=Online`. fetch prints it to `<payment-id> detail.pdf` (what was filed by hand) and saves the parsed rows as `detail.json`.

Fallback, for payments without details: a payment's `closedDate` usually equals the `closedDate` of the invoices it paid. Only a set of same-day invoices whose net amounts sum exactly to the payment is accepted. This matters: on live data, payment 251205-... paid 3 invoices while a 4th closed the same day by other means.

Credit memo PDFs need `type: "CREDITS"` in the PDF job's id filter, not `INVOICE`.

## Still unknown

- Receipt PDFs are made by printing the receipt page (`page.pdf`), same as the PDFs filed by hand.
- Whether Amazon accepts `limit` larger than 25 on the transactions call (the tool pages either way).
