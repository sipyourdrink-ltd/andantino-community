# Install Andantino 0.2.0 Preview on Mac

**Apple Silicon · macOS 15 or later · 2.36 GB.** Both local search models are included. You do not need Ollama, a separate model download or a cloud account to search.

**Preview signing warning.** The app is signed locally (ad hoc), without Developer ID or Apple notarization. macOS rejected the staged app in Gatekeeper assessment and may block launch. A clean Mac launch has not been verified. Leave macOS security protections enabled. Stop if macOS reports damage, tampering or malware.

## Download and verify both parts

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

## Find your first quote

Open **Folders…** → **Add Folder** and select a new folder containing two fictional text PDFs. Put the sentence “The Nectarine survey will begin at sunrise on Thursday at the western lake.” on page 2 of one PDF. Wait for indexing to finish. Search for `Nectarine`, then choose **Preview Source** and compare the quote with page 2.

If the result is empty, confirm that you selected the right folder and that you can select and copy the text from the PDF. Apply OCR to scans before indexing them again.

[Connect an AI agent](mcp.md) · [Release and checksums](https://github.com/sipyourdrink-ltd/andantino-community/releases/tag/v0.2.0-preview.5)
