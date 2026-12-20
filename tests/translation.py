"""Local-only end-to-end tests with a fake rust-analyzer and Chat Completions API."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import time
import unittest

import lsp

TEXT = "First paragraph.\n\nSecond paragraph.\n\n# Examples\n\n```rust\nsecret_code();\n```"
EXTRA = {"actions": [{"title": "Run"}], "range": {"start": {"line": 1}}}


def mock():
    assert "OPENAI_API_KEY" not in os.environ
    source = os.environ["SOURCE"]
    document = os.environ["DOCUMENT"]
    definitions = 0
    while True:
        wire = lsp.read_frame(sys.stdin.buffer)
        if not wire:
            return
        msg = lsp.decode(wire)
        method = msg["method"]
        if method == "exit":
            return
        if method == "mock/document":
            document = msg["params"]["text"]
            continue
        if method == "textDocument/hover":
            result = dict(EXTRA, contents={"kind": "markdown", "value": document})
        elif method == "initialize":
            result = {"capabilities": {"definitionProvider": True}}
        elif method == "textDocument/definition":
            definitions += 1
            uri = {"targetUri": source}
            result = [uri]
            line = msg["params"]["position"]["line"]
            if line == 1:
                result = None
            if line == 2:
                result = [uri, {"targetUri": "file:///tmp/other.rs"}]
            if line == 3:
                sys.stdout.buffer.write(lsp.frame(method="mock/lookupStarted"))
                sys.stdout.buffer.flush()
                time.sleep(0.4)
        elif method == "textDocument/completion":
            result = definitions
        else:
            continue
        sys.stdout.buffer.write(lsp.frame(id=msg["id"], result=result))
        sys.stdout.buffer.flush()


class Api(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        server = self.server
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        user = json.loads(data["messages"][1]["content"])
        with server.lock:
            server.calls.append((self.path, self.headers["Authorization"], data, user))
            server.active += 1
            server.peak = max(server.peak, server.active)
            server.started.set()
            attempt = len(server.calls)
        try:
            code, text, delay = server.respond(user, attempt)
            time.sleep(delay)
            if isinstance(text, str):
                text = {"id": user["id"], "translation": text}
            body = json.dumps({"choices": [{"message": {"content": json.dumps(text)}}]}).encode()
            self.send_response(code)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            with server.lock:
                server.active -= 1


def translated(data):
    if isinstance(data, list):
        return [translated(item) for item in reversed(data)]
    return {"id": data["id"], "translation": "第一段。" if data["id"] == 0 else "第二段。"}


class Translation(lsp.Harness):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.root = Path(root.name)
        self.db = self.root / "cache/translations.db"
        self.external = self.root / "registry/src/index.crates.io-abc/example-1.0.0/src/lib.rs"
        self.external.parent.mkdir(parents=True)
        self.external.touch()
        self.api = ThreadingHTTPServer(("127.0.0.1", 0), Api)
        self.api.started = threading.Event()
        self.api.lock = threading.Lock()
        self.api.active = self.api.peak = 0
        self.api.calls = []
        self.api.respond = lambda data, n: (200, translated(data), 0.05)
        threading.Thread(target=self.api.serve_forever, args=(0.02,), daemon=True).start()
        self.addCleanup(self.api.server_close)
        self.addCleanup(self.api.shutdown)

    def launch(self, text=TEXT, **kwargs):
        env = dict(CARGO_HOME=str(self.root), DOCUMENT=text, SOURCE=self.external.as_uri(),
                   OPENAI_BASE_URL=f"http://127.0.0.1:{self.api.server_port}/v1/",
                   OPENAI_MODEL="mock", OPENAI_API_KEY="fake-secret",
                   LSP_TRANSLATE_ENABLED="1", LSP_TRANSLATE_SCOPE="external_only",
                   LSP_TRANSLATE_CACHE_ENABLED="1", LSP_TRANSLATE_CACHE_PATH=str(self.db),
                   LSP_TRANSLATE_MAX_CONCURRENCY="2", LSP_TRANSLATE_MAX_RETRIES="1",
                   LSP_TRANSLATE_HOVER_TIMEOUT_MS="2000", LSP_TRANSLATE_REQUEST_TIMEOUT_MS="1000")
        env.update(kwargs)
        self.start("translation", script=__file__, settings=env)

    def hover(self, i=1, line=0):
        self.send(lsp.frame(id=i, method="textDocument/hover",
                            params=dict(lsp.POSITION, position={"line": line, "character": 3})))

    def content(self, i=1):
        msg = lsp.decode(self.receive())
        self.assertEqual(msg["id"], i)
        result = msg["result"]
        contents = result.pop("contents")
        self.assertEqual(result, EXTRA)
        return contents["value"]

    def finish_session(self):
        self.send(lsp.EXIT)
        self.finish()
        self.cleanup_process()
        self.assertNotIn("fake-secret", self.logs())
        self.assertNotIn("First paragraph", self.logs())

    def rows(self, query):
        db = sqlite3.connect(self.db)
        try:
            return db.execute(query).fetchall()
        finally:
            db.close()

    def execute(self, query):
        db = sqlite3.connect(self.db)
        try:
            db.executescript(query)
        finally:
            db.close()

    def wait_for(self, predicate, timeout=4):
        deadline = time.monotonic() + timeout
        while not predicate():
            if time.monotonic() > deadline:
                self.fail("background task timed out\n" + self.logs())
            time.sleep(0.01)

    def settled(self, count, calls):
        self.wait_for(lambda: len(self.api.calls) >= calls and
                      self.rows("SELECT count(*), count(translated_text) FROM translations")
                      == [(count, count)])
        self.assertEqual(len(self.api.calls), calls)

    def check(self, expected, i=1, line=0):
        self.hover(i, line)
        self.assertEqual(self.content(i), expected)

    def peer(self, text, **kwargs):
        other = Translation()
        self.addCleanup(other.doCleanups)
        other.root, other.api, other.db = self.root, self.api, self.db
        other.external = self.external
        other.launch(text, **kwargs)
        return other

    def gate(self):
        release = threading.Event()
        self.addCleanup(release.set)
        return release

    def test_option_as_ref_claims_and_translates_inline_html_paragraph(self):
        sample = lsp.ROOT / "tests/fixtures/hover/Option_as_ref.json"
        doc = json.loads(sample.read_text())["contents"]["value"]
        paragraph = next(p for p in doc.split("\n\n") if p.startswith("Calculates"))
        release = self.gate()

        def respond(items, attempt):
            release.wait(5)
            return 200, [
                {"id": item["id"], "translation": (
                    "计算⟦P0⟧的长度，得到⟦P1⟧且无需移动⟦P2⟧。"
                    "⟦P3⟧方法按值接收⟦P4⟧，会消耗原值，因此先使用⟦P5⟧"
                    "取得一个⟦P6⟧，其中包含对原始值内部数据的引用。"
                    if item["text"].startswith("Calculates") else "将⟦P0⟧转换为⟦P1⟧。"
                )} for item in items
            ], 0

        self.api.respond = respond
        self.launch(doc, LSP_TRANSLATE_REQUEST_TIMEOUT_MS="6000")
        self.check(doc.replace("# Examples", "# 示例"))
        self.assertTrue(self.api.started.wait(3))
        self.assertEqual(self.rows("SELECT source_text, translated_text FROM translations "
                                   "WHERE source_text LIKE 'Calculates%'"), [(paragraph, None)])
        batch = self.api.calls[0][3]
        item = next(i for i in batch if i["text"].startswith("Calculates"))
        for literal in ["<code>", "Option", "String", "usize", "https:", "as_ref"]:
            self.assertNotIn(literal, item["text"])
        release.set()
        self.settled(2, 1)
        self.hover(2)
        result = self.content(2)
        self.assertIn("计算<code>", result)
        self.assertNotIn("Calculates", result)
        for span in paragraph.split("<code>")[1:]:
            self.assertIn("<code>" + span.split("</code>")[0] + "</code>", result)
        self.assertEqual(result.split("```rust")[-1], doc.split("```rust")[-1])
        self.finish_session()

    def test_immediate_snapshot_and_independent_background_batches(self):
        release = self.gate()

        def respond(data, n):
            if data["id"] == 0:
                release.wait(5)
            return 200, translated(data), 0.05

        self.api.respond = respond
        self.launch(LSP_TRANSLATE_MODE="individual", LSP_TRANSLATE_REQUEST_TIMEOUT_MS="6000")
        cold = TEXT.replace("Examples", "示例")
        self.check(cold)
        self.wait_for(lambda: len(self.api.calls) == 2 and self.rows(
            "SELECT count(*) FROM translations WHERE translated_text IS NOT NULL") == [(1,)])
        self.send(lsp.COMPLETION)
        self.assertEqual(self.receive(), lsp.frame(id=2, result=1))
        partial = cold.replace("Second paragraph.", "第二段。")
        self.check(partial, 3)
        self.assertEqual(self.rows("SELECT length(lease_token), protected_translation "
                                   "FROM translations WHERE translated_text IS NULL"), [(16, None)])
        release.set()
        self.settled(2, 2)
        self.check(partial.replace("First paragraph.", "第一段。"), 4)
        self.assertEqual(self.api.peak, 2)
        for path, auth, request, user in self.api.calls:
            self.assertEqual((path, auth, request["model"]),
                             ("/v1/chat/completions", "Bearer fake-secret", "mock"))
            self.assertNotIn("secret_code", str(request))
            self.assertNotIn("file://", str(request))
            self.assertIn(user["text"], ("First paragraph.", "Second paragraph."))
        self.finish_session()

    def test_source_cache_change_invalidation_and_id_collision(self):
        self.launch("One paragraph.")
        self.check("One paragraph.", "lsp-translate:definition:1")
        self.settled(1, 1)
        self.check("第一段。", 8)
        self.send(lsp.frame(method="textDocument/didChange", params={
            "textDocument": dict(lsp.POSITION["textDocument"], version=2),
        }))
        self.check("第一段。", 9)
        self.send(lsp.COMPLETION)
        self.assertEqual(self.receive(), lsp.frame(id=2, result=2))
        self.finish_session()

    def test_unknown_mixed_and_workspace_are_local_only(self):
        local = self.root / "local.rs"
        local.touch()
        self.launch(SOURCE=local.as_uri())
        for line in range(3):
            self.check(TEXT, line=line)
        self.finish_session()
        self.assertFalse(self.api.calls)

    def test_workspace_overrides_public_registry_path(self):
        self.launch()
        self.send(lsp.frame(method="initialize", id=77,
                            params={"rootUri": self.external.parent.as_uri()}))
        self.assertEqual(lsp.decode(self.receive())["id"], 77)
        self.check(TEXT)
        self.finish_session()
        self.assertFalse(self.api.calls)

    def test_missing_key_avoids_provider_and_lookup(self):
        self.launch(OPENAI_API_KEY="")
        self.check(TEXT)
        self.send(lsp.COMPLETION)
        self.assertEqual(self.receive(), lsp.frame(id=2, result=0))
        self.assertFalse(self.api.calls)
        self.finish_session()

    def test_provider_timeout_releases_lease(self):
        self.api.respond = lambda data, n: (200, "迟到的结果", 0.6)
        self.launch("First paragraph.", LSP_TRANSLATE_MAX_RETRIES="0",
                    LSP_TRANSLATE_REQUEST_TIMEOUT_MS="180")
        self.check("First paragraph.")
        self.settled(0, 1)
        self.finish_session()

    def test_stale_definition_does_not_authorize_translation(self):
        self.launch()
        self.hover(line=3)
        self.assertEqual(self.receive(), lsp.frame(method="mock/lookupStarted"))
        self.send(lsp.frame(method="workspace/didChangeConfiguration", params={}))
        self.assertEqual(self.content(), TEXT)
        self.send(lsp.COMPLETION)
        self.assertEqual(self.receive(), lsp.frame(id=2, result=1))
        self.assertFalse(self.api.calls)
        self.finish_session()

    def test_queued_tasks_survive_response_and_late_cancellation(self):
        doc = "First paragraph.\n\nSecond paragraph.\n\nThird."
        self.launch(doc, LSP_TRANSLATE_MODE="individual", LSP_TRANSLATE_MAX_CONCURRENCY="1")
        self.hover()
        self.hover(3)
        replies = [lsp.decode(self.receive()), lsp.decode(self.receive())]
        self.assertEqual({msg["id"] for msg in replies}, {1, 3})
        for msg in replies:
            self.assertEqual(msg["result"]["contents"]["value"], doc)
        self.send(lsp.frame(method="$/cancelRequest", params={"id": 1}))
        self.settled(3, 3)
        self.assertEqual(self.api.peak, 1)
        self.check("第一段。\n\n第二段。\n\n第二段。", 4)
        self.finish_session()

    def test_cancel_during_source_lookup_exactly_once(self):
        self.launch()
        self.hover(line=3)
        self.assertEqual(self.receive(), lsp.frame(method="mock/lookupStarted"))
        self.send(lsp.frame(method="$/cancelRequest", params={"id": 1}))
        msg = lsp.decode(self.receive())
        self.assertEqual((msg["id"], msg["error"]["code"]), (1, -32800))
        self.finish_session()
        self.assertFalse(self.api.calls)

    def test_definition_timeout_swallows_late_result(self):
        self.launch(LSP_TRANSLATE_HOVER_TIMEOUT_MS="120")
        self.hover(line=3)
        self.assertEqual(self.receive(), lsp.frame(method="mock/lookupStarted"))
        self.assertEqual(self.content(), TEXT)
        self.send(lsp.COMPLETION)
        self.assertEqual(self.receive(), lsp.frame(id=2, result=1))
        self.assertFalse(self.api.calls)
        self.finish_session()

    def test_bad_responses_fall_back_independently(self):
        replies = [(200, {"id": 99, "translation": "错误"}, 0),
                   (200, "恶意[链接](command:bad)", 0),
                   (200, "丢失代码", 0), (200, None, 0), (401, "无效", 0), (200, "成功", 0)]
        self.api.respond = lambda data, n: replies[data["id"]]
        text = "Wrong ID.\n\nBad link.\n\nReturns `secret_name`.\n\nBad JSON.\n\nUnauthorized.\n\nGood."
        self.launch(text, LSP_TRANSLATE_MODE="individual", LSP_TRANSLATE_MAX_RETRIES="0")
        self.check(text)
        self.settled(1, 6)
        self.assertEqual(self.rows("SELECT source_text, translated_text FROM translations"),
                         [("Good.", "成功")])
        self.assertNotIn("secret_name", str(self.api.calls))
        self.finish_session()

    def test_retry_holds_token_then_deletes_and_reopens(self):
        tokens = []

        def respond(data, attempt):
            tokens.append(self.rows("SELECT lease_token, translated_text FROM translations")[0])
            return (429 if attempt < 3 else 200), "成功", 0.01

        self.api.respond = respond
        self.launch("One paragraph.", LSP_TRANSLATE_SCOPE="all")
        self.check("One paragraph.")
        self.settled(0, 2)
        self.assertEqual(tokens[0], tokens[1])
        self.assertIsNone(tokens[0][1])
        self.check("One paragraph.", 3)
        self.settled(1, 3)
        self.assertNotEqual(tokens[1], tokens[2])
        self.check("成功", 4)
        self.send(lsp.COMPLETION)
        self.assertEqual(self.receive(), lsp.frame(id=2, result=0))
        self.finish_session()

    def test_batch_memory_restart_and_one_changed_block(self):
        doc = "First paragraph.\n\nSecond paragraph.\n\nFirst paragraph."
        expected = "第一段。\n\n第二段。\n\n第一段。"
        self.launch(doc)
        self.check(doc)
        self.settled(2, 1)
        self.check(expected, 2)
        self.finish_session()
        self.assertIn("memory=2 sqlite=0", self.logs())
        self.assertEqual([v["id"] for v in self.api.calls[0][3]], [0, 1])
        self.assertEqual(self.rows("PRAGMA user_version"), [(2,)])
        self.assertEqual(self.rows("PRAGMA journal_mode"), [("wal",)])
        self.assertEqual(self.rows("SELECT length(cache_key), hit_count, model, source_lang, "
                                   "target_lang FROM translations"), [(32, 1, "mock", "en", "zh-CN")] * 2)
        self.launch(doc, OPENAI_MODEL="changed")
        self.check(expected)
        self.assertEqual(len(self.api.calls), 1)
        self.send(lsp.frame(method="mock/document", params={"text": doc.replace("Second", "New")}))
        self.check(expected.replace("第二段。", "New paragraph."), 3)
        self.settled(3, 2)
        self.check(expected, 4)
        self.assertEqual(self.api.calls[-1][3]["text"], "New paragraph.")
        self.finish_session()
        self.assertIn("memory=0 sqlite=2", self.logs())
        self.assertIn("memory=1 sqlite=0", self.logs())

    def test_identifiers_version_offline_and_no_source(self):
        doc = "Read `a`.\n\nRead `b`."
        self.api.respond = lambda data, n: (200, [
            {"id": item["id"], "translation": "阅读⟦P0⟧。"} for item in data], 0)
        for settings, calls in [
            ({}, 1), ({"OPENAI_API_KEY": ""}, 1),
            ({"LSP_TRANSLATE_STRATEGY_VERSION": "new"}, 2)
        ]:
            self.launch(doc, LSP_TRANSLATE_STORE_SOURCE="0", **settings)
            if "OPENAI_API_KEY" not in settings:
                self.check(doc)
                self.settled(2 * calls, calls)
            self.check("阅读`a`。\n\n阅读`b`。", 2)
            self.finish_session()
            self.assertEqual(len(self.api.calls), calls)
        self.assertEqual(self.rows("SELECT count(DISTINCT cache_key), count(source_text), "
                                   "count(DISTINCT strategy_version) FROM translations"), [(4, 0, 2)])
        self.assertEqual(self.rows("SELECT DISTINCT translated_text FROM translations ORDER BY 1"),
                         [("阅读`a`。",), ("阅读`b`。",)])

    def test_partial_batch_retries_only_invalid_and_repairs_corruption(self):
        rows = [{"id": 0, "translation": "通过"}, {"id": 1, "translation": "重复"},
                {"id": 1, "translation": "重复"}, {"id": 2, "translation": "丢失标记"},
                {"id": 4, "translation": "不安全[链接](command:x)"},
                {"id": 5, "translation": 5}, {"id": 99, "translation": "多余"}]
        doc = "Good.\n\nDuplicate.\n\nSee `item`.\n\nMissing.\n\nLink.\n\nInvalid."
        self.api.respond = lambda data, n: (200, rows, 0)
        self.launch(doc)
        self.check(doc)
        self.settled(1, 2)
        self.assertEqual([v["id"] for v in self.api.calls[-1][3]], [1, 2, 3, 4, 5])
        self.finish_session()
        self.assertEqual(self.rows("SELECT source_text FROM translations"), [("Good.",)])
        self.execute("UPDATE translations SET protected_translation='篡改[链接](command:x)'")
        self.api.respond = lambda data, n: (200, "修复", 0)
        self.launch("Good.")
        self.check("Good.")
        self.wait_for(lambda: self.rows("SELECT translated_text FROM translations") == [("修复",)])
        self.check("修复", 2)
        self.finish_session()

    def test_batch_limits_and_malformed_batch(self):
        doc = "One.\n\nTwo.\n\nThree.\n\nFour.\n\nFive."
        self.launch(doc, LSP_TRANSLATE_MAX_BATCH_SIZE="2", LSP_TRANSLATE_MAX_BATCH_CHARS="10")
        self.check(doc)
        self.settled(5, 3)
        self.check("第一段。" + "\n\n第二段。" * 4, 2)
        self.finish_session()
        groups = [u if isinstance(u, list) else [u] for _, _, _, u in self.api.calls]
        self.assertEqual(sorted([[v["id"] for v in group] for group in groups]), [[0, 1], [2], [3, 4]])
        self.api.respond = lambda data, n: (200, {"id": 0, "translation": "格式错误"}, 0)
        self.launch(doc, LSP_TRANSLATE_STRATEGY_VERSION="malformed")
        self.check(doc)
        self.settled(5, 5)
        self.finish_session()

    def test_two_editors_compete_and_observe_same_placeholder(self):
        release = self.gate()

        def respond(data, n):
            release.wait(5)
            return 200, "共享结果", 0

        self.api.respond = respond
        doc = "Shared paragraph."
        self.launch(doc, LSP_TRANSLATE_REQUEST_TIMEOUT_MS="6000")
        peer = self.peer(doc, LSP_TRANSLATE_REQUEST_TIMEOUT_MS="6000")
        self.hover()
        peer.hover()
        self.assertEqual(self.content(), doc)
        self.assertEqual(peer.content(), doc)
        self.assertTrue(self.api.started.wait(3))
        self.assertEqual(self.rows("SELECT translated_text, length(lease_token) FROM translations"),
                         [(None, 16)])
        self.check(doc, 2)
        peer.check(doc, 2)
        release.set()
        self.settled(1, 1)
        peer.check("共享结果", 3)
        self.check("共享结果", 3)
        peer.finish_session()
        self.finish_session()
        self.assertEqual(len(self.api.calls), 1)

    def test_lock_conflict_skips_http_and_later_retries(self):
        self.launch("Shared paragraph.")
        self.check("Shared paragraph.")
        self.settled(1, 1)
        db = sqlite3.connect(self.db)
        try:
            db.execute("BEGIN IMMEDIATE")
            self.send(lsp.frame(method="mock/document", params={"text": "While locked."}))
            self.check("While locked.", 2)
            self.wait_for(lambda: "SQLite reservation failed" in self.logs())
            self.assertEqual(len(self.api.calls), 1)
        finally:
            db.close()
        self.check("While locked.", 3)
        self.settled(2, 2)
        self.finish_session()

    def test_disabled_cache_avoids_unusable_requests(self):
        self.launch("Fresh.", LSP_TRANSLATE_CACHE_ENABLED="0")
        self.check("Fresh.")
        self.finish_session()
        self.assertFalse(self.api.calls)
        self.assertFalse(self.db.exists())

    def test_unavailable_database_skips_translation(self):
        self.launch("Fallback.", LSP_TRANSLATE_CACHE_PATH=str(self.root))
        self.check("Fallback.")
        self.finish_session()
        self.assertIn("SQLite unavailable", self.logs())
        self.assertFalse(self.api.calls)


    def test_capacity_ignores_active_reservations(self):
        release = self.gate()

        def respond(data, n):
            if data["id"] == 0:
                release.wait(5)
            return 200, translated(data), 0

        self.api.respond = respond
        doc = "First.\n\nSecond.\n\nThird."
        self.launch(doc, LSP_TRANSLATE_MODE="individual", LSP_TRANSLATE_DISK_CAPACITY="1")
        self.check(doc)
        self.wait_for(lambda: len(self.api.calls) == 3 and self.api.active == 1)
        self.assertEqual(self.rows("SELECT count(*), count(lease_token) FROM translations"), [(2, 1)])
        release.set()
        self.settled(1, 3)
        self.finish_session()

    def test_shutdown_releases_unfinished_work(self):
        self.api.respond = lambda data, n: (200, "迟到", 2)
        self.launch("Shutdown.")
        self.check("Shutdown.")
        self.assertTrue(self.api.started.wait(3))
        self.finish_session()
        self.assertEqual(self.rows("SELECT count(*) FROM translations"), [(0,)])

    def test_killed_owner_is_replaced_after_expiry(self):
        self.api.respond = lambda data, n: (200, "新译文", 2 if n == 1 else 0)
        self.launch("Crash.", LSP_TRANSLATE_LEASE_MS="400")
        self.check("Crash.")
        self.assertTrue(self.api.started.wait(3))
        self.process.kill()
        self.process.wait(timeout=3)
        self.cleanup_process()
        self.wait_for(lambda: self.rows("SELECT lease_expires_at_ms FROM translations")[0][0]
                      < time.time() * 1000)
        self.launch("Crash.")
        self.check("Crash.")
        self.settled(1, 2)
        self.check("新译文", 2)
        self.finish_session()

    def test_stale_success_and_failure_cannot_mutate_replacement(self):
        release = self.gate()
        finish_new = self.gate()

        def respond(data, n):
            if n <= 2:
                release.wait(5)
                return (200 if data["id"] == 0 else 401), "旧译文", 0
            finish_new.wait(5)
            return 200, [{"id": i["id"], "translation": "新译文"} for i in data], 0

        self.api.respond = respond
        doc = "Old success.\n\nOld failure."
        self.launch(doc, LSP_TRANSLATE_MODE="individual", LSP_TRANSLATE_REQUEST_TIMEOUT_MS="6000")
        self.check(doc)
        self.wait_for(lambda: len(self.api.calls) == 2)
        self.execute("UPDATE translations SET lease_expires_at_ms=0")
        peer = self.peer(doc, LSP_TRANSLATE_REQUEST_TIMEOUT_MS="6000")
        peer.check(doc)
        self.wait_for(lambda: len(self.api.calls) == 3)
        query = "SELECT lease_token, translated_text FROM translations ORDER BY cache_key"
        replacement = self.rows(query)
        self.assertEqual(len(replacement), 2)
        self.assertTrue(all(token and text is None for token, text in replacement))
        release.set()
        self.wait_for(lambda: self.logs().count("http_request=1") == 2)
        self.check(doc, 2)
        self.assertEqual(self.rows(query), replacement)
        finish_new.set()
        self.settled(2, 3)
        self.check("新译文\n\n新译文", 3)
        self.finish_session()
        peer.finish_session()
        self.assertEqual(self.rows("SELECT translated_text, lease_token FROM translations"),
                         [("新译文", None)] * 2)

    def test_migration_from_v1_preserves_completed_entries(self):
        self.db.parent.mkdir(parents=True)
        self.execute((lsp.ROOT / "migrations/001_init.sql").read_text() + """
            INSERT INTO translations(cache_key,source_lang,target_lang,source_text,
                translated_text,protected_translation,chunk_kind,strategy_version,model,hit_count)
            VALUES (zeroblob(32),'en','zh-CN','Before.','旧译文','旧译文','paragraph','v1','old',42);
        """)
        self.launch("After.")
        self.check("After.")
        self.settled(2, 1)
        self.finish_session()
        self.assertEqual(self.rows("PRAGMA user_version"), [(2,)])
        self.assertEqual(self.rows("SELECT translated_text, protected_translation, hit_count, "
                                   "lease_token FROM translations WHERE model='old'"),
                         [("旧译文", "旧译文", 42, None)])

if __name__ == "__main__":
    if "--mock" in sys.argv:
        mock()
    else:
        unittest.main()
