"""Unit tests for the predicted.gg API client's transient-error retry (localhost only)."""

from __future__ import annotations

import http.server
import os
import sys
import threading
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from strategy import bot


class FlakyHandler(http.server.BaseHTTPRequestHandler):
    calls = 0
    fail_first = 1

    def do_GET(self):  # noqa: N802
        FlakyHandler.calls += 1
        if FlakyHandler.calls <= FlakyHandler.fail_first:
            self.send_response(502)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"error":"bad gateway"}')
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(b'{"equity":"100000"}')

    def log_message(self, *args):  # silence server logs
        return


class TestApiRetry(unittest.TestCase):
    def setUp(self):
        FlakyHandler.calls = 0
        FlakyHandler.fail_first = 1
        self.server = http.server.HTTPServer(("127.0.0.1", 0), FlakyHandler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def test_retries_transient_502_then_succeeds(self):
        api = bot.Api(f"http://127.0.0.1:{self.port}", "test-key")
        status, body = api.request("GET", "/v1/account")
        self.assertEqual(status, 200)
        self.assertEqual(body.get("equity"), "100000")
        self.assertEqual(FlakyHandler.calls, 2)

    def test_single_attempt_returns_the_502(self):
        api = bot.Api(f"http://127.0.0.1:{self.port}", "test-key")
        status, body = api.request("GET", "/v1/account", retries=1)
        self.assertEqual(status, 502)
        self.assertEqual(FlakyHandler.calls, 1)


if __name__ == "__main__":
    unittest.main()
