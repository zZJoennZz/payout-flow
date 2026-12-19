"""Shopify connection and read-only payout routes."""
import os

from flask import Blueprint, Response, abort, flash, redirect, render_template, request, url_for

from .client import STORES, ShopifyConnectionError, test_connection
from .payouts import list_completed_payouts, preview_payout
from .sales import fetch_sales_report, reporting_period, sales_csv
from .importer import ShopifyImportError, create_dragonfly_batch

bp = Blueprint("shopify", __name__, url_prefix="/shopify")
MAX_CURSOR_LENGTH = 2048


@bp.get("/connections")
def connections():
    stores = []
    for key, (label, prefix) in STORES.items():
        stores.append({
            "key": key, "label": label,
            "configured": all(os.getenv(f"{prefix}_{field}", "").strip()
                              for field in ("SHOP", "CLIENT_ID", "CLIENT_SECRET")),
            "domain": os.getenv(f"{prefix}_SHOP", "").strip(),
        })
    return render_template("shopify/connections.html",
                           active_page="shopify", stores=stores)


@bp.post("/connections/<profile>/test")
def test_store(profile):
    if profile not in STORES:
        abort(404)
    try:
        info = test_connection(profile)
        flash(f"Connected to {info['shop']} ({info['domain']}).", "success")
    except ShopifyConnectionError as exc:
        flash(str(exc), "error")
    return redirect(url_for("shopify.connections"))


def _cursor():
    cursor = request.args.get("after", "").strip()
    if len(cursor) > MAX_CURSOR_LENGTH:
        abort(400)
    return cursor or None


@bp.get("/dragonfly/payouts")
def dragonfly_payouts():
    payouts = []
    next_cursor = None
    error = None
    try:
        result = list_completed_payouts("dragonfly", after=_cursor())
        payouts = result["payouts"]
        next_cursor = result["next_cursor"]
    except ShopifyConnectionError as exc:
        error = str(exc)
    response = render_template(
        "shopify/payouts.html", active_page="shopify", payouts=payouts,
        next_cursor=next_cursor, error=error,
    )
    return response, 200, {"Cache-Control": "no-store"}


@bp.get("/dragonfly/payouts/<payout_id>")
def dragonfly_payout_detail(payout_id):
    if not payout_id.isascii() or not payout_id.isdecimal() or len(payout_id) > 20:
        abort(404)
    try:
        result = preview_payout("dragonfly", payout_id, after=_cursor())
    except ValueError:
        abort(404)
    except LookupError:
        abort(404)
    except ShopifyConnectionError as exc:
        return render_template("shopify/payout_error.html",
                               active_page="shopify", error=str(exc)), 502, {
                                   "Cache-Control": "no-store"
                               }
    return render_template("shopify/payout_detail.html",
                           active_page="shopify", **result), 200, {
                               "Cache-Control": "no-store"
                           }


@bp.get("/dragonfly/sales")
def dragonfly_sales():
    start = request.args.get("start", "").strip()
    end = request.args.get("end", "").strip()
    run = request.args.get("run") == "1"
    error = None
    result = None
    try:
        first, last = reporting_period(start or None, end or None)
        if run:
            result = fetch_sales_report("dragonfly", first.isoformat(), last.isoformat())
    except (ValueError, ShopifyConnectionError) as exc:
        error = str(exc)
        first = last = None
    return render_template(
        "shopify/sales.html", active_page="shopify",
        start=first.isoformat() if first else start,
        end=last.isoformat() if last else end,
        result=result, error=error,
    ), 200, {"Cache-Control": "no-store"}


@bp.get("/dragonfly/sales.csv")
def dragonfly_sales_download():
    start = request.args.get("start", "").strip()
    end = request.args.get("end", "").strip()
    try:
        if not start or not end:
            raise ValueError("Choose both report dates.")
        result = fetch_sales_report("dragonfly", start, end)
    except (ValueError, ShopifyConnectionError) as exc:
        return render_template(
            "shopify/payout_error.html", active_page="shopify",
            error=str(exc),
        ), 502, {"Cache-Control": "no-store"}
    filename = f"dragonfly_sales_{result['start']}_{result['end']}.csv"
    return Response(
        sales_csv(result["rows"]), mimetype="text/csv",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-store",
        },
    )


@bp.post("/dragonfly/payouts/<payout_id>/create-batch")
def dragonfly_create_batch(payout_id):
    if not payout_id.isascii() or not payout_id.isdecimal() or len(payout_id) > 20:
        abort(404)
    if request.form.get("confirm_stage") != "yes":
        flash("Confirm you want to create a Dragonfly review batch.", "error")
        return redirect(url_for("shopify.dragonfly_payout_detail", payout_id=payout_id))
    try:
        start = request.form.get("start", "").strip()
        end = request.form.get("end", "").strip()
        if not start or not end:
            raise ValueError("Select a complete sales report date range.")
        batch_id, summary = create_dragonfly_batch(payout_id, start, end)
    except (ValueError, LookupError, ShopifyConnectionError, ShopifyImportError) as exc:
        flash(str(exc), "error")
        return redirect(url_for("shopify.dragonfly_payout_detail", payout_id=payout_id))
    flash(
        f"Dragonfly Shopify batch staged: {summary['count']} transactions. "
        "Review the inputs, then start offline processing manually. "
        "No QuickBooks deposit was created.",
        "success",
    )
    return redirect(url_for("batch_detail", batch_id=batch_id))
