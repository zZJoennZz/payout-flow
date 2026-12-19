"""Tests for ShopifyQL sales export with no live API requests."""
import csv
import io
import unittest
from datetime import date
from unittest.mock import patch

from modules.shopify.client import ShopifyConnectionError
from modules.shopify.sales import (
    FIELDS, PAGE_SIZE, _parse_rows, build_query, fetch_sales_report,
    reporting_period, sales_csv,
)


def make_row(identifier="1"):
    return {
        "sale_id": identifier,
        "order_name": "#1001",
        "product_type": "Wholesale",
        "day": "2026-12-01",
        "gross_sales": "10.00",
        "discounts": "0.00",
        "sales_reversals": "0.00",
        "net_sales": "10.00",
        "taxes": "0.00",
        "total_sales": "10.00",
    }


def make_response(rows, errors=None, warnings=None):
    return {"shopifyqlQuery": {
        "tableData": {
            "columns": [{"name": name} for name in FIELDS],
            "rows": rows,
        },
        "parseErrors": errors or [],
        "parseWarnings": warnings or [],
    }}


class SalesReportTests(unittest.TestCase):
    def test_report_query_and_period(self):
        first, last = reporting_period(
            "2026-12-01", "2026-12-10", today=date(2026, 12, 19)
        )
        q = build_query(first, last, PAGE_SIZE)
        self.assertIn("GROUP BY sale_id, order_name, product_type, day", q)
        self.assertIn("SINCE 2026-12-01 UNTIL 2026-12-10", q)
        self.assertIn("LIMIT 1000 OFFSET 1000", q)
        self.assertNotIn("VISUALIZE", q)
        self.assertNotIn("WITH TOTALS", q)

    def test_invalid_period(self):
        with self.assertRaises(ValueError):
            reporting_period("2026-12-11", "2026-12-01")
        with self.assertRaises(ValueError):
            reporting_period("2026-12-01", "2026-12-20",
                             today=date(2026, 12, 19))

    @patch("modules.shopify.sales.graphql")
    @patch("modules.shopify.sales.store_settings")
    def test_pagination_and_csv(self, settings, graphql):
        settings.return_value = {"shop": "dragonflycakes.myshopify.com"}
        graphql.side_effect = [
            make_response([make_row(str(i)) for i in range(1000)]),
            make_response([make_row("last")]),
        ]
        result = fetch_sales_report("dragonfly", "2026-12-01", "2026-12-10")
        self.assertEqual(result["count"], 1001)
        self.assertEqual(graphql.call_count, 2)
        self.assertIn("OFFSET 1000", graphql.call_args.args[2]["query"])
        parsed = list(csv.DictReader(io.StringIO(sales_csv(result["rows"]))))
        self.assertEqual(len(parsed), 1001)
        self.assertEqual(parsed[-1]["Sale ID"], "last")
        self.assertEqual(parsed[-1]["Order name"], "#1001")
        self.assertEqual(parsed[-1]["Product type"], "Wholesale")
        self.assertEqual(parsed[-1]["Total sales"], "10.00")

    def test_rejects_missing_columns(self):
        with self.assertRaises(ShopifyConnectionError):
            _parse_rows({"shopifyqlQuery": {
                "tableData": {"columns": [], "rows": [make_row()]},
                "parseErrors": [], "parseWarnings": [],
            }})

    def test_rejects_parse_errors_and_warnings(self):
        for values in ({"parseErrors": ["invalid field"]},
                       {"parseWarnings": ["ambiguous report"]}):
            with self.subTest(values=values):
                response = make_response([make_row()])
                response["shopifyqlQuery"].update(values)
                with self.assertRaises(ShopifyConnectionError):
                    _parse_rows(response)

    def test_rejects_missing_order(self):
        row = make_row()
        row["order_name"] = None
        with self.assertRaises(ShopifyConnectionError):
            _parse_rows(make_response([row]))


if __name__ == "__main__":
    unittest.main()
