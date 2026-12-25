<a href="https://getandantino.com/#gh-dark-mode-only"><img alt="Andantino — ask a question, get the line from your own document." src="https://getandantino.com/media/andantino-preview/header-dark.svg" width="100%"></a><a href="https://getandantino.com/#gh-light-mode-only"><img alt="Andantino — ask a question, get the line from your own document." src="https://getandantino.com/media/andantino-preview/header-light.svg" width="100%"></a>

<p align="center">
  <strong><a href="#install-on-mac">Download for Mac</a></strong> &nbsp; · &nbsp;
  <a href="https://github.com/sipyourdrink-ltd/andantino-community/releases/tag/v0.2.1">0.2.1 Preview</a> &nbsp; · &nbsp;
  <a href="docs/mcp.md">Connect an AI agent</a> &nbsp; · &nbsp;
  <a href="docs/linux.md">Linux server</a> &nbsp; · &nbsp;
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

**Long books are only partly searchable.** By default, a PDF with more than 60 pages, over 12 MB or made by a publisher or LaTeX tool is usually read for pages 1–2 only. An EPUB over 4 MB and a PDF over 80 MB are skipped. A smaller EPUB is indexed for its first 60,000 characters.

The source can index such books in full, one folder at a time. It is off by default and is not in the 0.2.1 download. **Full-book indexing stores a copy of the text on this Mac. Some licences limit copying. Check yours before you turn it on. Disconnect AI clients if excerpts must not leave.** [Limits and commands](docs/local-data.md#long-books).

## Install on Mac

**0.2.1 Preview · Apple Silicon · macOS 15+ · 3.02 GB** including both search models and offline OCR. Allow 12 GiB of free space.

> [!IMPORTANT]
> Gatekeeper rejected this Preview in testing. It has an ad hoc signature, no Developer ID and no Apple notarization. If your Mac blocks it, the installer stops and keeps the verified download. Leave macOS protections enabled. A clean Mac launch is unconfirmed.

Run in Terminal and confirm the download.

```sh
curl -fsSL https://raw.githubusercontent.com/sipyourdrink-ltd/andantino-community/main/install.sh | bash
```

[Inspect the installer](install.sh) · [Manual download and checksums](docs/install.md#download-both-parts-manually)

Once installed, save the [two sample PDFs](docs/examples) in an empty folder. Choose **Add Folder…**, wait for indexing, then search for **Nectarine**. Choose **Preview Source** to see that the survey starts at sunrise on Thursday, on page 2 of *Bulletin.pdf*.

## Run a Linux server

The source includes a Docker deployment for a Linux NAS or VPS. It indexes an
explicit selection of whole EPUBs, PDFs with a text layer, and text files, then
serves word search over authenticated HTTP MCP. The indexer runs separately;
the server reads the approved index through an isolated worker that exits when
idle. Full-text search is the default and runs without an embedding model.
Optional hybrid search uses a local Ollama model and a prepared vector index.
When query embeddings are unavailable, the server can return full-text matches.

[Linux setup and limits](docs/linux.md) · [Hybrid search and incremental updates](docs/linux-hybrid.md) · [Private HTTPS with Tailscale](docs/mcp-tailscale.md) · [Cloudflare Tunnel and Access](docs/mcp-cloudflare.md)

## Connect an AI agent

<a href="https://claude.com/#gh-light-mode-only"><img src="docs/assets/andantino-recommends-claude-light.svg?v=editorial-2#gh-light-mode-only" width="177" height="20" alt="Andantino recommends Claude"></a><a href="https://claude.com/#gh-dark-mode-only"><img src="docs/assets/andantino-recommends-claude-dark.svg?v=editorial-2#gh-dark-mode-only" width="177" height="20" alt="Andantino recommends Claude"></a>

**We recommend Claude Code** for local setup on your Mac. You can also use another local agent that supports MCP over stdio.

Give your agent [the installation instructions](https://getandantino.com/llms.txt) or [configure MCP over stdio](docs/mcp.md). The local bridge reads one approved index. The published 0.2.1 Preview offers `status` and `search`; current Linux source builds also offer `read_passages`.

| Tool | Example input | Result | Availability |
| --- | --- | --- | --- |
| `status` | `{}` | Indexed chunk count and read-only search mode | Preview and source builds |
| `search` | `{"query":"Nectarine","limit":3}` | Matching excerpts and source paths | Preview and source builds |
| `read_passages` | `{"source":"example.md","chunk_idx":0,"radius":1}` | Up to five indexed passages with individual citations | Current Linux source builds |

[Bounded passage context](docs/mcp.md#read-neighboring-indexed-passages) reuses
existing indexed text without a model call. Check the connected server's
`tools/list`; the published Preview download is unchanged.

Start with fictional PDFs. A connected client may forward excerpts to its provider. Approve the folder and where its contents may go before using personal files.

## Explore the source

The source version is **0.3.0**. The published Mac download is **0.2.1 Preview**. Earlier **0.2.0 Preview** assets keep their original files.

[SwiftUI app](Andantino/Sources) · [Python engine](engine) · [MCP bridge](engine/andantino_bridge.py) · [Build guide](docs/build.md)

The [MIT license](LICENSE) covers the original code. The [notice](NOTICE.md) explains the separate terms for branding and third-party components. The [release](https://github.com/sipyourdrink-ltd/andantino-community/releases/tag/v0.2.1) includes checksums, source code and third-party notices.
