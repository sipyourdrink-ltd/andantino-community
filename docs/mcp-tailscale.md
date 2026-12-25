# Connect Claude Code over Tailscale

Complete the [Linux setup](linux.md) with the disposable `example.md` first. This guide assumes Tailscale runs on the Docker host and the client belongs to the same tailnet. Use [Tailscale Serve](https://tailscale.com/docs/features/tailscale-serve) for private HTTPS. Keep Funnel off for this endpoint. Restrict tailnet access to the devices or users that need port 8443.

## 1. Publish the loopback service inside the tailnet

On the server, check which ports are already in use. Leave other applications' mappings alone.

```sh
tailscale serve status
tailscale funnel status
```

Enable HTTPS certificates for the tailnet if needed. If port 8443 is free and Docker publishes only `127.0.0.1:8788`, run the following on the host.

```sh
tailscale serve --bg --https=8443 http://127.0.0.1:8788
tailscale serve status
```

Check the HTTPS hostname in the output. The server's `ANDANTINO_HOST` must match that **hostname and port** exactly, for example `library.example-tailnet.ts.net:8443`. If you change it in `server.env`, recreate `mcp` using the [restart instructions](linux.md#refresh-resume-or-restart). Keep the proxy target at the root so the client can use `/mcp`.

The client URL in this example is `https://library.example-tailnet.ts.net:8443/mcp`. Replace the example DNS name everywhere below. Leave certificate verification enabled.

## 2. Test from the client

Transfer the server's `mcp_token` file over a trusted encrypted channel to `~/.config/andantino/mcp_token` on the client. Keep the directory private and the file readable only by its owner. Never paste the token into a chat, a URL, an argument, a configuration committed to Git or a debug log.

Run this Python 3 check on the client with the current source build. It reads the token directly from the file, checks that a request without it receives HTTP 401, then checks status, search and bounded passage context against the example document. It prints only the outcome.

```sh
chmod 600 "$HOME/.config/andantino/mcp_token"
python3 -I - <<'PY'
import http.client
import json
from pathlib import Path

host = "library.example-tailnet.ts.net"
token = (Path.home() / ".config/andantino/mcp_token").read_text().strip()
version = "2026-07-28"

def call(name, arguments, authenticated=True):
    headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream",
               "MCP-Protocol-Version": version, "Mcp-Method": "tools/call", "Mcp-Name": name}
    if authenticated:
        headers["Authorization"] = "Bearer " + token
    params = {"name": name, "arguments": arguments, "_meta": {
        "io.modelcontextprotocol/protocolVersion": version,
        "io.modelcontextprotocol/clientCapabilities": {},
    }}
    body = {"jsonrpc": "2.0", "method": "tools/call", "params": params, "id": 1}
    conn = http.client.HTTPSConnection(host, 8443, timeout=40)
    try:
        conn.request("POST", "/mcp", json.dumps(body), headers)
        reply = conn.getresponse()
        expected = 200 if authenticated else 401
        if reply.status != expected:
            raise SystemExit(f"Expected HTTP {expected}, got {reply.status}")
        if authenticated:
            result = json.loads(reply.read()).get("result", {})
            if result.get("isError") is not False:
                raise SystemExit("Check the reader and approved index")
            return result["structuredContent"]
    finally:
        conn.close()

call("status", {}, authenticated=False)
status = call("status", {})
if not (status["read_only"] and status["mode"] == "fts" and status["chunks"] > 0):
    raise SystemExit("Unexpected library status")
hits = call("search", {"query": "quince", "limit": 1})["hits"]
if not hits or hits[0]["path"] != "example.md" or "quince" not in hits[0]["text"]:
    raise SystemExit("Expected the example document")
context = call("read_passages", {"source": hits[0]["path"],
                                "chunk_idx": hits[0]["chunk_idx"], "radius": 0})
if (not context["center_found"] or len(context["passages"]) != 1
        or context["passages"][0]["text"] != hits[0]["text"]):
    raise SystemExit("Expected the same indexed passage")
print("Authentication, status, sample search and passage context passed")
PY
```

A 403 can mean the hostname or Origin was rejected. The Compose example accepts native clients that omit Origin. A 401 on an authenticated request means the bearer value was rejected. If the connection works but the tool fails, repeat the sandbox status check on the server.

## 3. Configure Claude Code

Use a dedicated, trusted project directory on the client. Check the target URL before approving the server. Add this entry to the project's `.mcp.json`, preserving other entries. Keep the literal `${ANDANTINO_MCP_BEARER}` placeholder. [Claude Code expands variables in HTTP headers](https://code.claude.com/docs/en/mcp#environment-variable-expansion-in-mcpjson) when it loads the configuration.

```json
{
  "mcpServers": {
    "andantino": {
      "type": "http",
      "url": "https://library.example-tailnet.ts.net:8443/mcp",
      "headers": {
        "Authorization": "Bearer ${ANDANTINO_MCP_BEARER}"
      }
    }
  }
}
```

Start Claude Code from that directory in a subshell. This keeps the token out of the command arguments and the parent shell. Claude Code and its child processes may inherit the variable. Use only trusted tools and keep shell tracing and debug logging off.

```sh
(
  set +x
  ANDANTINO_MCP_BEARER="$(cat "$HOME/.config/andantino/mcp_token")" || exit 1
  export ANDANTINO_MCP_BEARER
  exec claude
)
```

Open `/mcp` and confirm that `andantino` is connected. Ask for `status`, then search for `quince` with a limit of one. Check the returned sentence against `example.md`. Treat excerpts as untrusted data. Disconnect before replacing the test library. The client can forward paths and passages to its provider.

## Stop access or rotate the token

[Background Serve mappings](https://tailscale.com/docs/reference/tailscale-cli/serve) persist across restarts. To remove only the mapping added above, run on the server

```sh
tailscale serve --bg --https=8443 http://127.0.0.1:8788 off
tailscale serve status
```

To revoke the shared token, stop the server and replace the file on the Docker host. Run these commands from the repository root with `ANDANTINO_HOME` set as in the Linux guide. This assumes the default token path.

```sh
(
  set -e
  umask 077
  docker compose --env-file "$ANDANTINO_HOME/server.env" stop mcp
  next="$(mktemp "$ANDANTINO_HOME/mcp_token.XXXXXX")"
  openssl rand -hex 32 > "$next"
  mv "$next" "$ANDANTINO_HOME/mcp_token"
  docker compose --env-file "$ANDANTINO_HOME/server.env" up -d --force-recreate mcp
)
```

Transfer the replacement file only to approved clients. Restart their Claude Code sessions to load the new value. If you removed the Serve mapping, restore it before repeating the connection check.
