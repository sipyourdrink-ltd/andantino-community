# Install Andantino 0.2.0 Preview on Mac

**Apple Silicon · macOS 15 or later · 2.37 GB.** Both local search models are included. You do not need Ollama, a separate model download or a cloud account to search.

**Preview signing warning.** The app is signed locally (ad hoc), without Developer ID or Apple notarization. macOS rejected the staged app in Gatekeeper assessment and may block launch. A clean Mac launch has not been verified. Leave macOS security protections enabled. Stop if macOS reports damage, tampering or malware.

## One command in Terminal

Leave **12 GiB** free. [Inspect install.sh](https://github.com/sipyourdrink-ltd/andantino-community/blob/v0.2.0-preview.6/install.sh). Copy the line below into Terminal on your Mac. It opens the [download](https://getandantino.com/Andantino-Preview-6.sh) in your browser if `~/Downloads/Andantino-Preview-6.sh` is missing. If asked, save it there within 90 seconds. The command checks the file against the published SHA-256 before running it.

```sh
cd "$HOME/Downloads" && ( [ -e Andantino-Preview-6.sh ] || /usr/bin/open https://getandantino.com/Andantino-Preview-6.sh || exit 1; for n in {1..90}; do [ -s Andantino-Preview-6.sh ] && break; /bin/sleep 1; done; [ -f Andantino-Preview-6.sh ] && [ ! -L Andantino-Preview-6.sh ] || { echo "Check Downloads for Andantino-Preview-6.sh"; exit 1; }; printf '%s  %s\n' 94a63b62a3e2904ed39fbea507f6efcde405491f60e0ec4d2824d8905984f55d Andantino-Preview-6.sh | /usr/bin/shasum -a 256 -c - && /bin/bash ./Andantino-Preview-6.sh )
```

The versioned filename keeps the earlier installer separate. If you already saved the script from [Quick Install](https://getandantino.com/#quick-install), the same command verifies your copy. If verification fails, stop. Leave any existing file alone and use the manual instructions below in a new folder.

Confirm the download. The helper checks both parts, joins them in `~/Downloads/Andantino-R6-OCR`, checks the DMG and offers to open it. Drag Andantino to Applications yourself. Stop if macOS blocks the app. The helper never launches it or changes MCP settings.

- After an interrupted transfer, rerun the same saved script. Keep both partial files in place.
- A crash can leave a download lock. If the lock persists, use the manual steps in a fresh folder.
- The helper copies the browser quarantine marker from the saved script to the assembled image. If the marker is absent, unrecognized or different, stop and use the manual steps. Avoid re-downloading the helper during a transfer.
- If Andantino already exists in either standard Applications folder, the helper stops. Do not replace an existing copy.

## Download and verify both parts manually

1. Use your browser to download **both** [part01](https://github.com/sipyourdrink-ltd/andantino-community/releases/download/v0.2.0-preview.6/Andantino-0.2.0-6-OCR-Offline-ULMO.dmg.part01) and [part02](https://github.com/sipyourdrink-ltd/andantino-community/releases/download/v0.2.0-preview.6/Andantino-0.2.0-6-OCR-Offline-ULMO.dmg.part02) into the same folder. Keep the original filenames. Allow at least 12 GiB of free space for the parts, assembled image and app, plus space for your index.
2. In Terminal, change to that folder and run this block. It checks both parts, joins them, verifies the image and preserves the browser quarantine marker. Stop if any step fails.

```sh
printf '%s  %s\n' \
  c00c197126a3c0961b5edfaaf4f199179e1941cbcc7ff75140e9af6488cd3878 Andantino-0.2.0-6-OCR-Offline-ULMO.dmg.part01 \
  424f174586ea706b702194ebd480897857937eee9a89767870b711bfb1940076 Andantino-0.2.0-6-OCR-Offline-ULMO.dmg.part02 | /usr/bin/shasum -a 256 -c - &&
(
  set -C
  /bin/cat Andantino-0.2.0-6-OCR-Offline-ULMO.dmg.part01 Andantino-0.2.0-6-OCR-Offline-ULMO.dmg.part02 > Andantino-0.2.0-6-OCR-Offline-ULMO.dmg
) &&
printf '%s  %s\n' 4c9829f1b643ad27f2cae56081d5cfad6cfbbdc5b097529aaa79d2caaf7190df Andantino-0.2.0-6-OCR-Offline-ULMO.dmg | /usr/bin/shasum -a 256 -c - &&
marker=$(/usr/bin/xattr -px com.apple.quarantine Andantino-0.2.0-6-OCR-Offline-ULMO.dmg.part01) &&
test -n "$marker" &&
/usr/bin/xattr -wx com.apple.quarantine "$marker" Andantino-0.2.0-6-OCR-Offline-ULMO.dmg
```

3. Open the assembled DMG in Finder and drag Andantino to the Applications shortcut. Try a folder with two fictional PDFs first. Preview (6) recognizes printed scans locally. Check the original before relying on a match.

**DMG SHA-256** `4c9829f1b643ad27f2cae56081d5cfad6cfbbdc5b097529aaa79d2caaf7190df`

## What can I search?

Preview (6) retrieved a matching passage from each of these file types in a small test library.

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

If the result is empty, check the selected folder and rescan. For a clear printed scan, try a distinctive word. On the test Mac, Preview (6) found the expected page for English, Russian and Hebrew scans and for pages 2–4 in a mixed PDF. A blank scan was skipped. Handwriting and noisy scans may fail.

[Connect an AI agent](mcp.md) · [Release and checksums](https://github.com/sipyourdrink-ltd/andantino-community/releases/tag/v0.2.0-preview.6)
