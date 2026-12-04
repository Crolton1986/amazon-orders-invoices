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

## Still to discover on the live site

- The invoice list page under `/b2b/invoices`: how paid / unpaid / processing is shown, filters, pagination.
- How the invoice PDF and payment receipt are downloaded (button, link, or print-to-PDF).
- Where in-flight (not yet applied) payments appear.
