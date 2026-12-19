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
