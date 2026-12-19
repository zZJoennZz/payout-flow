"""Tests for GraphQL error visibility without exposing credentials."""
import unittest
from unittest.mock import Mock, patch

from modules.shopify.client import ShopifyConnectionError, granted_scopes, graphql


class GraphQLErrorTests(unittest.TestCase):
    @patch("modules.shopify.client.access_token", return_value="token")
    @patch("modules.shopify.client.requests.post")
    def test_graphql_error_reports_code_and_message(self, post, token):
        response = Mock()
        response.json.return_value = {
            "errors": [{
                "message": "Access denied for shopifyqlQuery field.",
                "extensions": {"code": "ACCESS_DENIED"},
            }],
            "data": None,
        }
        post.return_value = response
        with self.assertRaises(ShopifyConnectionError) as caught:
            graphql({"shop": "dragonflycakes.myshopify.com",
                     "client_id": "id", "client_secret": "secret"}, "query { shop { id } }")
        self.assertIn("ACCESS_DENIED", str(caught.exception))
        self.assertIn("shopifyqlQuery", str(caught.exception))

    @patch("modules.shopify.client.access_token", return_value="token")
    @patch("modules.shopify.client.requests.post")
    def test_redacts_credentials(self, post, token):
        response = Mock()
        response.json.return_value = {
            "errors": [{"message": "Invalid client secret secret-value"}],
            "data": None,
        }
        post.return_value = response
        with self.assertRaises(ShopifyConnectionError) as caught:
            graphql({"shop": "dragonflycakes.myshopify.com",
                     "client_id": "id-value", "client_secret": "secret-value"},
                    "query { shop { id } }")
        self.assertNotIn("secret-value", str(caught.exception))

    @patch("modules.shopify.client.graphql")
    @patch("modules.shopify.client.store_settings")
    def test_granted_scopes(self, settings, call):
        settings.return_value = {}
        call.return_value = {"currentAppInstallation": {
            "accessScopes": [{"handle": "read_reports"}, {"handle": "read_orders"}]
        }}
        self.assertEqual(granted_scopes("dragonfly"),
                         ["read_orders", "read_reports"])


if __name__ == "__main__":
    unittest.main()
