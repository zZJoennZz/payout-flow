import os
import unittest
from unittest.mock import patch

from modules.shopify.client import ShopifyConnectionError, store_settings


class StoreSettingsTests(unittest.TestCase):
    def test_ccs_and_dragonfly_are_separate(self):
        with patch.dict(os.environ, {
            "SHOPIFY_CCS_SHOP": "ccs.myshopify.com",
            "SHOPIFY_CCS_CLIENT_ID": "ccs-id",
            "SHOPIFY_CCS_CLIENT_SECRET": "ccs-secret",
            "SHOPIFY_DF_SHOP": "dragonfly.myshopify.com",
            "SHOPIFY_DF_CLIENT_ID": "df-id",
            "SHOPIFY_DF_CLIENT_SECRET": "df-secret",
        }):
            self.assertNotEqual(store_settings("standard")["shop"],
                                store_settings("dragonfly")["shop"])

    def test_rejects_arbitrary_hosts(self):
        with patch.dict(os.environ, {
            "SHOPIFY_CCS_SHOP": "example.com",
            "SHOPIFY_CCS_CLIENT_ID": "id",
            "SHOPIFY_CCS_CLIENT_SECRET": "secret",
        }):
            with self.assertRaises(ShopifyConnectionError):
                store_settings("standard")


if __name__ == "__main__":
    unittest.main()
