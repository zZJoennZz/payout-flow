"""Guarded Shopify payout-to-batch adapter. No QuickBooks operations."""
import csv
import io
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from collections import defaultdict

from werkzeug.datastructures import FileStorage

from services.batches import create_batch
from .client import ShopifyConnectionError
from .payouts import preview_payout
from .sales import fetch_sales_report, sales_csv

CENT = Decimal("0.01")
MAX_TRANSACTIONS = 10000
PAYOUT_HEADER = (
    "Payout Date", "Transaction Date", "Order", "Amount", "Fee", "Net", "Reference"
)


class ShopifyImportError(ValueError):
    pass


def money(value):
    try:
        result = Decimal(str(value)).quantize(CENT)
    except (InvalidOperation, TypeError):
        raise ShopifyImportError("Shopify returned an invalid monetary value.") from None
    if not result.is_finite():
        raise ShopifyImportError("Shopify returned a non-finite monetary value.")
    return result


def collect_payout(payout_id):
    """Retrieve every transaction, refusing cyclic pages or missing results."""
    first = preview_payout("dragonfly", payout_id)
    payout = first["payout"]
    rows = list(first["transactions"])
    next_cursor = first["next_cursor"]
    seen = set()
    while next_cursor:
        if next_cursor in seen or len(rows) >= MAX_TRANSACTIONS:
            raise ShopifyImportError("Payout pagination incomplete; cannot import.")
        seen.add(next_cursor)
        page = preview_payout("dragonfly", payout_id, after=next_cursor)
        if page["payout"]["id"] != payout["id"]:
            raise ShopifyImportError("Payout changed during retrieval.")
        rows.extend(page["transactions"])
        next_cursor = page["next_cursor"]
    if not rows or len(rows) > MAX_TRANSACTIONS:
        raise ShopifyImportError("Payout has no transactions or exceeds safety limit.")
    ids = [row.get("id") for row in rows]
    if any(not value for value in ids) or len(set(ids)) != len(ids):
        raise ShopifyImportError("Duplicate or missing payout transaction ID.")
    return payout, rows


def _money_field(row, field, currency):
    field_value = row.get(field)
    if not isinstance(field_value, dict) or field_value.get("currencyCode") != currency:
        raise ShopifyImportError("Payout transaction currency mismatch.")
    return money(field_value.get("amount"))


def validate_and_convert(payout, transactions, sales_rows):
    """Only standard order charges/refunds can enter automated categorization."""
    if payout.get("status") != "PAID" or payout.get("transactionType") != "DEPOSIT":
        raise ShopifyImportError("Only paid deposit payouts are eligible.")
    try:
        payout_day = datetime.fromisoformat(
            payout["issuedAt"].replace("Z", "+00:00")
        ).astimezone(timezone.utc).date().isoformat()
    except (KeyError, ValueError, AttributeError):
        raise ShopifyImportError("Payout issue date is invalid.") from None
    net_summary = payout.get("net") or {}
    currency = net_summary.get("currencyCode")
    if not currency:
        raise ShopifyImportError("Payout currency is missing.")
    expected_net = money(net_summary.get("amount"))

    sales_by_order = defaultdict(Decimal)
    for row in sales_rows:
        name = str(row.get("order_name") or "").strip()
        if name:
            sales_by_order[name] += money(row.get("total_sales"))
    output_rows = []
    total_gross = total_fees = total_net = Decimal("0.00")
    for tx in transactions:
        kind = tx.get("type")
        if kind not in ("CHARGE", "REFUND"):
            raise ShopifyImportError(
                f"Unsupported payout transaction type: {str(kind)[:60]}. "
                "Use the manual CSV review workflow."
            )
        order = (tx.get("associatedOrder") or {}).get("name")
        if not isinstance(order, str) or not order.strip():
            raise ShopifyImportError("Transaction has no associated order name.")
        order = order.strip()
        if order not in sales_by_order or sales_by_order[order] == 0:
            raise ShopifyImportError(
                f"Order {order[:80]} is missing or zero in the selected sales report. "
                "Expand the reporting dates or use manual review."
            )
        gross = _money_field(tx, "amount", currency)
        fee = _money_field(tx, "fee", currency)
        net = _money_field(tx, "net", currency)
        if fee < 0 or gross - fee != net:
            raise ShopifyImportError("Payout transaction gross, fee and net do not balance.")
        if kind == "CHARGE" and gross <= 0:
            raise ShopifyImportError("Charge amount must be positive.")
        if kind == "REFUND" and gross >= 0:
            raise ShopifyImportError("Refund amount must be negative.")
        try:
            transaction_day = datetime.fromisoformat(
                tx["transactionDate"].replace("Z", "+00:00")
            ).astimezone(timezone.utc).date().isoformat()
        except (KeyError, ValueError, AttributeError):
            raise ShopifyImportError("Transaction date is invalid.") from None
        output_rows.append({
            "Payout Date": payout_day,
            "Transaction Date": transaction_day,
            "Order": order,
            "Amount": f"{gross:.2f}",
            "Fee": f"{fee:.2f}",
            "Net": f"{net:.2f}",
            "Reference": str(payout["legacyResourceId"]),
        })
        total_gross += gross
        total_fees += fee
        total_net += net
    if total_gross - total_fees != total_net or total_net != expected_net:
        raise ShopifyImportError(
            f"Transaction total {total_net:.2f} differs from Shopify payout "
            f"{expected_net:.2f}. Nothing was imported."
        )
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=PAYOUT_HEADER)
    writer.writeheader()
    writer.writerows(output_rows)
    return output.getvalue(), {
        "count": len(output_rows),
        "gross": str(total_gross),
        "fees": str(total_fees),
        "net": str(total_net),
        "currency": currency,
    }


def create_dragonfly_batch(payout_id, start, end):
    """Re-fetch, validate, then stage standard CSV inputs in an ordinary batch."""
    payout, transactions = collect_payout(payout_id)
    report = fetch_sales_report("dragonfly", start, end)
    payout_csv, summary = validate_and_convert(
        payout, transactions, report["rows"]
    )
    def upload(filename, value):
        return FileStorage(
            stream=io.BytesIO(value.encode("utf-8-sig")),
            filename=filename, content_type="text/csv",
        )
    sales_upload = upload("dragonfly_sales.csv", sales_csv(report["rows"]))
    payout_upload = upload(f"shopify_payout_{payout_id}.csv", payout_csv)
    batch_id = create_batch(
        name=f"Dragonfly Shopify payout {payout_id}",
        profile="dragonfly",
        sales_file=sales_upload,
        payout_files=[payout_upload],
        source="shopify:dragonfly",
        source_ref=str(payout_id),
    )
    return batch_id, summary
