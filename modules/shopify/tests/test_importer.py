"""Guardrail tests for Shopify-to-PayoutFlow batch staging."""
import csv
import io
import unittest
from unittest.mock import patch

from modules.shopify.importer import (
    ShopifyImportError, collect_payout, create_dragonfly_batch,
    validate_and_convert,
)


PAYOUT = {
    "id": "gid://shopify/ShopifyPaymentsPayout/123",
    "legacyResourceId": "123",
    "issuedAt": "2026-12-08T12:00:00Z",
    "status": "PAID",
    "transactionType": "DEPOSIT",
    "net": {"amount": "9.50", "currencyCode": "USD"},
}


def transaction(kind="CHARGE", order="#1001", amount="10.00", fee="0.50", net="9.50"):
    return {
        "id": "gid://shopify/ShopifyPaymentsBalanceTransaction/987",
        "type": kind,
        "transactionDate": "2026-12-07T12:00:00Z",
        "associatedOrder": {"name": order} if order else None,
        "amount": {"amount": amount, "currencyCode": "USD"},
        "fee": {"amount": fee, "currencyCode": "USD"},
        "net": {"amount": net, "currencyCode": "USD"},
    }


SALES = [{"order_name": "#1001", "total_sales": "10.00",
          "sale_id": "x", "product_type": "Wholesale"}]


class ImportGuardTests(unittest.TestCase):
    def test_converts_balanced_payout(self):
        data, summary = validate_and_convert(PAYOUT, [transaction()], SALES)
        rows = list(csv.DictReader(io.StringIO(data)))
        self.assertEqual(summary["net"], "9.50")
        self.assertEqual(rows[0]["Order"], "#1001")
        self.assertEqual(rows[0]["Reference"], "123")
        self.assertEqual(rows[0]["Fee"], "0.50")

    def test_rejects_unsupported_adjustment(self):
        with self.assertRaisesRegex(ShopifyImportError, "Unsupported"):
            validate_and_convert(PAYOUT, [transaction(kind="ADJUSTMENT")], SALES)

    def test_rejects_unmatched_order(self):
        with self.assertRaisesRegex(ShopifyImportError, "missing"):
            validate_and_convert(PAYOUT, [transaction(order="#1002")], SALES)

    def test_rejects_unbalanced_payout(self):
        wrong = {**PAYOUT, "net": {"amount": "9.49", "currencyCode": "USD"}}
        with self.assertRaisesRegex(ShopifyImportError, "differs"):
            validate_and_convert(wrong, [transaction()], SALES)

    def test_rejects_currency_mismatch(self):
        tx = transaction()
        tx["fee"] = {"amount": "0.50", "currencyCode": "CAD"}
        with self.assertRaisesRegex(ShopifyImportError, "currency"):
            validate_and_convert(PAYOUT, [tx], SALES)

    @patch("modules.shopify.importer.preview_payout")
    def test_collects_all_pages(self, fetch):
        fetch.side_effect = [
            {"payout": PAYOUT, "transactions": [transaction()],
             "next_cursor": "second"},
            {"payout": PAYOUT, "transactions": [{**transaction(), "id": "tx2"}],
             "next_cursor": None},
        ]
        payout, txs = collect_payout("123")
        self.assertEqual(len(txs), 2)
        self.assertEqual(payout["id"], PAYOUT["id"])

    @patch("modules.shopify.importer.preview_payout")
    def test_rejects_duplicate_transaction(self, fetch):
        fetch.side_effect = [
            {"payout": PAYOUT, "transactions": [transaction()],
             "next_cursor": "next"},
            {"payout": PAYOUT, "transactions": [transaction()],
             "next_cursor": None},
        ]
        with self.assertRaisesRegex(ShopifyImportError, "Duplicate"):
            collect_payout("123")

    @patch("modules.shopify.importer.create_batch", return_value="batch123")
    @patch("modules.shopify.importer.fetch_sales_report")
    @patch("modules.shopify.importer.collect_payout")
    def test_stages_existing_batch_format(self, collect, sales, create):
        collect.return_value = (PAYOUT, [transaction()])
        sales.return_value = {"rows": [{**SALES[0],
            "day": "2026-12-07", "gross_sales": "10.00",
            "discounts": "0.00", "sales_reversals": "0.00",
            "net_sales": "10.00", "taxes": "0.00"}]}
        batch_id, summary = create_dragonfly_batch("123", "2026-01-01", "2026-12-08")
        self.assertEqual(batch_id, "batch123")
        self.assertEqual(create.call_args.kwargs["profile"], "dragonfly")
        self.assertEqual(create.call_args.kwargs["source_ref"], "123")
        payout_file = create.call_args.kwargs["payout_files"][0]
        self.assertIn("Payout Date", payout_file.stream.read().decode("utf-8-sig"))
        self.assertEqual(summary["count"], 1)


if __name__ == "__main__":
    unittest.main()
