"""Transport tests use local generated credentials and a synthetic reader."""

import asyncio
import json
from pathlib import Path
import secrets
import sys
import tempfile
import time
import unittest
from unittest.mock import AsyncMock, Mock, patch

from aiohttp.test_utils import TestClient, TestServer
from cryptography.hazmat.primitives.asymmetric import rsa
import jwt

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "engine"))
import andantino_http as http
import andantino_bridge as bridge


def rpc(method, **params):
    return {"jsonrpc": "2.0", "method": method, "params": params, "id": 12}


class HTTPTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.token = secrets.token_hex(32)
        self.auth = http.Bearer(self.token.encode() + b"\n")
        self.reader = AsyncMock()
        self.reader.call.return_value = {"resultType": "complete", "structuredContent": {},
                                         "isError": False, "content": [{"type": "text", "text": "{}"}]}
        self.headers = {"Host": "example.test", "Authorization": "Bearer " + self.token,
                        "Accept": "application/json, text/event-stream"}
        self.client = await self.start(self.auth)

    async def start(self, auth):
        app = http.application(auth, self.reader, {"example.test"}, {"https://example.test"})
        client = TestClient(TestServer(app))
        await client.start_server()
        self.addAsyncCleanup(client.close)
        return client

    async def test_only_authenticated_json_on_one_endpoint(self):
        message = rpc("tools/call", name="status")
        for extra, code in [
            ({"Host": "elsewhere.test"}, 403), ({"Origin": "null"}, 403),
            ({"Origin": "https://example.test:123"}, 403), ({"Authorization": ""}, 401),
            ({"Authorization": "Bearer " + secrets.token_hex(32)}, 401),
            ({"Content-Encoding": "gzip"}, 415), ({"Content-Type": "text/plain"}, 415),
            ({"MCP-Protocol-Version": "unknown"}, 400),
        ]:
            response = await self.client.post("/mcp", headers=self.headers | extra, json=message)
            self.assertEqual(response.status, code)
        duplicate = [*self.headers.items(), ("Authorization", "Bearer " + self.token)]
        self.assertEqual((await self.client.post("/mcp", headers=duplicate, json=message)).status, 401)
        headers = self.headers | {"Content-Type": "application/json"}
        for data, code in [(b"{", 400), (b"[]", 400), (b'{"id":1,"id":2}', 400),
                           (b"NaN", 400), (b" " * (bridge.MAX_MESSAGE_BYTES + 1), 413)]:
            response = await self.client.post("/mcp", headers=headers, data=data)
            self.assertEqual(response.status, code)
        for path in ("/", "/api/index", "/mcp?query=fruit"):
            response = await self.client.post(path, headers=headers, json=message)
            self.assertEqual(response.status, 404)
        for method in ("GET", "DELETE"):
            response = await self.client.request(method, "/mcp", headers=headers)
            self.assertEqual(response.status, 405)
            self.assertEqual(response.headers["Allow"], "POST")
        self.reader.call.assert_not_awaited()

    async def test_legacy_stateless_http(self):
        headers = self.headers | {"Origin": "https://example.test"}
        latest = bridge.PROTOCOL_VERSIONS[0]
        response = await self.client.post("/mcp", headers=headers,
                                          json=rpc("initialize", protocolVersion=latest))
        self.assertEqual((await response.json())["result"]["protocolVersion"], latest)
        self.assertNotIn("Mcp-Session-Id", response.headers)
        headers["MCP-Protocol-Version"] = latest
        notification = {"jsonrpc": "2.0", "method": "notifications/initialized"}
        response = await self.client.post("/mcp", headers=headers, json=notification)
        self.assertEqual((response.status, await response.read()), (202, b""))
        response = await self.client.post("/mcp", headers=headers, json=rpc("tools/list"))
        tools = (await response.json())["result"]["tools"]
        self.assertEqual([t["name"] for t in tools], ["status", "search"])
        for params in ({"name": "index"}, {"name": "search", "arguments": {"query": " "}},
                       {"name": "search", "arguments": {"query": "fruit", "limit": 21}},
                       {"name": "status", "arguments": {"path": "/elsewhere"}}):
            await self.client.post("/mcp", headers=headers, json=rpc("tools/call", **params))
        self.reader.call.assert_not_awaited()
        response = await self.client.post("/mcp", headers=headers, json=rpc("tools/call", name="status"))
        self.assertIn("no-store", response.headers["Cache-Control"])
        result = (await response.json())["result"]
        self.assertFalse(result["isError"])
        self.assertNotIn("resultType", result)
        self.assertNotIn("structuredContent", result)
        self.reader.call.assert_awaited_once_with("status", {})

    async def test_modern_metadata_and_headers(self):
        meta = {bridge.VERSION_KEY: bridge.MODERN_VERSION, bridge.CAPABILITIES_KEY: {}}
        headers = self.headers | {"MCP-Protocol-Version": bridge.MODERN_VERSION,
                                  "Mcp-Method": "server/discover"}
        response = await self.client.post("/mcp", headers=headers,
                                          json=rpc("server/discover", _meta=meta))
        self.assertEqual((await response.json())["result"]["supportedVersions"], [bridge.MODERN_VERSION])
        arguments = {"query": "fruit"}
        message = rpc("tools/call", _meta=meta, name="search", arguments=arguments)
        headers["Mcp-Method"] = "tools/call"
        for changes in ({}, {"Mcp-Name": "status"}, {"Mcp-Method": "tools/list"},
                        {"Mcp-Name": "search", "MCP-Protocol-Version": "2025-03-26"}):
            response = await self.client.post("/mcp", headers=headers | changes, json=message)
            self.assertEqual(response.status, 400)
            self.assertEqual((await response.json())["error"]["code"], -32020)
        self.reader.call.assert_not_awaited()
        headers["Mcp-Name"] = "=?base64?c2VhcmNo?="
        response = await self.client.post("/mcp", headers=headers, json=message)
        result = (await response.json())["result"]
        self.assertEqual(result["resultType"], "complete")
        self.assertIn("structuredContent", result)
        self.reader.call.assert_awaited_once_with("search", arguments)
        self.reader.call.side_effect = RuntimeError("sensitive diagnostic")
        response = await self.client.post("/mcp", headers=headers, json=message)
        result = (await response.json())["result"]
        self.assertTrue(result["isError"])
        self.assertNotIn("sensitive", str(result))

    async def test_access_checks_signed_claims_and_never_falls_back_to_bearer(self):
        auth = http.Access(b'{"team":"example","audience":"example","emails":["owner@example.test"]}')
        self.assertEqual(auth.keys.uri, "https://example.cloudflareaccess.com/cdn-cgi/access/certs")
        client = await self.start(auth)
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        auth.keys.get_signing_key = Mock(return_value=Mock(key=key.public_key()))
        now = int(time.time())
        claims = {"type": "app", "email": "owner@example.test", "aud": ["example"], "iss": auth.issuer,
                  "exp": now + 60, "nbf": now - 10, "iat": now - 10}
        message = rpc("tools/call", name="status")
        response = await client.post("/mcp", headers=self.headers, json=message)
        self.assertEqual(response.status, 403)
        for updates in ({"type": "org"}, {"aud": ["other"]}, {"iss": "https://other.test"}, {"exp": now - 60},
                        {"nbf": now + 60}, {"email": "other@example.test"}, {}):
            token = jwt.encode(claims | updates, key, algorithm="RS256", headers={"kid": "test"})
            headers = self.headers | {"Cf-Access-Jwt-Assertion": token}
            response = await client.post("/mcp", headers=headers, json=message)
            self.assertEqual(response.status, 403 if updates else 200)
        self.reader.call.assert_awaited_once_with("status", {})

    def test_invalid_config(self):
        for value in (b"", b"short", b" " * 64, secrets.token_hex(32).encode() + b"\nextra"):
            with self.assertRaises(ValueError):
                http.Bearer(value)
        for team in ("example.test", "team/path", ""):
            with self.assertRaises(ValueError):
                http.Access(json.dumps({"team": team, "audience": "test",
                                        "emails": ["owner@example.test"]}))


class WorkerTests(unittest.IsolatedAsyncioTestCase):
    async def test_idle_and_timeout_reap_the_reader(self):
        with tempfile.TemporaryDirectory() as root:
            reader = http.Reader(Path(root) / "index", Path(root) / "library")
            self.addAsyncCleanup(reader.close)
            program = """
import json, sys
for line in sys.stdin:
    print(json.dumps({'id': 1, 'result': {'isError': False}}), flush=True)
"""
            with patch.object(bridge, "reader_command", return_value=(
                [sys.executable, "-IB", "-c", program], {}
            )), patch.object(http, "IDLE_SECONDS", 0.05):
                await reader.call("status", {})
                child = reader.process
                await reader.call("status", {})
                self.assertIs(child, reader.process)
                await asyncio.wait_for(child.wait(), 3)
                await reader.close()
                self.assertIsNone(reader.scratch)
            with patch.object(bridge, "reader_command", return_value=(
                [sys.executable, "-IB", "-c", "import time;time.sleep(10)"], {}
            )), patch.object(http, "CALL_TIMEOUT", 0.05), self.assertRaises(TimeoutError):
                await reader.call("status", {})
            self.assertIsNone(reader.process)
            self.assertIsNone(reader.scratch)
