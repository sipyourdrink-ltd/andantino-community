# Build the offline OCR resources

This guide is for developers building the next app from source. The published 0.2.0 (5) Preview still needs a text layer. Start with the unsigned [Xcode build](build.md). Work on a disposable build product. Replacing files in a distributed app invalidates its signature.

## Runtime and helper

Keep `AndantinoOCR` in `Contents/Helpers`. Xcode builds it from [OCR/main.swift](../OCR/main.swift). Keep the Python engine and its dependencies in the app's offline runtime.

The Apple Silicon runtime uses CPython 3.11 and [tesserocr 2.13.0](https://pypi.org/project/tesserocr/2.13.0/#files). The wheel for macOS 15 and later is `tesserocr-2.13.0-cp311-cp311-macosx_15_0_arm64.whl`. Verify its SHA-256 before staging it in the runtime.

```text
5797688461510cf3546ffa08cfc61eebf8370f6b9b1c2b2aa8d57f58a0a1bf55
```

Install the wheel into the runtime's site-packages with the rest of [requirements-app.txt](../engine/requirements-app.txt). Keep the full package, including the extension, the hidden `tesserocr/.dylibs` directory and the `tesserocr-2.13.0.dist-info` directory. The extension uses loader-relative paths. Its native dependencies include Tesseract 5.5.4, Leptonica, JPEG, PNG, TIFF, WebP, WebP mux, SharpYUV, LZMA and Zstandard. Check the extension and every library with `otool -L`. All non-system dependencies must resolve inside the bundle. The installed app needs neither Homebrew nor a separate Tesseract executable.

## Language files

The [staging tool](../tools/prepare_ocr.py) uses only the Python standard library. It pins [tessdata_fast revision 87416418657359cb625c412a48b6e1d6d41c29bd](https://github.com/tesseract-ocr/tessdata_fast/tree/87416418657359cb625c412a48b6e1d6d41c29bd). It verifies the size and SHA-256 of each file before publishing the complete directory at `Contents/Resources/tessdata`.

For a fully offline build, put `eng.traineddata`, `rus.traineddata`, `heb.traineddata` and the upstream `LICENSE` from that revision in a local directory. From the repository root, run

```sh
APP="$PWD/.build/Build/Products/Release/Andantino.app"
python3 -I -B tools/prepare_ocr.py --app "$APP" --source /path/to/verified/tessdata_fast
```

For a connected build, the following command explicitly allows fetching those four files from the pinned revision.

```sh
python3 -I -B tools/prepare_ocr.py --app "$APP" --download
```

Choose one route. Running the tool again verifies the existing set. A mismatch stops the build. Rebuild in a clean directory. Keep the tool out of runtime startup and indexing. No language downloads occur during indexing.

## Before distribution

1. Preserve the language license and the wheel's `dist-info/licenses/LICENSE`. Include applicable licenses, copyrights and upstream notices for every bundled component and its native dependencies in the app's third-party notices. The wheel's own license covers the binding. Check each bundled library separately.
2. Sign the nested libraries, extension and OCR helper before signing the enclosing app. Verify the sealed bundle, notarization and normal macOS launch independently.
3. Test on an offline Apple Silicon Mac without Homebrew. Confirm the runtime loads its own extension and finds all three language files. Use fictional English, Russian and Hebrew scans, a PDF with both text and scanned pages, and a blank page. Check the source page of each result. Also test with a missing language file in a disposable unsigned build. Failures must be visible and must never cause a network download.

## How the next version handles scans

The normal PDF reader gets the text first. Only pages with no readable text go to OCR. A caption or header can make a page count as text even if the rest is a scan. Existing limits apply. The library tier examines only the first two pages. Encrypted documents are skipped. The original file stays unchanged.

Apple Vision runs on the Mac. Its fast recognizer can misread another alphabet as Latin, so the engine checks a local Tesseract result even when Vision returns text. It prefers Tesseract for Russian and Hebrew characters and uses it when Vision returns nothing. This heuristic can miss short or difficult text. Neither engine needs a cloud service or an Ollama model.

The index keeps the original file digest and separates OCR pages. Search and MCP return a one-based `ocr_page` for those excerpts. Use the PDF preview to check the suggested page. A recognized quote is not a verified match. Re-scan the folder after upgrading to index previously skipped pages.

## Reproduce the checks

Run from the source root with the Python dependencies installed. For the smoke test use an unsigned disposable Xcode product staged as above. Supply the same Python that includes tesserocr. The smoke test generates ten temporary PDFs and restricts the engine to system tools. It checks English, Hebrew, Russian, multiple scripts on a page, rotated text, ordinary PDF text, a mixed PDF and a blank page.

```sh
python3 -IB -m unittest discover -s tests -v
mkdir -p "$APP/Contents/Resources/engine"
cp engine/*.py "$APP/Contents/Resources/engine/"
python3 -IB tests/smoke_ocr.py --app "$APP"
swiftc -swift-version 6 Andantino/Sources/Models.swift Andantino/Sources/SourcePDFView.swift tests/OCRModel/main.swift -o .build/check-ocr-model
.build/check-ocr-model
```

The index tests use synthetic vectors. They exercise the local full-text index and metadata migration without loading the embedding model.
