import os
import time
import unittest
from unittest.mock import Mock, patch

from browser_bridge.cdp_client import CDPClient
from browser_bridge import dom_snapshot


class BrowserBridgeDiscoveryTests(unittest.TestCase):
    def setUp(self):
        dom_snapshot._LAST_GOOD_PORT = None
        dom_snapshot._LAST_GOOD_PORT_EXPIRES_AT = 0.0
        dom_snapshot._CDP_UNAVAILABLE_UNTIL = 0.0

    def tearDown(self):
        dom_snapshot._LAST_GOOD_PORT = None
        dom_snapshot._LAST_GOOD_PORT_EXPIRES_AT = 0.0
        dom_snapshot._CDP_UNAVAILABLE_UNTIL = 0.0

    def test_cdp_client_uses_discovery_timeout_for_json_endpoint(self):
        response = Mock()
        response.json.return_value = []

        with patch("browser_bridge.cdp_client.requests.get", return_value=response) as get:
            client = CDPClient(debug_port=9333, timeout=0.9, discovery_timeout=0.12)
            self.assertFalse(client.connect())

        get.assert_called_once_with("http://127.0.0.1:9333/json", timeout=0.12)

    def test_negative_cache_skips_repeated_implicit_scan(self):
        with patch.object(dom_snapshot, "CDP_SCAN_BUDGET_SECONDS", 5.0), patch.dict(
            os.environ,
            {"BROWSER_CDP_PORTS": "9331,9332"},
        ), patch("browser_bridge.dom_snapshot.CDPClient") as client_cls:
            client = Mock()
            client.connect.return_value = False
            client_cls.return_value = client

            first = dom_snapshot.get_dom_snapshot()
            second = dom_snapshot.get_dom_snapshot()

        self.assertEqual(first, [])
        self.assertEqual(second, [])
        self.assertEqual(client.connect.call_count, 2)

    def test_cached_good_port_is_prioritized(self):
        dom_snapshot._LAST_GOOD_PORT = 9333
        dom_snapshot._LAST_GOOD_PORT_EXPIRES_AT = time.monotonic() + 30.0

        with patch.dict(os.environ, {"BROWSER_CDP_PORTS": "9331-9333"}):
            self.assertEqual(dom_snapshot._ordered_ports_for_scan(), [9333, 9331, 9332])


if __name__ == "__main__":
    unittest.main()
