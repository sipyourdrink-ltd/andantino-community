"""Exercise the local API boundary in memory, without a listener or user files."""

import argparse
from email.message import Message
import io
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "engine"))
with patch.dict(os.environ, {"KB_ROOT": tempfile.gettempdir()}):
    import kb_serve as serve


KEY = "ab" * 32  # Public synthetic fixture, never an application credential.
PORT = 43121


def handler(path, authorization=None, *, origin=None, host=None, body=b"{}"):
    request = object.__new__(serve.KBQueryHandler)
    request.path = path
    request.headers = Message()
    request.headers["Host"] = host or f"127.0.0.1:{PORT}"
    if authorization is not None:
        request.headers["Authorization"] = authorization
    if origin is not None:
        request.headers["Origin"] = origin
    request.headers["Content-Type"] = "application/json"
    request.headers["Content-Length"] = str(len(body))
    request.server = SimpleNamespace(server_port=PORT, session_token=KEY)
    request.rfile = MagicMock(wraps=io.BytesIO(body))
    request.close_connection = False
    request._send_error = MagicMock()
    request._send_response = MagicMock()
    return request


class APIBoundaryTests(unittest.TestCase):
    def test_every_api_route_authenticates_before_work_or_body_read(self):
        routes = [
            ("GET", "/api/search?q=fixture"),
            ("GET", "/api/grounding?q=fixture"),
            ("GET", "/api/status"),
            ("GET", "/api/library-readiness?folder=/synthetic"),
            ("POST", "/api/index"),
        ]
        values = [None, "", "Bearer wrong", "Basic " + KEY,
                  "Bearer " + "cd" * 32, "Bearer café", "Bearer \ud800"]
        for method, path in routes:
            for value in values:
                with self.subTest(method=method, path=path, credential_kind=values.index(value)):
                    request = handler(path, value)
                    with patch.object(serve, "INDEX") as index, \
                         patch.object(serve, "run_kb_query") as query, \
                         patch.object(serve, "term_counts") as terms, \
                         patch.object(serve.os.path, "isdir") as isdir, \
                         patch.object(serve.Path, "resolve") as resolve:
                        getattr(request, "do_" + method)()
                        self.assertEqual(request._send_error.call_args.args[0], 401)
                        self.assertEqual(request._send_error.call_args.args[2],
                                         {"error": "API session authentication required"})
                        self.assertTrue(request.close_connection)
                        self.assertEqual(index.mock_calls, [])
                        query.assert_not_called()
                        terms.assert_not_called()
                        isdir.assert_not_called()
                        resolve.assert_not_called()
                        request.rfile.read.assert_not_called()

    def test_duplicate_or_cleared_credentials_are_rejected(self):
        request = handler("/api/status", "Bearer " + KEY)
        request.headers["Authorization"] = "Bearer " + KEY
        self.assertFalse(request._authenticated())
        self.assertEqual(request._send_error.call_args.args[0], 401)
        for key in ("", None):
            request = handler("/api/status", "Bearer " + KEY)
            request.server.session_token = key
            self.assertFalse(request._authenticated())

    def test_host_and_origin_use_the_actual_port(self):
        for host in ("127.0.0.1", "localhost"):
            for origin in (None, f"http://127.0.0.1:{PORT}", f"http://localhost:{PORT}"):
                with self.subTest(host=host, origin=origin):
                    request = handler("/api/status", "Bearer " + KEY,
                                      host=f"{host}:{PORT}", origin=origin)
                    self.assertTrue(request._local_request_ok())
        invalid = [
            {"host": f"127.0.0.1:{PORT + 1}"},
            {"host": "localhost"},
            {"host": f"example.invalid:{PORT}"},
            {"origin": f"http://localhost:{PORT + 1}"},
            {"origin": "http://localhost"},
            {"origin": f"https://127.0.0.1:{PORT}"},
            {"origin": f"http://example.invalid:{PORT}"},
            {"origin": "null"},
        ]
        for fields in invalid:
            with self.subTest(fields=fields):
                request = handler("/api/status", "Bearer " + KEY, **fields)
                with patch.object(serve, "INDEX") as index:
                    request.do_GET()
                    self.assertEqual(request._send_error.call_args.args[0], 403)
                    self.assertEqual(index.mock_calls, [])
        for name in ("Host", "Origin"):
            request = handler("/api/status", "Bearer " + KEY,
                              origin=f"http://localhost:{PORT}")
            request.headers[name] = request.headers[name]
            self.assertFalse(request._local_request_ok())

    def test_authorized_read_routes_retain_their_contracts(self):
        with patch.object(serve, "INDEX") as index, \
             patch.object(serve, "run_kb_query", return_value='{"hits": []}') as query, \
             patch.object(serve, "term_counts", return_value={"grounding": {"fixture": 1}, "words": {"fixture": 1}}) as terms:
            index.status.return_value = {"indexing": False, "doc_count": 1}
            index.readiness.return_value = {"folder": "/synthetic", "skipped": []}
            index.search_filter.return_value = "synthetic filter"
            for path in ("/api/status", "/api/library-readiness?folder=/synthetic",
                         "/api/search?q=fixture&folder=/synthetic",
                         "/api/grounding?q=fixture&folder=/synthetic"):
                request = handler(path, "Bearer " + KEY)
                request.do_GET()
                request._send_error.assert_not_called()
                self.assertEqual(request._send_response.call_args.args[0], 200)
            self.assertEqual(json.loads(request._send_response.call_args.args[2]),
                             {"grounding": {"fixture": 1}, "words": {"fixture": 1}})
            index.status.assert_called_once_with()
            index.readiness.assert_called_once_with("/synthetic")
            query.assert_called_once_with("fixture", 5, where="synthetic filter")
            terms.assert_called_once_with("fixture", where="synthetic filter")

    def test_authorized_multiple_folders_rescan_and_busy_response(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(serve, "INDEX") as index:
            root = Path(directory)
            first, second = root / "first", root / "second"
            first.mkdir()
            second.mkdir()
            index.kb_root = root / "index"
            index.start.side_effect = [True, True, False, True]
            for folder, status in ((first, 202), (second, 202), (first, 409), (first, 202)):
                body = json.dumps({"folder": str(folder)}).encode()
                request = handler("/api/index", "Bearer " + KEY, body=body)
                request.do_POST()
                response = request._send_error if status == 409 else request._send_response
                self.assertEqual(response.call_args.args[0], status)
            self.assertEqual([call.args[0] for call in index.start.call_args_list],
                             [first.resolve(), second.resolve(), first.resolve(), first.resolve()])

    def test_authenticated_index_keeps_json_and_body_limits(self):
        request = handler("/api/index", "Bearer " + KEY)
        request.headers.replace_header("Content-Type", "text/plain")
        request.do_POST()
        self.assertEqual(request._send_error.call_args.args[0], 415)
        request.rfile.read.assert_not_called()
        request = handler("/api/index", "Bearer " + KEY)
        request.headers.replace_header("Content-Length", str(serve.MAX_BODY + 1))
        with patch.object(serve, "INDEX") as index:
            index.kb_root = Path("/synthetic")
            request.do_POST()
            self.assertEqual(request._send_error.call_args.args[0], 400)
            request.rfile.read.assert_not_called()
            index.start.assert_not_called()

    def test_static_shell_contains_no_credential_and_does_not_touch_index(self):
        request = handler("/")
        with patch.object(serve, "INDEX") as index:
            request.do_GET()
            self.assertEqual(index.mock_calls, [])
        content = request._send_response.call_args.args[2].decode()
        self.assertNotIn(KEY, content)
        self.assertNotIn("localStorage", content)
        self.assertNotIn("sessionStorage", content)
        self.assertIn("redirect: 'error'", content)
        self.assertIn("type=\"password\"", content)
        self.assertIn("Authorization: `Bearer ${sessionKey}`", content)

    def test_responses_cannot_be_cached(self):
        for method, args in (("_send_response", (200, "application/json", b"{}")),
                             ("_send_error", (401, "Unauthorized", {"error": "unauthorized"}))):
            request = handler("/api/status")
            request.send_response = MagicMock()
            request.send_header = MagicMock()
            request.end_headers = MagicMock()
            request.wfile = io.BytesIO()
            getattr(serve.KBQueryHandler, method)(request, *args)
            request.send_header.assert_any_call("Cache-Control", "no-store")
            self.assertFalse(any(call.args[0].lower().startswith("access-control-")
                                 for call in request.send_header.call_args_list))


class StartupCredentialTests(unittest.TestCase):
    def test_exact_private_message_is_required(self):
        self.assertEqual(serve.read_session_token(io.StringIO(KEY + "\n")), KEY)
        for text in ("", KEY, KEY + "\nextra", KEY + "\n\n", "z" * 64 + "\n",
                     "ab" * 31 + "\n", "ab" * 33 + "\n", "é" * 64 + "\n"):
            with self.subTest(length=len(text)):
                with self.assertRaises(ValueError):
                    serve.read_session_token(io.StringIO(text))
        tty = MagicMock()
        tty.isatty.return_value = True
        with self.assertRaises(ValueError):
            serve.read_session_token(tty)
        tty.read.assert_not_called()

    def test_invalid_startup_fails_before_binding_or_background_work(self):
        cases = [(False, ""), (True, ""), (True, "invalid"), (True, KEY + "\nextra")]
        for enabled, text in cases:
            with self.subTest(enabled=enabled, length=len(text)):
                args = argparse.Namespace(auth_stdin=enabled, kb_root=None, port=0)
                with patch.object(serve.sys, "stdin", io.StringIO(text)), \
                     patch.object(serve, "KBHTTPServer") as server, \
                     patch.object(serve.threading, "Thread") as thread, \
                     patch.object(serve, "IndexJob") as index, \
                     self.assertRaises(SystemExit) as error:
                    serve.main(args)
                self.assertNotIn(KEY, str(error.exception))
                server.assert_not_called()
                thread.assert_not_called()
                index.assert_not_called()

    def test_successful_startup_never_prints_key_and_clears_on_shutdown(self):
        args = argparse.Namespace(auth_stdin=True, kb_root=None, port=0)
        stdin, stdout = io.StringIO(KEY + "\n"), io.StringIO()
        with patch.object(serve.sys, "stdin", stdin), \
             patch.object(serve.sys, "stdout", stdout), \
             patch.object(serve, "KBHTTPServer") as factory, \
             patch.object(serve.threading, "Thread"):
            server = factory.return_value
            server.server_address = ("127.0.0.1", PORT)
            server.serve_forever.side_effect = KeyboardInterrupt
            serve.main(args)
            self.assertEqual(factory.call_args.args[3], KEY)
            self.assertEqual(server.session_token, "")
            server.server_close.assert_called_once_with()
        self.assertTrue(stdin.closed)
        self.assertNotIn(KEY, stdout.getvalue())
        self.assertIn(f"http://127.0.0.1:{PORT}", stdout.getvalue())


if __name__ == "__main__":
    unittest.main()
