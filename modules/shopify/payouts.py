"""Read-only Shopify Payments payout discovery and transaction preview."""
import re

from .client import ShopifyConnectionError, graphql, store_settings

PAYOUT_QUERY = """
query Payouts($after: String) {
  shopifyPaymentsAccount {
    payouts(first: 25, after: $after, query: "status:paid",
            sortKey: ISSUED_AT, reverse: true) {
      nodes {
        id
        legacyResourceId
        issuedAt
        status
        transactionType
        net { amount currencyCode }
      }
      pageInfo { hasNextPage endCursor }
    }
  }
}
"""

PAYOUT_DETAIL_QUERY = """
query SelectedPayout($search: String!) {
  shopifyPaymentsAccount {
    payouts(first: 1, query: $search) {
      nodes {
        id
        legacyResourceId
        issuedAt
        status
        transactionType
        net { amount currencyCode }
      }
    }
  }
}
"""

TRANSACTIONS_QUERY = """
query PayoutTransactions($search: String!, $after: String) {
  shopifyPaymentsAccount {
    balanceTransactions(first: 100, after: $after, query: $search) {
      nodes {
        id
        transactionDate
        type
        sourceType
        sourceId
        adjustmentReason
        associatedOrder { id name }
        associatedPayout { id status }
        amount { amount currencyCode }
        fee { amount currencyCode }
        net { amount currencyCode }
      }
      pageInfo { hasNextPage endCursor }
    }
  }
}
"""

PAYOUT_ID_PATTERN = re.compile(r"^[1-9][0-9]{0,19}$")


def _account(data):
    account = data.get("shopifyPaymentsAccount")
    if not isinstance(account, dict):
        raise ShopifyConnectionError(
            "Shopify Payments account is unavailable. Verify payout access and store setup."
        )
    return account


def list_completed_payouts(profile="dragonfly", after=None):
    settings = store_settings(profile)
    data = graphql(settings, PAYOUT_QUERY, {"after": after})
    connection = _account(data).get("payouts") or {}
    return {
        "payouts": [p for p in connection.get("nodes", []) if p.get("status") == "PAID"],
        "next_cursor": (connection.get("pageInfo") or {}).get("endCursor")
        if (connection.get("pageInfo") or {}).get("hasNextPage") else None,
    }


def preview_payout(profile, payout_id, after=None):
    if not PAYOUT_ID_PATTERN.fullmatch(str(payout_id)):
        raise ValueError("Invalid payout ID.")
    settings = store_settings(profile)
    data = graphql(settings, PAYOUT_DETAIL_QUERY, {"search": f"id:{payout_id}"})
    payouts = (_account(data).get("payouts") or {}).get("nodes") or []
    payout = next((p for p in payouts
                   if str(p.get("legacyResourceId")) == str(payout_id)
                   and p.get("status") == "PAID"), None)
    if payout is None:
        raise LookupError("Completed payout not found.")

    # Shopify's balance transaction query supports the payments_transfer_id filter.
    data = graphql(settings, TRANSACTIONS_QUERY, {
        "search": f"payments_transfer_id:{payout_id}",
        "after": after,
    })
    connection = _account(data).get("balanceTransactions") or {}
    expected_id = payout["id"]
    nodes = connection.get("nodes") or []
    # Abort rather than accidentally display transactions belonging to another payout.
    if any((node.get("associatedPayout") or {}).get("id") != expected_id
           for node in nodes):
        raise ShopifyConnectionError("Shopify returned transactions for another payout.")
    page_info = connection.get("pageInfo") or {}
    return {
        "payout": payout,
        "transactions": nodes,
        "next_cursor": page_info.get("endCursor") if page_info.get("hasNextPage") else None,
    }
