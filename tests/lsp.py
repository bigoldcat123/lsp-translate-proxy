"""Subprocess tests. Run after cargo build with python3 tests/lsp.py -v."""

import json
import os
from pathlib import Path
import queue
import subprocess
import sys
import tempfile
import threading
import time
import unittest


ROOT = Path(__file__).resolve().parents[1]
PROXY = ROOT / "target" / "debug" / (
    "lsp-translate-proxy.exe" if os.name == "nt" else "lsp-translate-proxy"
)
SERVER = os.environ.get("LSP_TRANSLATE_SERVER")


def frame(**message):
    body = json.dumps({"jsonrpc": "2.0", **message}, ensure_ascii=False).encode()
    return f"Content-Length: {len(body)}\r\n\r\n".encode() + body


def read_frame(stream):
    header = bytearray()
    length = None
    while line := stream.readline():
        header.extend(line)
        if line == b"\r\n":
            break
        if line.lower().startswith(b"content-length:"):
            length = int(line.split(b":")[1])
    if not header:
        return None
    assert length is not None
    body = stream.read(length)
    assert len(body) == length
    return bytes(header) + body


def decode(wire):
    return json.loads(wire.split(b"\r\n\r\n", 1)[1])


POSITION = {"textDocument": {"uri": "file:///示例.rs"}, "position": {"line": 0, "character": 2}}
HOVER = frame(id=1, method="textDocument/hover", params=POSITION)
CANCELLED = frame(id="1", method="textDocument/hover", params=POSITION)
COMPLETION = frame(id=2, method="textDocument/completion", params=POSITION)
REVERSE = frame(id=1, method="workspace/configuration", params={"items": []})
RESPONSE = frame(id=1, result={
    "contents": {"kind": "markdown", "value": "示例\n\n```rust\nlet n = 1;\n```"},
    "actions": [{"title": "扩展"}],
    "unknown": True,
})
EXIT = frame(method="exit")


def heading_responses(converted):
    title = "# 示例" if converted else "# Examples"
    markdown = {"kind": "markdown", "value": title + "\n\n~~~rust\n# Examples\n~~~"}
    return (
        b"Content-Type: application/vscode-jsonrpc; charset=utf-8\r\n"
        + frame(id=1, result={"actions": [{"title": "# Examples"}], "contents": markdown})
        + frame(id="1", result={"contents": "# Safety"})
        + frame(id=2, result={"contents": "# Examples"})
        + frame(id=3, result={"contents": [title, {"language": "rust", "value": "# Safety"},
                                          "# 安全性" if converted else "# Safety"]})
        + frame(id=4, result={"contents": {"kind": "plaintext", "value": "# Examples"}})
        + frame(id=5, result={"contents": title})
    )


def mock_server(mode):
    stdin, stdout = sys.stdin.buffer, sys.stdout.buffer
    assert "LSP_TRANSLATE_API_KEY" not in os.environ
    assert "OPENAI_API_KEY" not in os.environ
    print(f"mock pid={os.getpid()}", file=sys.stderr, flush=True)
    if mode == "crash":
        stdout.write(RESPONSE)
        sys.exit(7)
    if mode == "hang":
        time.sleep(20)
        return
    if mode == "eof":
        assert stdin.read() == HOVER
        stdout.write(RESPONSE)
        return
    if mode == "echo":
        stdout.write(read_frame(stdin))
        stdout.flush()
        assert read_frame(stdin) == EXIT
        return
    if mode == "headings":
        for _ in range(7):
            assert read_frame(stdin)
        stdout.write(heading_responses(False))
        stdout.flush()
        assert read_frame(stdin) == EXIT
        return

    assert read_frame(stdin) == HOVER
    assert read_frame(stdin) == CANCELLED
    assert read_frame(stdin) == COMPLETION
    # Withhold the first hover until the reverse request has been answered.
    stdout.write(REVERSE + frame(id=2, result=[]) + frame(method="custom/通知", params={}))
    stdout.flush()
    assert read_frame(stdin) == frame(id=1, result=[])
    assert read_frame(stdin) == frame(method="$/cancelRequest", params={"id": "1"})
    stdout.write(frame(id="1", error={"code": -32800, "message": "cancelled"}))
    stdout.write(RESPONSE)
    stdout.flush()
    assert read_frame(stdin) == frame(id=3, method="shutdown")
    stdout.write(frame(id=3, result=None))
    stdout.flush()
    assert read_frame(stdin) == EXIT


class Harness(unittest.TestCase):
    def start(self, mode=None, cwd=None, headings=False, script=__file__, settings=None):
        server = SERVER if mode is None else sys.executable
        args = [] if mode is None else [script, "--mock", mode]
        env = dict(os.environ, LSP_TRANSLATE_SERVER=server, LSP_TRANSLATE_TRACE="1",
                   LSP_TRANSLATE_API_KEY="test-only", LSP_TRANSLATE_HEADINGS=str(int(headings)))
        for name in list(env):
            if name in ("OPENAI_API_KEY", "OPENAI_BASE_URL", "OPENAI_MODEL") or (
                name.startswith("LSP_TRANSLATE_") and name not in {
                    "LSP_TRANSLATE_SERVER", "LSP_TRANSLATE_TRACE",
                    "LSP_TRANSLATE_API_KEY", "LSP_TRANSLATE_HEADINGS"
                }
            ):
                env.pop(name)
        env["LSP_TRANSLATE_CACHE_ENABLED"] = "0"
        env.update(settings or {})
        self.log = tempfile.TemporaryFile()
        self.addCleanup(self.log.close)
        self.process = subprocess.Popen(
            [str(PROXY), *args], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=self.log, cwd=cwd, env=env,
        )
        self.addCleanup(self.cleanup_process)
        self.messages = queue.Queue()

        def pump():
            while True:
                wire = read_frame(self.process.stdout)
                self.messages.put(wire)
                if wire is None:
                    break

        self.reader = threading.Thread(target=pump, daemon=True)
        self.reader.start()

    def logs(self):
        self.log.seek(0)
        return self.log.read().decode(errors="replace")

    def cleanup_process(self):
        if self.process.poll() is None:
            self.process.stdin.close()
            try:
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
        self.reader.join(timeout=2)
        self.process.stdin.close()
        self.process.stdout.close()

    def send(self, wire):
        self.process.stdin.write(wire)
        self.process.stdin.flush()

    def receive(self, timeout=5):
        try:
            wire = self.messages.get(timeout=timeout)
        except queue.Empty:
            self.fail("response timeout\n" + self.logs())
        if wire is None:
            self.fail("unexpected EOF\n" + self.logs())
        return wire

    def finish(self, code=0):
        status = self.process.wait(timeout=6)
        self.assertEqual(status, code, self.logs())
        self.assertIsNone(self.messages.get(timeout=2), "unexpected additional response")


class Session(Harness):
    def test_bidirectional(self):
        self.start("normal")
        self.send(HOVER[:8])
        self.send(HOVER[8:] + CANCELLED + COMPLETION)
        self.assertEqual(self.receive(), REVERSE)
        self.assertEqual(self.receive(), frame(id=2, result=[]))
        self.assertEqual(self.receive(), frame(method="custom/通知", params={}))
        self.send(frame(id=1, result=[]) + frame(method="$/cancelRequest", params={"id": "1"}))
        self.assertEqual(self.receive(), frame(id="1", error={"code": -32800, "message": "cancelled"}))
        self.assertEqual(self.receive(), RESPONSE)
        self.send(frame(id=3, method="shutdown"))
        self.assertEqual(self.receive(), frame(id=3, result=None))
        self.send(EXIT)
        self.finish()
        self.assertEqual(self.logs().count("hover elapsed_ms="), 2)
        self.assertIn("cancelled=true", self.logs())
        self.assertNotIn("示例", self.logs())

    def test_child_exit_drains_output_with_client_still_open(self):
        self.start("crash")
        self.assertEqual(self.receive(), RESPONSE)
        self.finish(7)

    def check_headings(self, enabled):
        self.start("headings", headings=enabled)
        self.send(HOVER + CANCELLED + COMPLETION
                  + frame(method="$/cancelRequest", params={"id": "1"})
                  + b"".join(frame(id=i, method="textDocument/hover", params=POSITION)
                             for i in (3, 4, 5)))
        self.assertEqual(b"".join(self.receive() for _ in range(6)), heading_responses(enabled))
        self.send(EXIT)
        self.finish()

    def test_headings_off_by_default(self):
        self.check_headings(False)

    def test_only_enabled_markdown_headings_change(self):
        self.check_headings(True)

    def test_large_message_preserves_headers_and_payload(self):
        self.start("echo")
        wire = b"Content-Type: application/vscode-jsonrpc; charset=utf-8\r\n"
        wire += frame(method="custom/large", params={"text": "文档" * 100_000})
        self.send(wire)
        self.assertEqual(self.receive(), wire)
        self.send(EXIT)
        self.finish()

    def test_truncated_input_terminates_session(self):
        self.start("hang")
        self.send(b"Content-Length: 42\r\n\r\n{}")
        self.process.stdin.close()
        self.finish(1)
        self.assertIn("incomplete LSP body", self.logs())

    def test_client_eof(self):
        self.start("eof")
        self.send(HOVER)
        self.process.stdin.close()
        self.assertEqual(self.receive(), RESPONSE)
        self.finish()

    def test_unresponsive_child_is_reaped(self):
        self.start("hang")
        self.send(EXIT)
        self.finish(1)
        self.assertIn("timed out", self.logs())
        if os.name == "posix":
            pid = int(self.logs().split("mock pid=")[1].splitlines()[0])
            with self.assertRaises(ProcessLookupError):
                os.kill(pid, 0)

    def test_recursive_server_rejected(self):
        result = subprocess.run([str(PROXY)], capture_output=True, timeout=5,
                                env=dict(os.environ, LSP_TRANSLATE_SERVER=str(PROXY)))
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(b"recursive server", result.stderr)
        self.assertEqual(result.stdout, b"")

    @unittest.skipUnless(SERVER, "set LSP_TRANSLATE_SERVER to test a real rust-analyzer")
    def test_rust_analyzer(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            (root / "Cargo.toml").write_text('[package]\nname="demo"\nversion="0.1.0"\nedition="2021"\n')
            (root / "src").mkdir()
            path = root / "src" / "main.rs"
            source = ("/// Doubles a number.\nfn double(x: i32) -> i32 { x * 2 }\n"
                      "fn main() {\n    let answer = double(21);\n    let = 42;\n}\n")
            path.write_text(source)
            self.start(cwd=root)
            diagnostics = []

            def request(i, method, params):
                self.send(frame(id=i, method=method, params=params))
                while True:
                    msg = decode(self.receive(timeout=30))
                    if "method" not in msg:
                        self.assertEqual(msg["id"], i)
                        # Initial indexing can invalidate a pending hover.
                        if method == "textDocument/hover" and msg.get("error", {}).get("code") == -32801:
                            return None
                        self.assertNotIn("error", msg)
                        return msg["result"]
                    if "id" in msg:
                        self.send(frame(id=msg["id"], result=None))
                    elif msg["method"] == "textDocument/publishDiagnostics":
                        if msg["params"]["uri"] == path.as_uri():
                            diagnostics[:] = msg["params"]["diagnostics"]

            capabilities = {"textDocument": {
                "publishDiagnostics": {}, "hover": {"contentFormat": ["markdown"]},
            }}
            init = request(0, "initialize", {
                "processId": os.getpid(), "rootUri": root.as_uri(), "capabilities": capabilities,
                "initializationOptions": {"checkOnSave": False, "cargo": {"offline": True}},
            })
            self.assertTrue(init["capabilities"]["hoverProvider"])
            self.send(frame(method="initialized", params={}))
            document = {"uri": path.as_uri()}
            self.send(frame(method="textDocument/didOpen", params={"textDocument": {
                **document, "version": 1, "languageId": "rust", "text": source,
            }}))
            position = {"textDocument": document, "position": {"line": 3, "character": 20}}
            deadline = time.monotonic() + 45
            i = 1
            while True:
                hover = request(i, "textDocument/hover", position)
                if hover and "Doubles a number" in str(hover) and diagnostics:
                    break
                if time.monotonic() > deadline:
                    self.fail(f"hover={hover}, diagnostics={diagnostics}\n{self.logs()}")
                time.sleep(0.2)
                i += 1
            self.assertTrue(any(d["range"]["start"]["line"] == 4 for d in diagnostics))
            definition = request(i + 1, "textDocument/definition", position)
            self.assertEqual(definition[0]["range"]["start"]["line"], 1)
            completion = request(i + 2, "textDocument/completion", position)
            items = completion if isinstance(completion, list) else completion["items"]
            self.assertTrue(any(item["label"].startswith("double") for item in items))
            request(i + 3, "shutdown", None)
            self.send(EXIT)
            self.finish()


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--mock":
        mock_server(sys.argv[2])
    else:
        unittest.main()
