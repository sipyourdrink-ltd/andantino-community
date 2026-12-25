"""Authenticated, stateless Streamable HTTP transport for the read-only bridge."""

import argparse
import asyncio
import base64
import hmac
import json
import logging
from pathlib import Path
import re
import sys

from aiohttp import ClientError, ClientSession, web
import jwt

sys.path.insert(0, str(Path(__file__).resolve().parent))
import andantino_bridge as bridge
import andantino_hybrid as hybrid
from andantino_queries import query_variants

CALL_TIMEOUT = 30
EMBED_TIMEOUT = 60
IDLE_SECONDS = 120
MAX_ACTIVE = 8
MAX_REPLY = 4 * 1024 * 1024
VERSIONS = (bridge.MODERN_VERSION, *bridge.PROTOCOL_VERSIONS)


class Bearer:
    def __init__(self, data):
        if not re.fullmatch(rb"[0-9a-f]{64}\n?", data):
            raise ValueError("Expected a 32-byte bearer secret encoded as lowercase hex")
        self.expected = b"Bearer " + data.rstrip(b"\n")

    async def accepts(self, headers):
        values = headers.getall("Authorization", [])
        return len(values) == 1 and hmac.compare_digest(
            values[0].encode("utf-8", "replace"), self.expected
        )


class Access:
    def __init__(self, data):
        config = json.loads(data, object_pairs_hook=bridge.unique_members)
        team, audience, emails = config["team"], config["audience"], config["emails"]
        if (not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", team)
                or not isinstance(audience, str) or not audience.strip()
                or not isinstance(emails, list) or not emails
                or not all(re.fullmatch(r"[^\s@*]+@[^\s@*]+", item) for item in emails)):
            raise ValueError("Invalid Cloudflare Access configuration")
        self.issuer = f"https://{team}.cloudflareaccess.com"
        self.audience = audience
        self.emails = {item.lower() for item in emails}
        self.keys = jwt.PyJWKClient(self.issuer + "/cdn-cgi/access/certs", timeout=5)
        self.lock = asyncio.Lock()

    async def accepts(self, headers):
        values = headers.getall("Cf-Access-Jwt-Assertion", [])
        if len(values) != 1:
            return False
        token = values[0]
        try:
            header = jwt.get_unverified_header(token)
            if header.get("alg") != "RS256" or not isinstance(header.get("kid"), str):
                return False
            async with self.lock:
                key = await asyncio.to_thread(self.keys.get_signing_key, header["kid"])
            claims = jwt.decode(token, key.key, algorithms=["RS256"], issuer=self.issuer,
                                audience=self.audience, options={
                                    "require": ["exp", "nbf", "iat", "iss", "aud", "email"],
                                })
            return (claims.get("type") == "app" and isinstance(claims["email"], str)
                    and claims["email"].lower() in self.emails)
        except (jwt.PyJWTError, ValueError, TypeError, OverflowError, RecursionError):
            return False


async def _ollama(session, path, body=None):
    """Only the dedicated local sidecar receives the query. Bound every response."""
    async with session.request(
        "GET" if body is None else "POST", "http://ollama:11434/api/" + path,
        json=body, allow_redirects=False, headers={"Accept-Encoding": "identity"},
    ) as response:
        if response.status != 200:
            raise ValueError("Ollama request failed")
        data = bytearray()
        async for block in response.content.iter_chunked(16384):
            data.extend(block)
            if len(data) > 256 * 1024:
                raise ValueError("Ollama response too large")
        return json.loads(data, object_pairs_hook=bridge.unique_members)


async def query_embedding(expected, query):
    vectors = await query_embeddings(expected, [query])
    return vectors[0] if vectors is not None else None


async def query_embeddings(expected, queries):
    """Pin the runtime and model layer, then check which manifest was loaded."""
    try:
        if (not isinstance(queries, list) or not 1 <= len(queries) <= 2
                or any(not isinstance(q, str) or not 1 <= len(q.strip()) <= 500 for q in queries)):
            return None
        async with asyncio.timeout(EMBED_TIMEOUT), ClientSession(trust_env=False, auto_decompress=False) as session:
            version = await _ollama(session, "version")
            if version["version"] != expected["ollama_version"]:
                return None
            manifest = hybrid.manifest_digest(await _ollama(session, "tags"))
            show = await _ollama(session, "show", {"model": hybrid.MODEL})
            hybrid.verify_artifact(show, expected)
            request = hybrid.embed_request([hybrid.QUERY_PREFIX + query for query in queries], cpu=True)
            result = await _ollama(session, "embed", request)
            if (result["model"] != hybrid.MODEL
                    or hybrid.manifest_digest(await _ollama(session, "ps")) != manifest):
                return None
            vectors = result["embeddings"]
            if not isinstance(vectors, list) or len(vectors) != len(queries):
                return None
            return [hybrid.validate_vector(vector) for vector in vectors]
    except (ClientError, OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
        return None


def call_budget(name, embedding, arguments=None):
    embeds = name == "search" and (arguments or {}).get("mode", "auto") == "auto"
    return CALL_TIMEOUT + (EMBED_TIMEOUT if embeds and isinstance(embedding, dict) else 0)


class Reader:
    """A single private stdio session. Forward only validated tool inputs."""

    def __init__(self, index, library, *, embedding=None, idle_seconds=IDLE_SECONDS):
        if type(idle_seconds) is not int or not 0 <= idle_seconds <= IDLE_SECONDS:
            raise ValueError("Reader idle seconds must be an integer from 0 to 120")
        self.index, self.library = index, library
        self.embedding = embedding
        self.idle_seconds = idle_seconds
        self.hybrid_ready = None  # Unknown until this worker reports its index mode.
        self.lock = asyncio.Lock()
        self.process = self.scratch = self.timer = None

    async def _stop(self):
        self.hybrid_ready = None
        if self.timer:
            self.timer.cancel()
            self.timer = None
        if self.process:
            if self.process.returncode is None:
                try:
                    self.process.kill()
                except ProcessLookupError:
                    pass
            await self.process.communicate()
            self.process = None
        if self.scratch:
            self.scratch.cleanup()
            self.scratch = None

    async def close(self, app=None):
        async with self.lock:
            await self._stop()

    async def _exchange(self, name, arguments):
        if self.process is None:
            self.hybrid_ready = None
            self.scratch = bridge.reader_scratch(self.index)
            command, env = bridge.reader_command(
                self.index, self.scratch.name, ["--index", str(self.index), "stdio"],
                library=self.library,
            )
            if self.embedding is not None:
                env["ANDANTINO_HYBRID"] = bridge.dump(self.embedding)
            self.process = await asyncio.create_subprocess_exec(
                *command, env=env, close_fds=True, limit=MAX_REPLY,
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )
        embeds = name == "search" and arguments.get("mode", "auto") == "auto"
        if self.embedding is not None and embeds and self.hybrid_ready is None:
            # Context or explicit FTS may have created the worker first. Check
            # its stamp when auto first needs it; known FTS stays model-free.
            await self._exchange("status", {})
        metadata = {bridge.VERSION_KEY: bridge.MODERN_VERSION, bridge.CAPABILITIES_KEY: {}}
        if self.embedding is not None and self.hybrid_ready and embeds:
            arguments = {**arguments, "query": arguments["query"].strip()}
            queries = query_variants(arguments["query"], arguments.get("alternate_query"))
            if len(queries) == 2:
                vectors = await query_embeddings(self.embedding, queries)
                if vectors is not None:
                    metadata[bridge.PRIVATE_VECTOR], metadata[bridge.PRIVATE_ALTERNATE_VECTOR] = vectors
            else:
                vector = await query_embedding(self.embedding, queries[0])
                if vector is not None:
                    metadata[bridge.PRIVATE_VECTOR] = vector
        request = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
            "_meta": metadata,
            "name": name, "arguments": arguments,
        }}
        async with asyncio.timeout(CALL_TIMEOUT):
            self.process.stdin.write((bridge.dump(request) + "\n").encode())
            await self.process.stdin.drain()
            reply = json.loads(await self.process.stdout.readline())
        if reply.get("id") != 1 or reply["result"]["isError"]:
            raise ValueError("Reader unavailable")
        if self.embedding is not None and name == "status":
            self.hybrid_ready = reply["result"]["structuredContent"]["mode"] == "hybrid"
        return reply["result"]

    async def call(self, name, arguments):
        async with self.lock:
            if self.timer:
                self.timer.cancel()
                self.timer = None
            try:
                async with asyncio.timeout(call_budget(name, self.embedding, arguments)):
                    result = await self._exchange(name, arguments)
                    if self.idle_seconds == 0:
                        # Reap the child before releasing the per-reader lock.
                        # A second call must not overlap its predecessor's cache.
                        await self._stop()
            except BaseException:
                await self._stop()
                raise
            if self.idle_seconds:
                self.timer = asyncio.get_running_loop().call_later(
                    self.idle_seconds, lambda: asyncio.create_task(self.close()),
                )
            return result


def response(status, data=None, **headers):
    headers["Cache-Control"] = "private, no-store"
    if data is None:
        result = web.Response(status=status, headers=headers)
        if status >= 400:
            result.force_close()  # A rejected POST may still have an unread body.
        return result
    return web.json_response(data, status=status, headers=headers, dumps=bridge.dump)


def matches_headers(headers, version, method, params):
    if headers.getall("Mcp-Method", []) != [method]:
        return False
    metadata = params.get("_meta")
    if not isinstance(metadata, dict) or metadata.get(bridge.VERSION_KEY) != version:
        return False
    names = headers.getall("Mcp-Name", [])
    if method not in ("tools/call", "prompts/get", "resources/read"):
        return not names
    if len(names) != 1:
        return False
    name = names[0]
    if name.startswith("=?base64?") and name.endswith("?="):
        try:
            name = base64.b64decode(name[9:-2], validate=True).decode()
        except ValueError:
            return False
    return name == params.get("uri" if method == "resources/read" else "name")


async def dispatch(message, headers, reader):
    if (not isinstance(message, dict) or message.get("jsonrpc") != "2.0"
            or not isinstance(message.get("method"), str)
            or "result" in message or "error" in message
            or ("id" in message and type(message["id"]) not in (int, str))):
        return response(400, {"jsonrpc": "2.0", **bridge.rpc_error(-32600, "Invalid request")})
    method, params = message["method"], message.get("params", {})
    envelope = {"jsonrpc": "2.0", "id": message.get("id")}

    def error(code, reason, **data):
        return response(400, {**envelope, **bridge.rpc_error(code, reason, **data)})

    versions = headers.getall("MCP-Protocol-Version", [])
    if len(versions) > 1:
        return error(-32020, "Header mismatch")
    version = versions[0] if versions else "2025-03-26"
    if version not in VERSIONS:
        return error(-32022, "Unsupported protocol version", supported=VERSIONS, requested=version)
    if not isinstance(params, dict):
        return error(-32602, "Parameters must be an object")
    if "id" not in message:
        return response(202)
    modern = version == bridge.MODERN_VERSION
    if modern or bridge.modern_request(method, params):
        if not modern or not matches_headers(headers, version, method, params):
            return error(-32020, "Header mismatch")
        invalid = bridge.metadata_error(params)
        if invalid:
            return response(400, {**envelope, **invalid})
    if method != "tools/call":
        # Legacy HTTP does not require the server to issue a session ID.
        session = bridge.Session(None)
        session.ready = True
        result = session.request(method, params)
        status = 404 if modern and result.get("error", {}).get("code") == -32601 else 200
        return response(status, {**envelope, **result})

    result = bridge.validate_call(params)
    if not result:
        name = params["name"]
        try:
            budget = call_budget(name, getattr(reader, "embedding", None), params.get("arguments", {}))
            async with asyncio.timeout(budget + 1):  # Also bound the queue wait.
                result = {"result": await reader.call(name, params.get("arguments", {}))}
        except Exception:
            # Never forward native diagnostics, database paths, or a query to logs.
            result = {"result": {"isError": True, "content": [
                {"type": "text", "text": "The approved library could not be read."},
            ]}}
    if "result" in result:
        if modern:
            result["result"]["resultType"] = "complete"
        else:
            result["result"].pop("resultType", None)
            result["result"].pop("structuredContent", None)
    return response(200, {**envelope, **result})


def application(auth, reader, hosts, origins):
    quiet = logging.Logger("andantino.http")
    quiet.disabled = True
    app = web.Application(client_max_size=bridge.MAX_MESSAGE_BYTES, handler_args={
        "logger": quiet, "access_log": None, "auto_decompress": False, "lingering_time": 0,
    })
    slots = asyncio.Semaphore(MAX_ACTIVE)

    async def handle(request):
        headers = request.headers
        host = headers.getall("Host", [])
        origin = headers.getall("Origin", [])
        if (len(host) != 1 or host[0].lower() not in hosts
                or (origin and (len(origin) != 1 or origin[0] not in origins))):
            return response(403)
        if request.raw_path != "/mcp":
            return response(404)
        if slots.locked():
            return response(503)
        async with slots:
            if not await auth.accepts(headers):
                if isinstance(auth, Bearer):
                    return response(401, **{"WWW-Authenticate": "Bearer"})
                return response(403)
            if request.method != "POST":
                return response(405, Allow="POST")
            if (request.content_type != "application/json" or "Content-Encoding" in headers
                    or len(headers.getall("Content-Type", [])) != 1):
                return response(415)
            if request.content_length is not None and request.content_length > bridge.MAX_MESSAGE_BYTES:
                return response(413)
            try:
                async with asyncio.timeout(5):
                    data = await request.read()
                message = json.loads(data.decode(), object_pairs_hook=bridge.unique_members,
                                     parse_constant=reject_constant)
            except web.HTTPRequestEntityTooLarge:
                return response(413)
            except TimeoutError:
                return response(408)
            except (ValueError, RecursionError):
                return response(400, {"jsonrpc": "2.0", **bridge.rpc_error(-32700, "Parse error")})
            return await dispatch(message, headers, reader)

    app.router.add_route("*", "/{path:.*}", handle)
    app.on_cleanup.append(reader.close)
    return app


def reject_constant(value):
    raise ValueError("Invalid JSON constant")


def main():
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("--index", required=True, type=Path)
    parser.add_argument("--library", required=True, type=Path)
    parser.add_argument("--allowed-host", required=True, action="append")
    parser.add_argument("--allowed-origin", action="append", default=[])
    parser.add_argument("--bind", choices=("127.0.0.1", "0.0.0.0"), default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--reader-idle-seconds", type=int, default=IDLE_SECONDS,
                        help="Keep the isolated reader for 0 to 120 idle seconds; 0 releases it after each call")
    parser.add_argument("--hybrid-gguf-sha256", help="Enable hybrid search with this GGUF digest")
    parser.add_argument("--ollama-version", help="Exact release shared with the document indexer")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--bearer-file", type=Path)
    group.add_argument("--access-file", type=Path)
    args = parser.parse_args()
    if not 0 <= args.reader_idle_seconds <= IDLE_SECONDS:
        parser.error("--reader-idle-seconds must be an integer from 0 to 120")
    if sys.platform != "linux" or not all(
        p.is_absolute() and p != Path("/") and p.resolve() == p for p in (args.index, args.library)
    ):
        parser.error("Use Linux with explicit absolute, canonical index and library directories")
    if (not all(re.fullmatch(r"[A-Za-z0-9.-]+(:[0-9]+)?", h) for h in args.allowed_host)
            or not all(re.fullmatch(r"https?://[A-Za-z0-9.-]+(:[0-9]+)?", o)
                       for o in args.allowed_origin)):
        parser.error("Configure exact Host and Origin values")
    try:
        secret = args.bearer_file or args.access_file
        if not secret.is_file() or any(
            secret.resolve().is_relative_to(root) for root in (args.index, args.library)
        ):
            raise ValueError("Invalid secret path")
        auth = (Bearer if args.bearer_file else Access)(secret.read_bytes())
    except (OSError, KeyError, ValueError, TypeError, RecursionError):
        parser.error("Cannot load authentication settings")
    embedding = None
    if args.hybrid_gguf_sha256 is not None or args.ollama_version is not None:
        try:
            embedding = hybrid.contract(args.hybrid_gguf_sha256, args.ollama_version)
        except ValueError as exc:
            parser.error(str(exc))
    app = application(auth, Reader(args.index, args.library, embedding=embedding,
                                   idle_seconds=args.reader_idle_seconds),
                      {h.lower() for h in args.allowed_host}, set(args.allowed_origin))
    web.run_app(app, host=args.bind, port=args.port, access_log=None, print=None,
                backlog=16, keepalive_timeout=10, shutdown_timeout=5)


if __name__ == "__main__":
    main()
