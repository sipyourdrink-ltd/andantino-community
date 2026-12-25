"""Exercise the bundled stdio bridge without opening a user's local library."""

from io import BytesIO, StringIO
import json
from pathlib import Path
import sys
import unittest


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "engine"))
import andantino_bridge as bridge


def params(**values):
    return {"_meta": {
        bridge.VERSION_KEY: bridge.MODERN_VERSION,
        bridge.CAPABILITIES_KEY: {},
        bridge.CLIENT_KEY: {"name": "protocol-test", "version": "1"},
    }, **values}


class FakeTools:
    def __init__(self):
        self.calls = []

    def status(self):
        self.calls.append("status")
        return {"chunks": 3, "mode": "fts", "read_only": True}

    def search(self, query, limit):
        self.calls.append((query, limit))
        return {"mode": "fts", "hits": [], "confidence": None, "verdict": None}


class MCPTests(unittest.TestCase):
    def setUp(self):
        self.tools = FakeTools()
        self.session = bridge.Session(self.tools)

    def test_discovery_and_listing_are_stateless_and_cacheable(self):
        for method in ("server/discover", "tools/list"):
            with self.subTest(method=method):
                result = bridge.Session(self.tools).request(method, params())["result"]
                self.assertEqual(result["resultType"], "complete")
                self.assertEqual(result["ttlMs"], 0)
                self.assertEqual(result["cacheScope"], "private")
                if method == "server/discover":
                    self.assertEqual(result["supportedVersions"], [bridge.MODERN_VERSION])
                    self.assertEqual(result["capabilities"], {"tools": {}})
                    self.assertEqual(result["_meta"][bridge.SERVER_KEY], bridge.SERVER_INFO)
                else:
                    self.assertEqual({tool["name"] for tool in result["tools"]},
                                     {"status", "search", "read_passages"})
        self.assertEqual(self.tools.calls, [])

    def test_calls_need_no_handshake_and_preserve_structured_results(self):
        result = self.session.request("tools/call", params(name="status", arguments={}))["result"]
        self.assertEqual(result["resultType"], "complete")
        self.assertFalse(result["isError"])
        self.assertEqual(json.loads(result["content"][0]["text"]), result["structuredContent"])
        self.assertEqual(result["structuredContent"]["read_only"], True)
        self.assertEqual(self.tools.calls, ["status"])
        self.assertIsNone(self.session.version)
        self.assertFalse(self.session.ready)

    def test_metadata_is_required_on_each_modern_request(self):
        for missing in (bridge.VERSION_KEY, bridge.CAPABILITIES_KEY):
            values = params()
            del values["_meta"][missing]
            with self.subTest(missing=missing):
                self.assertEqual(self.session.request("tools/list", values)["error"]["code"], -32602)
        for identity in (None, {}, {"name": "test", "version": 1}):
            values = params()
            values["_meta"][bridge.CLIENT_KEY] = identity
            with self.subTest(identity=identity):
                self.assertEqual(self.session.request("tools/list", values)["error"]["code"], -32602)
        self.assertEqual(self.session.request("server/discover", {})["error"]["code"], -32602)
        for version in ("2099-01-01", bridge.PROTOCOL_VERSIONS[0]):
            values = params()
            values["_meta"][bridge.VERSION_KEY] = version
            error = self.session.request("server/discover", values)["error"]
            self.assertEqual(error["code"], -32022)
            self.assertEqual(error["data"], {"supported": [bridge.MODERN_VERSION], "requested": version})

    def test_unknown_or_malformed_calls_and_cursors_are_protocol_errors(self):
        for name, arguments in (("other", {}), ([], {}), ({}, {}), ("status", [])):
            error = self.session.request("tools/call", params(name=name, arguments=arguments))["error"]
            self.assertEqual(error["code"], -32602)
        self.assertEqual(self.session.request("tools/list", params(cursor="unissued"))["error"]["code"], -32602)
        self.assertEqual(self.tools.calls, [])

    def test_known_tool_input_errors_do_not_read_the_index(self):
        for name, arguments in (
            ("status", {"index": "other"}),
            ("search", {"query": ""}), ("search", {"query": "text", "limit": True}),
            ("search", {"query": "text", "limit": 21}),
            ("search", {"query": "text", "folder": "other"}),
        ):
            with self.subTest(name=name, arguments=arguments):
                result = self.session.request("tools/call", params(name=name, arguments=arguments))["result"]
                self.assertEqual(result["resultType"], "complete")
                self.assertTrue(result["isError"])
                self.assertIn("Invalid arguments", result["content"][0]["text"])
        self.assertEqual(self.tools.calls, [])

    def test_library_read_failures_remain_tool_errors(self):
        def revoked():
            raise ValueError("Approved library changed or became unavailable. Reconnect explicitly.")

        self.tools.status = revoked
        result = self.session.request("tools/call", params(name="status"))["result"]
        self.assertEqual(result["resultType"], "complete")
        self.assertTrue(result["isError"])
        self.assertIn("Reconnect explicitly", result["content"][0]["text"])
        self.assertNotIn("structuredContent", result)

    def test_legacy_methods_are_not_advertised_as_modern(self):
        for method in ("initialize", "ping", "resources/list"):
            with self.subTest(method=method):
                self.assertEqual(self.session.request(method, params())["error"]["code"], -32601)
        self.assertIsNone(self.session.version)

    def test_legacy_handshake_and_payloads_remain_compatible(self):
        for version in bridge.PROTOCOL_VERSIONS:
            with self.subTest(version=version):
                session = bridge.Session(self.tools)
                self.assertEqual(session.request("tools/list", {})["error"]["code"], -32002)
                result = session.request("initialize", {"protocolVersion": version})["result"]
                self.assertEqual(result["protocolVersion"], version)
                self.assertNotIn("resultType", result)
                session.notify("notifications/initialized")
                self.assertNotIn("ttlMs", session.request("tools/list", {})["result"])
                self.assertEqual(session.request("ping", {}), {"result": {}})
                result = session.request("tools/call", {"name": "status"})["result"]
                self.assertNotIn("resultType", result)
                self.assertNotIn("structuredContent", result)

    def test_stdio_framing_errors_and_notifications(self):
        messages = [
            {"jsonrpc": "2.0", "id": "discover", "method": "server/discover", "params": params()},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": True, "method": "tools/list", "params": params()},
            {"jsonrpc": "1.0", "id": "bad-envelope", "method": "tools/list", "params": params()},
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": params(name="status")},
        ]
        stream = BytesIO(("\n".join(json.dumps(item) for item in messages) + "\n{\n").encode())
        output = StringIO()
        bridge.stdio(stream, output, self.tools)
        replies = [json.loads(line) for line in output.getvalue().splitlines()]
        self.assertEqual(len(replies), 5)
        self.assertEqual(replies[0]["id"], "discover")
        self.assertNotIn("id", replies[1])
        self.assertEqual(replies[1]["error"]["code"], -32600)
        self.assertEqual(replies[2]["id"], "bad-envelope")
        self.assertEqual(replies[3]["result"]["structuredContent"]["chunks"], 3)
        self.assertEqual(replies[4]["error"]["code"], -32700)
        self.assertNotIn("id", replies[4])
        self.assertEqual(self.tools.calls, ["status"])
