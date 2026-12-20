"""Run after cargo build. Both rust-analyzer and the translation API are local fakes."""

from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import tempfile
import time
import unittest

import lsp
import translation


class ChatHandler(BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.requests.append((self.path, body["messages"][-1]["content"]))
        self.send_response(200)
        self.end_headers()
        self.wfile.write(json.dumps({"choices": [{"message": {"content": "你好。"}}]}).encode())


class Smoke(lsp.Harness):
    def test_hover_translates_in_background(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        api = HTTPServer(("127.0.0.1", 0), ChatHandler)
        self.addCleanup(api.server_close)
        api.timeout = 5
        api.requests = []
        self.start("translation", script=translation.__file__, settings={
            "DOCUMENT": "Hello.",
            "SOURCE": "file:///example.rs",
            "OPENAI_BASE_URL": f"http://127.0.0.1:{api.server_port}/v1",
            "OPENAI_MODEL": "mock",
            "OPENAI_API_KEY": "test-only",
            "LSP_TRANSLATE_CACHE_ENABLED": "1",
            "LSP_TRANSLATE_CACHE_PATH": str(Path(directory.name) / "cache.db"),
        })

        def hover():
            self.send(lsp.HOVER)
            result = lsp.decode(self.receive())["result"]
            contents = result.pop("contents")
            self.assertEqual(contents["kind"], "markdown")
            self.assertEqual(result, translation.EXTRA)
            return contents["value"]

        # Withhold the API response until the first hover has returned.
        self.assertEqual(hover(), "Hello.")
        api.handle_request()
        self.assertEqual(api.requests, [("/v1/chat/completions", "Hello.")])
        deadline = time.monotonic() + 5
        while (text := hover()) == "Hello." and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual(text, "你好。")
        self.send(lsp.EXIT)
        self.finish()


if __name__ == "__main__":
    unittest.main()
