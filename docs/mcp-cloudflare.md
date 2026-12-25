# Connect through Cloudflare Access

Start with the disposable index from [Linux setup](linux.md). The Cloudflare reader has a separate loopback listener and validates Access assertions before serving tools. Use a hostname in a Cloudflare zone in the same account as your Zero Trust team.

## Configure Access and Tunnel

1. Create a **Self-hosted** Access application for the entire hostname, for example mcp.example.com. Attach a reusable **Allow** policy for the identities permitted to search. Select their identity providers.
2. In the application's advanced settings, enable **Managed OAuth**. Configure [dynamic client registration](https://developers.cloudflare.com/cloudflare-one/access-controls/applications/http-apps/managed-oauth/#managed-oauth-settings) for the redirect URIs your client uses. For desktop clients with local callbacks, enable the option for the actual callback host, localhost or loopback. Record the application's **AUD tag** and your team's domain prefix.
3. Create a dedicated [remotely managed Tunnel](https://developers.cloudflare.com/tunnel/get-started/). Save the connector token in $ANDANTINO_HOME/tunnel.token with mode 0600. Keep it outside the repository, source and index directories. Configure ingress before publishing DNS. The dashboard can create a DNS record when adding a public hostname. Use the [Tunnel configuration API](https://developers.cloudflare.com/api/tunnels/config/methods/update/) to stage ingress separately.

Use the following request body for the tunnel configuration. Substitute your host, team and AUD tag. The tunnel checks the Access assertion before forwarding the request. [Tunnel origin parameters](https://developers.cloudflare.com/tunnel/reference/origin-parameters/)

~~~json
{
  "config": {
    "ingress": [
      {
        "hostname": "mcp.example.com",
        "service": "http://127.0.0.1:8789",
        "originRequest": {
          "httpHostHeader": "mcp.example.com",
          "access": {
            "required": true,
            "teamName": "example-team",
            "audTag": ["replace-with-the-application-aud-tag"]
          }
        }
      },
      { "service": "http_status:404" }
    ]
  }
}
~~~

## Start the reader and connector

Save this as $ANDANTINO_HOME/access.json with mode 0600. Use the team prefix from example-team.cloudflareaccess.com, the same AUD tag as the tunnel, and the allowed email addresses from the Access policy. The configured Compose UID must be able to read both private files.

~~~json
{
  "team": "example-team",
  "audience": "replace-with-the-application-aud-tag",
  "emails": ["owner@example.com"]
}
~~~

From the repository root, use the existing server.env from Linux setup. If you change the listener port, update both the tunnel origin and the local test. The connector uses Linux host networking to reach this loopback listener and reads the token through its Compose secret. [Tunnel token files](https://developers.cloudflare.com/tunnel/reference/run-parameters/#token-file)

~~~sh
export ANDANTINO_HOME="$HOME/.local/share/andantino"
export ANDANTINO_ACCESS_HOST=mcp.example.com
export ANDANTINO_ACCESS_PORT=8789
export ANDANTINO_ACCESS_FILE="$ANDANTINO_HOME/access.json"
export ANDANTINO_TUNNEL_TOKEN_FILE="$ANDANTINO_HOME/tunnel.token"

docker compose --env-file "$ANDANTINO_HOME/server.env" \
  -f compose.yaml -f compose.cloudflare.yaml --profile cloudflare \
  up -d mcp-access cloudflared

curl -i -X POST -H "Host: $ANDANTINO_ACCESS_HOST" \
  -H 'Content-Type: application/json' \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}' \
  "http://127.0.0.1:$ANDANTINO_ACCESS_PORT/mcp"
~~~

Expect HTTP 403 from the loopback reader without an assertion. The reader checks the assertion's signature, issuer, audience, validity and email using the configured team's Access signing keys. Verify Cloudflare reports the tunnel as connected, then publish a **proxied CNAME** for mcp.example.com to the tunnel UUID followed by .cfargotunnel.com. [Tunnel DNS](https://developers.cloudflare.com/cloudflare-one/networks/connectors/cloudflare-tunnel/routing-to-tunnel/dns/)

## Connect and test

Without credentials, send a POST to https://mcp.example.com/mcp. For a non-browser request, Managed OAuth returns HTTP 401 with a WWW-Authenticate discovery header. Verify the response contains no tools or excerpts. [Managed OAuth discovery](https://developers.cloudflare.com/cloudflare-one/access-controls/applications/http-apps/managed-oauth/#authorization-flow)

Register the Streamable HTTP URL in Claude Code.

~~~sh
claude mcp add --transport http andantino-cloudflare https://mcp.example.com/mcp
~~~

Open Claude Code, run /mcp, select andantino-cloudflare, and complete browser sign-in with an allowed identity. Run status and search for the disposable text from setup. Verify an unlisted identity is denied. Other clients need Streamable HTTP and OAuth discovery compatible with [RFC 8707 resource indicators](https://datatracker.ietf.org/doc/html/rfc8707). [Claude Code MCP documentation](https://code.claude.com/docs/en/mcp)

To withdraw the endpoint, remove its proxied CNAME and stop the cloudflared service.
