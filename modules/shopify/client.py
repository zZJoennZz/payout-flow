"""Minimal read-only Shopify GraphQL client with per-store credentials."""
import os
import re

import requests

API_VERSION = os.getenv("SHOPIFY_API_VERSION", "2026-10")
SHOP_PATTERN = re.compile(r"^[a-z0-9][a-z0-9-]*\.myshopify\.com$")

STORES = {
    "standard": ("CCS", "SHOPIFY_CCS"),
    "dragonfly": ("Dragonfly", "SHOPIFY_DF"),
}


class ShopifyConnectionError(RuntimeError):
    pass


def store_settings(profile):
    if profile not in STORES:
        raise ValueError("Unknown Shopify processing profile.")
    name, prefix = STORES[profile]
    shop = os.getenv(f"{prefix}_SHOP", "").strip().lower()
    client_id = os.getenv(f"{prefix}_CLIENT_ID", "").strip()
    client_secret = os.getenv(f"{prefix}_CLIENT_SECRET", "").strip()
    if not SHOP_PATTERN.fullmatch(shop):
        raise ShopifyConnectionError(f"{name}: configure a valid .myshopify.com hostname.")
    if not client_id or not client_secret:
        raise ShopifyConnectionError(f"{name}: Shopify client credentials are missing.")
    return {"name": name, "shop": shop, "client_id": client_id, "client_secret": client_secret}


def access_token(settings):
    # Client credentials are appropriate only for stores where this app
    # is authorized for this grant. No token is stored in the database.
    url = f"https://{settings['shop']}/admin/oauth/access_token"
    try:
        response = requests.post(url, data={
            "client_id": settings["client_id"],
            "client_secret": settings["client_secret"],
            "grant_type": "client_credentials",
        }, timeout=20)
        response.raise_for_status()
        token = response.json().get("access_token")
    except (requests.RequestException, ValueError) as exc:
        raise ShopifyConnectionError("Shopify authorization failed; check app installation, scopes and credentials.") from exc
    if not token:
        raise ShopifyConnectionError("Shopify did not return an access token.")
    return token


def graphql(settings, query, variables=None):
    if not API_VERSION.replace("-", "").isdigit() or not re.fullmatch(r"20\d{2}-\d{2}", API_VERSION):
        raise ShopifyConnectionError("Invalid Shopify API version.")
    url = f"https://{settings['shop']}/admin/api/{API_VERSION}/graphql.json"
    try:
        response = requests.post(url, headers={
            "X-Shopify-Access-Token": access_token(settings),
            "Content-Type": "application/json",
        }, json={"query": query, "variables": variables or {}}, timeout=30)
        response.raise_for_status()
        payload = response.json()
    except (requests.RequestException, ValueError) as exc:
        raise ShopifyConnectionError("Shopify GraphQL connection failed.") from exc
    if payload.get("errors"):
        # Shopify reports access restrictions, schema validation and throttling
        # as top-level GraphQL errors, sometimes with HTTP 200.
        issues = []
        for item in payload["errors"][:3]:
            if not isinstance(item, dict):
                continue
            raw = item.get("message", "Unknown GraphQL error")
            code = (item.get("extensions") or {}).get("code")
            message = str(raw).replace("\\n", " ").replace("\\r", " ")
            # Don't expose tokens or credentials from upstream error text.
            for secret in (settings.get("client_id"), settings.get("client_secret")):
                if secret:
                    message = message.replace(secret, "[REDACTED]")
            prefix = f"{code}: " if isinstance(code, str) else ""
            issues.append(prefix + message[:350])
        details = "; ".join(issues) or "Unknown Shopify GraphQL error"
        raise ShopifyConnectionError(f"Shopify GraphQL error: {details[:600]}")
    return payload.get("data") or {}


def granted_scopes(profile):
    """Read scopes granted to this specific store installation."""
    settings = store_settings(profile)
    data = graphql(settings, """
        query {
          currentAppInstallation {
            accessScopes { handle }
          }
        }
    """)
    installation = data.get("currentAppInstallation") or {}
    return sorted(scope.get("handle") for scope in installation.get("accessScopes", [])
                  if isinstance(scope, dict) and isinstance(scope.get("handle"), str))


def test_connection(profile):
    settings = store_settings(profile)
    data = graphql(settings, "query { shop { id name myshopifyDomain } }")
    shop = data.get("shop") or {}
    if shop.get("myshopifyDomain", "").lower() != settings["shop"]:
        raise ShopifyConnectionError("Shopify returned a different store than configured.")
    return {"name": settings["name"], "shop": shop.get("name", ""),
            "domain": shop["myshopifyDomain"], "id": shop.get("id", "")}
