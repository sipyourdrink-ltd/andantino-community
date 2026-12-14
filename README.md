<a href="https://getandantino.com/#gh-dark-mode-only"><img alt="Andantino — ask a question, get the line from your own document." src="https://getandantino.com/media/andantino-preview/header-dark.svg" width="100%"></a><a href="https://getandantino.com/#gh-light-mode-only"><img alt="Andantino — ask a question, get the line from your own document." src="https://getandantino.com/media/andantino-preview/header-light.svg" width="100%"></a>

<p align="center">
  <strong><a href="https://getandantino.com/#quick-install">Download for Mac</a></strong> &nbsp; · &nbsp;
  <a href="https://github.com/sipyourdrink-ltd/andantino-community/releases/tag/v0.2.0-preview.6">0.2.0 Preview</a> &nbsp; · &nbsp;
  <a href="docs/mcp.md">Connect an AI agent</a> &nbsp; · &nbsp;
  <a href="docs/build.md">Build from source</a>
</p>

# Search your documents on your Mac

Remember paying a security deposit, but forgot which file has the receipt? Search for **security deposit**. Andantino highlights the matching passage, shows the filename and takes you back to the source.

<p align="center">
  <a href="https://getandantino.com/media/andantino-preview/02-search-results.png"><img src="https://getandantino.com/media/andantino-preview/02-search-results.png" width="49%" alt="An English search for security deposit finds the receipt and highlights the matching words in the lease."></a>
  <a href="https://getandantino.com/media/andantino-preview/03-hebrew-dark.png"><img src="https://getandantino.com/media/andantino-preview/03-hebrew-dark.png" width="49%" alt="Right-to-left Hebrew search results in dark mode show the matching fee and the document line."></a>
</p>

[See which documents you can search](docs/install.md#what-can-i-search) · PDF, Word, rich text, HTML, Markdown and plain text.

[Which folder is searchable and what stays on this Mac?](docs/local-data.md)

**Scanned PDFs.** The [offline recognizer](docs/ocr-build.md) uses Apple Vision and Tesseract for PDF pages without readable text. It supports printed English, Russian and Hebrew. Rescan the folder after upgrading. Open the original page to check the result. [Try five fictional scans and mixed pages](docs/scans).

## Try the offline Preview

**0.2.0 (6) · Apple Silicon · macOS 15+ · 2.37 GB**

1. [Use the download helper or join both parts manually](docs/install.md). Both search models come with the app.
2. Download [two sample PDFs](docs/examples) to an empty folder. Choose **Add Folder…** and wait for indexing to finish.
3. Search for **Nectarine**, then choose **Preview Source**. The survey starts at sunrise on Thursday, on page 2 of *Bulletin.pdf*.

> [!IMPORTANT]
> This Preview uses an ad hoc signature. It has no Apple Developer ID or notarization. Gatekeeper rejected the staged app, and macOS may block launch. Keep security protections enabled. A clean Mac launch remains unconfirmed.

## Connect an AI agent

Give your agent [the installation instructions](https://getandantino.com/llms.txt) or [configure MCP over stdio](docs/mcp.md). The local bridge reads one approved index. It offers two tools.

| Tool | Example input | Result |
| --- | --- | --- |
| `status` | `{}` | Indexed chunk count and read-only search mode |
| `search` | `{"query":"Nectarine","limit":3}` | Matching excerpts and source paths |

Start with fictional PDFs. A connected client may forward excerpts to its provider. Approve the folder and where its contents may go before using personal files.

## Explore the source

[SwiftUI app](Andantino/Sources) · [Python engine](engine) · [MCP bridge](engine/andantino_bridge.py) · [Build guide](docs/build.md)

The [MIT license](LICENSE) covers the original code. The [notice](NOTICE.md) explains the separate terms for branding and third-party components. The [release](https://github.com/sipyourdrink-ltd/andantino-community/releases/tag/v0.2.0-preview.6) includes checksums, source code and third-party notices.
