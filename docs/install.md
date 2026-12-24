# Install Andantino 0.2.1 Preview on Mac

**Apple Silicon · macOS 15 or later · 3.02 GB download · 12 GiB free space.** Both search models and offline OCR are included. Local search needs no Ollama, separate model download or cloud account.

> [!IMPORTANT]
> Gatekeeper rejected this ad hoc build in testing. It has no Developer ID or Apple notarization. A clean Mac launch is unconfirmed. Leave macOS protections enabled and stop on any security warning.

## One command in Terminal

This runs the [current installer](../install.sh) from `main`. It downloads the published **0.2.1 Preview**, including the current MCP bridge and offline runtime.

```sh
curl -fsSL https://raw.githubusercontent.com/sipyourdrink-ltd/andantino-community/main/install.sh | bash
```

Confirm with **y**. The installer verifies both parts and the assembled disk image in `~/Downloads/Andantino-0.2.1`. It marks the image and the copied app for macOS quarantine. It checks the app contents, signature and Gatekeeper assessment before installing. If macOS refuses the app, the installer stops and keeps the verified image.

- **Interrupted transfer?** Run the same command again. Leave partial files in place. If a checksum fails, stop and move the failed file aside before retrying.
- **Already installed?** The installer stops if either Applications folder contains Andantino. It never replaces an app, touches your index or changes MCP settings.
- **After a successful install**, open Andantino in Finder. It goes in `/Applications` when writable, otherwise in `~/Applications`. No administrator password is needed.

## Download both parts manually

1. Create a fresh folder with `mkdir -m 700 ~/Downloads/Andantino-0.2.1`. If it already exists, stop here and use the command above to resume.
2. Save the [current installer](https://raw.githubusercontent.com/sipyourdrink-ltd/andantino-community/main/install.sh) there as `install.sh`. Review it in a text editor. Save [part01](https://github.com/sipyourdrink-ltd/andantino-community/releases/download/v0.2.1/Andantino-0.2.1.dmg.part01) and [part02](https://github.com/sipyourdrink-ltd/andantino-community/releases/download/v0.2.1/Andantino-0.2.1.dmg.part02) there with their original names.
3. Run `/bin/bash ~/Downloads/Andantino-0.2.1/install.sh` in Terminal. The installer uses your local parts, checks all three SHA-256 values and applies the same macOS checks as above.

<details>
<summary>Published SHA-256 checksums</summary>

```text
22fe7b0a00e23e070a4daf5ac4585139862fff7de17f936cd4c678a6b23f8133 Andantino-0.2.1.dmg.part01
a8abe6d653ee2c8a6f659f27a6d04ddb15bf67a90dcb1cbdbfc369e0a9872ae7 Andantino-0.2.1.dmg.part02
965b1f12750e3c78fe1786057bdbe2c5a9d2e2946dc2ff3c2b9904258d599872 Andantino-0.2.1.dmg
```

The [installer at this release tag](https://github.com/sipyourdrink-ltd/andantino-community/blob/v0.2.1/install.sh) pins these exact files. Earlier **0.2.0 Preview** files remain unchanged in their original release.

</details>

## Checks for this Preview

The packaged 0.2.1 runtime passed 75 engine tests, ten synthetic OCR cases, offline embedding and reranker checks, and real MCP stdio sessions for the new and legacy protocols. The MCP fixture returned only the explicitly approved synthetic document and left the index unchanged. All 293 native binaries include arm64 and declare a minimum deployment target no higher than macOS 15.0. These runtime checks ran on macOS 27.2.1; execution on macOS 15 and a clean Mac GUI launch remain unverified. The strict bundle signature check passed; Gatekeeper rejected this ad hoc build.

## What can I search?

The earlier **0.2.0 Preview** retrieved a matching passage from each of these file types in a small test library. Those format and ranking results are historical.

| Documents | Tested extensions |
| --- | --- |
| Text PDFs and scanned pages | `.pdf` |
| Word and rich text documents | `.docx`, `.doc`, `.rtf`, `.odt` |
| Web pages saved to disk | `.html`, `.htm` |
| Plain text and markup | `.txt`, `.md`, `.markdown`, `.rst`, `.org`, `.adoc` |

**Preview Source** uses PDFKit to locate the quote in a PDF. Other files use macOS Quick Look, so the available preview depends on your Mac. Finding a passage does not guarantee a page number.

- **Scanned PDF pages** without readable text use Apple Vision and Tesseract locally. Rescan the folder after upgrading and check any recognized quote against the original page. A page with a readable header may be treated as text. See [OCR limits](ocr-build.md#how-this-preview-handles-scans).
- **EPUB** needs an external converter. The test EPUB was skipped without Pandoc.
- **Pages** extraction depends on macOS and was not verified. Spreadsheet and slide formats such as XLSX and PPTX are outside this tested list.

In the 0.2.0 Preview test with a 21-file library on an Apple Silicon Mac, 19 documents were indexed. The blank scan and the EPUB were skipped. The intended source ranked first in 17 of 18 single-word searches and all four follow-up phrases. When two documents contained Nectarine, the scan ranked second. Searching for Nectarine orchard invoice put the scan first. [Try the separate OCR samples](scans).

## Find your first quote

Save the [two fictional PDFs](examples) to a new folder. Open **Folders…** → **Add Folder** and select that folder. Wait for indexing to finish. Search for `Nectarine`, then choose **Preview Source** and compare the quote with page 2.

If the result is empty, check the selected folder and rescan. For a clear printed scan, try a distinctive word. In the 0.2.0 Preview test, the engine found the expected page for English, Russian and Hebrew scans and for pages 2–4 in a mixed PDF. A blank scan was skipped. Handwriting and noisy scans may fail.

[Connect an AI agent](mcp.md) · [Release and checksums](https://github.com/sipyourdrink-ltd/andantino-community/releases/tag/v0.2.1)

## Which languages can I search?

In **0.2.1 Preview**, check each step separately. A PDF with selectable text can use that text. A page made of pixels needs text recognition (OCR). Changing the menu language leaves both paths unchanged.

| Query | Text PDF | Scanned page (OCR) | Interface | Optional translation | Source preview |
| --- | --- | --- | --- | --- | --- |
| Simplified Chinese (zh-Hans) | Unverified | Unverified | No catalog | No default pair | Unverified |
| Traditional Chinese (zh-Hant-TW) | Unverified | Unverified | No catalog | No default pair | Unverified |
| Hindi (Devanagari) | Unverified | Unverified | No catalog | No default pair | Unverified |
| Mixed script with a Latin code | Unverified | Unverified | Independent | Unverified | Unverified |

**Unverified** means we lack a reviewed result for that step. **No catalog** means this build has no interface translation for that locale. Its interface resources are English, Russian and Hebrew. A mixed query uses the existing interface. **No default pair** means the app has no automatic translation route for that language. You can still try the original words.

Use the [two fictional text PDFs](examples/README.md) first. For a separate OCR check, put the [fictional scans](scans/README.md) in a different folder. The sample results from 0.2.0 apply only to those examples. See [how to check a page or handle missing language data](local-data.md#check-a-language-result) and the [review checklist](language-review.md).
