# Install Andantino 0.2.0 Preview on Mac

**Apple Silicon · macOS 15 or later · 2.36 GB.** Both local search models are included. You do not need Ollama, a separate model download or a cloud account to search.

**Preview signing warning.** The app is signed locally (ad hoc), without Developer ID or Apple notarization. macOS rejected the staged app in Gatekeeper assessment and may block launch. A clean Mac launch has not been verified. Leave macOS security protections enabled. Stop if macOS reports damage, tampering or malware.

## One command in Terminal

Leave **12 GiB** free. [Inspect install.sh](https://github.com/sipyourdrink-ltd/andantino-community/blob/662748f2e8856f13a3727ef1c3560681cbc911cb/install.sh). Copy the line below into Terminal on your Mac. It opens the [download](https://getandantino.com/install.sh) in your browser if `~/Downloads/install.sh` is missing. If asked, save it there within 90 seconds. The command checks the file against the published SHA-256 before running it.

```sh
cd "$HOME/Downloads" && ( [ -e install.sh ] || /usr/bin/open https://getandantino.com/install.sh || exit 1; for n in {1..90}; do [ -s install.sh ] && break; /bin/sleep 1; done; [ -f install.sh ] && [ ! -L install.sh ] || { echo "Check Downloads for install.sh"; exit 1; }; printf '%s  %s\n' 2beb780a8ea6c30abbf87ad6a85f17a4d8cdffb8484bdcdf0bb877dbfd4629d4 install.sh | /usr/bin/shasum -a 256 -c - && /bin/bash ./install.sh )
```

If you already saved the script from [Quick Install](https://getandantino.com/#quick-install), the same command verifies your copy. If verification fails, stop. Leave any existing file alone and use the manual instructions below in a new folder.

Confirm the download. The helper checks both parts, joins them in `~/Downloads/Andantino-R5-Clean`, checks the DMG and offers to open it. Drag Andantino to Applications yourself. Stop if macOS blocks the app. The helper never launches it or changes MCP settings.

- After an interrupted transfer, rerun the same saved script. Keep both partial files in place.
- A crash can leave a download lock. If the lock persists, use the manual steps in a fresh folder.
- The helper copies the browser quarantine marker from the saved script to the assembled image. If the marker is absent, unrecognized or different, stop and use the manual steps. Avoid re-downloading the helper during a transfer.
- If Andantino already exists in either standard Applications folder, the helper stops. Do not replace an existing copy.

## Download and verify both parts manually

1. Use your browser to download **both** [part01](https://github.com/sipyourdrink-ltd/andantino-community/releases/download/v0.2.0-preview.5/Andantino-0.2.0-5-R5-Clean-Offline-ULMO.dmg.part01) and [part02](https://github.com/sipyourdrink-ltd/andantino-community/releases/download/v0.2.0-preview.5/Andantino-0.2.0-5-R5-Clean-Offline-ULMO.dmg.part02) into the same folder. Keep the original filenames. Allow at least 12 GB of free space for the parts, assembled image and app, plus space for your index.
2. In Terminal, change to that folder and run this block. It checks both parts, joins them, verifies the image and preserves the browser quarantine marker. Stop if any step fails.

```sh
printf '%s  %s\n' \
  0f9db1fca238bfa1a8c3a339c307565504a1349c9517a86d7bcf9ab829ce0206 Andantino-0.2.0-5-R5-Clean-Offline-ULMO.dmg.part01 \
  8d2f53bedd90c1d60922bcf260d17acd984c34592ace69197b01fab532aed88b Andantino-0.2.0-5-R5-Clean-Offline-ULMO.dmg.part02 | /usr/bin/shasum -a 256 -c - &&
(
  set -C
  /bin/cat Andantino-0.2.0-5-R5-Clean-Offline-ULMO.dmg.part01 Andantino-0.2.0-5-R5-Clean-Offline-ULMO.dmg.part02 > Andantino-0.2.0-5-R5-Clean-Offline-ULMO.dmg
) &&
printf '%s  %s\n' 7192600115e881c4975249cfc6c5c47eeacb8235bdd7f60d0c73d568ab0c809b Andantino-0.2.0-5-R5-Clean-Offline-ULMO.dmg | /usr/bin/shasum -a 256 -c - &&
marker=$(/usr/bin/xattr -px com.apple.quarantine Andantino-0.2.0-5-R5-Clean-Offline-ULMO.dmg.part01) &&
test -n "$marker" &&
/usr/bin/xattr -wx com.apple.quarantine "$marker" Andantino-0.2.0-5-R5-Clean-Offline-ULMO.dmg
```

3. Open the assembled DMG in Finder and drag Andantino to the Applications shortcut. Try a folder with two fictional PDFs first. Scans without selectable text need OCR.

**DMG SHA-256** `7192600115e881c4975249cfc6c5c47eeacb8235bdd7f60d0c73d568ab0c809b`

## What can I search?

The offline Preview retrieved a matching passage from each of these file types in a small test library.

| Documents | Tested extensions |
| --- | --- |
| PDFs with selectable text | `.pdf` |
| Word and rich text documents | `.docx`, `.doc`, `.rtf`, `.odt` |
| Web pages saved to disk | `.html`, `.htm` |
| Plain text and markup | `.txt`, `.md`, `.markdown`, `.rst`, `.org`, `.adoc` |

**Preview Source** uses PDFKit to locate the quote in a PDF. Other files use macOS Quick Look, so the available preview depends on your Mac. Finding a passage does not guarantee a page number.

- **Scans** need a text layer. Apply OCR first, then rescan the folder.
- **EPUB** needs an external converter. The test EPUB was skipped without Pandoc.
- **Pages** extraction depends on macOS and was not verified. Spreadsheet and slide formats such as XLSX and PPTX are outside this tested list.

The test used fictional documents on an Apple Silicon Mac. The mounted compressed DMG passed text extraction but exceeded the test timer during indexing. The full indexing and search test used the same app tree on a read-only uncompressed image. This was an engine test, separate from a clean Mac installation.

## Find your first quote

Save the [two fictional PDFs](examples) to a new folder. Open **Folders…** → **Add Folder** and select that folder. Wait for indexing to finish. Search for `Nectarine`, then choose **Preview Source** and compare the quote with page 2.

If the result is empty, confirm that you selected the right folder and that you can select and copy the text from the PDF. Apply OCR to scans before indexing them again.

[Connect an AI agent](mcp.md) · [Release and checksums](https://github.com/sipyourdrink-ltd/andantino-community/releases/tag/v0.2.0-preview.5)
