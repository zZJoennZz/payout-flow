"""Unit tests for read-only payout discovery (no Shopify network requests)."""
import unittest
from unittest.mock import patch

from modules.shopify.client import ShopifyConnectionError
from modules.shopify.payouts import list_completed_payouts, preview_payout


PAYOUT = {
    "id": "gid://shopify/ShopifyPaymentsPayout/123",
    "legacyResourceId": "123",
    "issuedAt": "2026-12-01T00:00:00Z",
    "status": "PAID",
    "transactionType": "DEPOSIT",
    "net": {"amount": "12.00", "currencyCode": "USD"},
}


class PayoutTests(unittest.TestCase):
    @patch("modules.shopify.payouts.graphql")
    @patch("modules.shopify.payouts.store_settings")
    def test_paid_payouts_and_cursor(self, settings, graphql):
        settings.return_value = {"shop": "dragonflycakes.myshopify.com"}
        graphql.return_value = {
            "shopifyPaymentsAccount": {
                "payouts": {
                    "nodes": [PAYOUT, {**PAYOUT, "status": "SCHEDULED"}],
                    "pageInfo": {"hasNextPage": True, "endCursor": "next"},
                }
            }
        }
        result = list_completed_payouts()
        self.assertEqual(result["payouts"], [PAYOUT])
        self.assertEqual(result["next_cursor"], "next")
        self.assertEqual(graphql.call_args.args[1].count("query Payouts"), 1)

    @patch("modules.shopify.payouts.graphql")
    @patch("modules.shopify.payouts.store_settings")
    def test_preview_matches_payout_and_paginates(self, settings, graphql):
        settings.return_value = {"shop": "dragonflycakes.myshopify.com"}
        graphql.side_effect = [
            {"shopifyPaymentsAccount": {"payouts": {"nodes": [PAYOUT]}}},
            {"shopifyPaymentsAccount": {"balanceTransactions": {
                "nodes": [{"id": "tx1", "associatedPayout": {"id": PAYOUT["id"]}}],
                "pageInfo": {"hasNextPage": True, "endCursor": "cursor2"}
            }}},
        ]
        result = preview_payout("dragonfly", "123")
        self.assertEqual(result["transactions"][0]["id"], "tx1")
        self.assertEqual(result["next_cursor"], "cursor2")
        self.assertEqual(
            graphql.call_args.kwargs["variables"]["search"],
            "payments_transfer_id:123",
        )

    @patch("modules.shopify.payouts.graphql")
    @patch("modules.shopify.payouts.store_settings")
    def test_rejects_wrong_payout_transactions(self, settings, graphql):
        settings.return_value = {}
        graphql.side_effect = [
            {"shopifyPaymentsAccount": {"payouts": {"nodes": [PAYOUT]}}},
            {"shopifyPaymentsAccount": {"balanceTransactions": {
                "nodes": [{"associatedPayout": {"id": "different"}}],
                "pageInfo": {"hasNextPage": False}
            }}},
        ]
        with self.assertRaises(ShopifyConnectionError):
            preview_payout("dragonfly", "123")

    def test_rejects_invalid_id(self):
        for value in ("", "-1", "1:2", "abc", "1 OR status:paid"):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    preview_payout("dragonfly", value)

    @patch("modules.shopify.payouts.graphql")
    @patch("modules.shopify.payouts.store_settings")
    def test_requires_exact_paid_payout(self, settings, graphql):
        settings.return_value = {}
        graphql.return_value = {
            "shopifyPaymentsAccount": {
                "payouts": {"nodes": [{**PAYOUT, "status": "SCHEDULED"}]}
            }
        }
        with self.assertRaises(LookupError):
            preview_payout("dragonfly", "123")

    @patch("modules.shopify.payouts.graphql")
    @patch("modules.shopify.payouts.store_settings")
    def test_missing_payments_account(self, settings, graphql):
        settings.return_value = {}
        graphql.return_value = {"shopifyPaymentsAccount": None}
        with self.assertRaises(ShopifyConnectionError):
            list_completed_payouts()


if __name__ == "__main__":
    unittest.main()
