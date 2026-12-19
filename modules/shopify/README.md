# Shopify connection foundation

- CCS uses the existing `standard` processing profile.
- Dragonfly uses the existing `dragonfly` processing profile.
- Credentials are configured separately for each store in local `.env`.
- Only read-only store identity checks are implemented in this phase.
- A store-owned Shopify app installation supporting client-credentials auth is required.
  For other ownership/authorization arrangements, implement the appropriate OAuth
  authorization-code flow before using the connection.
- The existing CSV upload, categorization, review, and QuickBooks posting paths are
  unchanged. **No API-imported batch should be allowed to post until reconciliation
  against Shopify exports has been validated.**
- Shopify tokens and raw financial records must not be committed to Git.

Next: payout discovery, transaction pagination, sales-line reconstruction,
CSV parity checks, manual approval, duplicate import protection, and tests.
