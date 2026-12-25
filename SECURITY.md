# Security and privacy reports

## Request a private channel

For a suspected security or privacy issue, email [hey@sipyourdrink.ltd](mailto:hey@sipyourdrink.ltd), the studio's [published general contact](https://github.com/sipyourdrink-ltd). Ask for a suitable private reporting channel.

In the first message, include the Andantino download version or source commit, the affected component and a brief non-sensitive summary. Use a fictional example when possible. Wait for an agreed channel before sending sensitive details or attachments. Keep personal documents, full indexes, private paths, local API credentials and unedited logs out of public issues and the initial email.

This is a general contact route; this document does not establish a dedicated security response service, response deadline or bounty program.

## Include the relevant version and boundary

The current published download is **0.2.1 Preview** for Apple Silicon and macOS 15 or later. It has an ad hoc signature, no Developer ID or Apple notarization. Gatekeeper rejected the Preview in recorded testing, and a clean Mac launch is unconfirmed. Keep macOS protections enabled and follow the [installation guidance](docs/install.md).

Source and download versions can differ; include the exact revision rather than assuming that a source fix is in a published bundle. See [versioning](docs/versioning.md) and [local data](docs/local-data.md).

The local MCP bridge reads an approved index. A connected client may forward search excerpts to its provider. Treat the selected folder, returned excerpts and any client/provider configuration as part of the report's privacy context; see [docs/mcp.md](docs/mcp.md).

## Ordinary bug reports

Use GitHub issues for non-sensitive defects. Reproduce them with the [fictional examples](docs/examples) or [fictional OCR scans](docs/scans), and describe the expected result, actual result and platform. Follow [CONTRIBUTING.md](CONTRIBUTING.md) for the existing checks and contribution process.
