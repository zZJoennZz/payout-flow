# Shopify integration (read-only preview)

PayoutFlow connects independently to CCS (`standard`) and Dragonfly (`dragonfly`).
The Dragonfly connection is configured using `SHOPIFY_DF_SHOP`,
`SHOPIFY_DF_CLIENT_ID`, and `SHOPIFY_DF_CLIENT_SECRET` in local `.env`.
Use a store-owned Shopify app installed on the store and eligible for the
client-credentials grant.

## Dragonfly payout preview

1. Start PayoutFlow and open **Shopify → View Dragonfly payouts**,
   or navigate to `/shopify/dragonfly/payouts`.
2. The page lists paid payouts with issue date, payout ID, type, and net amount.
3. Select **Preview transactions** to inspect Shopify Payments balance
   transactions, including gross, fee, net, source type and associated order ID.
4. Use **Next page** to navigate through paginated results.

This module uses Shopify Admin GraphQL API version `SHOPIFY_API_VERSION`
(default `2026-10`), specifically `shopifyPaymentsAccount.payouts` and
`shopifyPaymentsAccount.balanceTransactions`. The app needs suitable Shopify
Payments read scopes and payout-view permission.

**Read-only limitation:** Nothing is imported into the PayoutFlow database,
categorized, reconciled, or submitted to QuickBooks by these pages. Shopify
values are not yet validated against downloaded payout CSVs. Existing CSV
uploads, manual review, and explicit QuickBooks posting controls remain unchanged.

## Tests

```bash
python -m unittest discover -s modules/shopify/tests -v
```

Unit tests use mocks and do not connect to a real Shopify store.
Validate against a real Dragonfly payout and its CSV export before
implementing reconciliation and batch imports. No secrets or raw financial
records should be committed.

## Dragonfly "Total sales by sale id" report

Navigate to **Shopify → View Dragonfly sales report** or
`/shopify/dragonfly/sales`. Select dates, preview up to 100 rows, and download
the complete retrieved sales data as a CSV for comparison with a manually
exported Shopify Analytics report.

The query matches the saved report's metrics and grouping:

```shopifyql
FROM sales
  SHOW gross_sales, discounts, sales_reversals, net_sales, taxes, total_sales
  GROUP BY sale_id, order_name, product_type, day
  SINCE 2026-12-01 UNTIL 2026-12-10
  ORDER BY day ASC
  LIMIT 1000 OFFSET 0
```

The application supplies the selected dates and increments OFFSET until a
short page is returned. It intentionally omits `VISUALIZE` (not needed for
tabular export) and `WITH TOTALS` (not sales detail rows). The exported CSV
includes `Sale ID`, `Order name`, `Product type`, `Day`, and the six
financial metrics. ShopifyQL requires the `read_reports` scope and may
require Level 2 protected customer data access.

The exporter rejects parse errors/warnings, unexpected columns or rows, and
results exceeding 20,000 rows. For larger exports, select shorter date windows.
ShopifyQL OFFSET pages should be checked for consistency on live data,
especially for days with many sales rows. **Do not use the CSV for
QuickBooks posting until parity against a native Shopify export is proven.**
Download does not create PayoutFlow batches.
