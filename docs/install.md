# Install Andantino 0.2.0 Preview on Mac

**Apple Silicon · macOS 15 or later · 2.37 GB download · 12 GiB free space.** Both search models and offline OCR are included. Local search needs no Ollama, separate model download or cloud account.

> [!IMPORTANT]
> Gatekeeper rejected this ad hoc build in testing. It has no Developer ID or Apple notarization. A clean Mac launch is unconfirmed. Leave macOS protections enabled and stop on any security warning.

## One command in Terminal

This runs the [current installer](../install.sh) from `main`. It downloads the published **0.2.0 Preview**. The **0.2.1** source on `main` has no published Mac download.

```sh
curl -fsSL https://raw.githubusercontent.com/sipyourdrink-ltd/andantino-community/main/install.sh | bash
```

Confirm with **y**. The installer verifies both parts and the assembled disk image in `~/Downloads/Andantino-R6-OCR`. It marks the image and the copied app for macOS quarantine. It checks the app contents, signature and Gatekeeper assessment before installing. If macOS refuses the app, the installer stops and keeps the verified image.

- **Interrupted transfer?** Run the same command again. Leave partial files in place. If a checksum fails, stop and move the failed file aside before retrying.
- **Already installed?** The installer stops if either Applications folder contains Andantino. It never replaces an app, touches your index or changes MCP settings.
- **After a successful install**, open Andantino in Finder. It goes in `/Applications` when writable, otherwise in `~/Applications`. No administrator password is needed.

## Download both parts manually

1. Create a fresh folder with `mkdir -m 700 ~/Downloads/Andantino-R6-OCR`. If it already exists, stop here and use the command above to resume.
2. Save the [current installer](https://raw.githubusercontent.com/sipyourdrink-ltd/andantino-community/main/install.sh) there as `install.sh`. Review it in a text editor. Save [part01](https://github.com/sipyourdrink-ltd/andantino-community/releases/download/v0.2.0-preview.6/Andantino-0.2.0-6-OCR-Offline-ULMO.dmg.part01) and [part02](https://github.com/sipyourdrink-ltd/andantino-community/releases/download/v0.2.0-preview.6/Andantino-0.2.0-6-OCR-Offline-ULMO.dmg.part02) there with their original names.
3. Run `/bin/bash ~/Downloads/Andantino-R6-OCR/install.sh` in Terminal. The installer uses your local parts, checks all three SHA-256 values and applies the same macOS checks as above.

<details>
<summary>Published SHA-256 checksums</summary>

```text
c00c197126a3c0961b5edfaaf4f199179e1941cbcc7ff75140e9af6488cd3878 Andantino-0.2.0-6-OCR-Offline-ULMO.dmg.part01
424f174586ea706b702194ebd480897857937eee9a89767870b711bfb1940076 Andantino-0.2.0-6-OCR-Offline-ULMO.dmg.part02
4c9829f1b643ad27f2cae56081d5cfad6cfbbdc5b097529aaa79d2caaf7190df Andantino-0.2.0-6-OCR-Offline-ULMO.dmg
```

The [original browser helper](https://github.com/sipyourdrink-ltd/andantino-community/blob/v0.2.0-preview.6/install.sh) remains available with the release. Its SHA-256 is `94a63b62a3e2904ed39fbea507f6efcde405491f60e0ec4d2824d8905984f55d`. The current installer has different contents.

</details>

## What can I search?

The Preview retrieved a matching passage from each of these file types in a small test library.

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

In a 21-file test library on an Apple Silicon Mac, 19 documents were indexed. The blank scan and the EPUB were skipped. The intended source ranked first in 17 of 18 single-word searches and all four follow-up phrases. When two documents contained Nectarine, the scan ranked second. Searching for Nectarine orchard invoice put the scan first. [Try the separate OCR samples](scans).

## Find your first quote

Save the [two fictional PDFs](examples) to a new folder. Open **Folders…** → **Add Folder** and select that folder. Wait for indexing to finish. Search for `Nectarine`, then choose **Preview Source** and compare the quote with page 2.

If the result is empty, check the selected folder and rescan. For a clear printed scan, try a distinctive word. On the test Mac, the Preview found the expected page for English, Russian and Hebrew scans and for pages 2–4 in a mixed PDF. A blank scan was skipped. Handwriting and noisy scans may fail.

[Connect an AI agent](mcp.md) · [Release and checksums](https://github.com/sipyourdrink-ltd/andantino-community/releases/tag/v0.2.0-preview.6)
