"""Shopify read-only connection status and manual test routes."""
import os

from flask import Blueprint, flash, redirect, render_template, url_for

from .client import STORES, ShopifyConnectionError, test_connection

bp = Blueprint("shopify", __name__, url_prefix="/shopify")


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
        from flask import abort
        abort(404)
    try:
        info = test_connection(profile)
        flash(f"Connected to {info['shop']} ({info['domain']}).", "success")
    except ShopifyConnectionError as exc:
        flash(str(exc), "error")
    return redirect(url_for("shopify.connections"))
