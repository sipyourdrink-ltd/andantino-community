# Build the offline OCR resources

Start with an unsigned, disposable [Xcode build](build.md). Replacing files in a distributed app invalidates its signature.

## Runtime and helper

Keep `AndantinoOCR` in `Contents/Helpers`. Xcode builds it from [OCR/main.swift](../OCR/main.swift). Keep the Python engine and its dependencies in the app's offline runtime.

**For new builds, use the locally rebuilt CPython 3.11 arm64 wheel below.** The [PyPI wheel](https://pypi.org/project/tesserocr/2.13.0/#files) documented for Preview 6 is `tesserocr-2.13.0-cp311-cp311-macosx_15_0_arm64.whl` (SHA-256 `5797688461510cf3546ffa08cfc61eebf8370f6b9b1c2b2aa8d57f58a0a1bf55`). Its tag says 15.0, but the extension's Mach-O deployment target is **15.8**. Keep it only as a source of native libraries. The version pin in [requirements-app.txt](../engine/requirements-app.txt) alone can select this upstream wheel.

## Rebuild tesserocr for macOS 15.0

The staging candidate is `tesserocr-2.13.0-1-cp311-cp311-macosx_15_0_arm64.whl` (SHA-256 `5e057f3f67cbf9b69a74a3a0082e3de2a42c42847eb47e8ed8f4d6a9db513bb0`). Two clean builds on one Apple Silicon Mac produced these bytes. All eleven native images passed the arm64, macOS 15.0 minimum and loader-relative dependency checks. The ten bundled libraries remain byte-identical to the pinned upstream wheel. The binding passed the ten synthetic PDF/OCR checks on macOS 27.2.1. **The complete app still needs testing on macOS 15.0.**

Use native arm64 CPython 3.11 with development headers and pip, Xcode with `xcrun` and TAPI, `uv` and `pkg-config`. The reference build used the portable CPython 3.11.15 from the verified Preview 6 runtime, Xcode 27.3 (27C47), Apple Clang and TAPI 21.0.0, macOS SDK 27.3, uv 0.11.3 and pkg-config 3.0.9. The previous SDK 27.2 candidate had SHA-256 `40801b479e567161f1cd8a710086a815c7fb4c0ba83b5cc8fed6c49147d1d0cd`; published Preview 6 assets remain unchanged. Different toolchains may change the digest. Work from a checkout with no whitespace or colons in its path.

From the repository root, create a new workspace. Only the `download` command fetches the ten [pinned inputs](../tools/tesserocr-inputs.tsv). For a disconnected build, copy the previously downloaded `inputs` directory with its `source` and `tools` subdirectories to `$OCR/inputs` instead of running that command.

```sh
set -eu
mkdir -p .build
OCR="$(mktemp -d "$PWD/.build/ocr.XXXXXXXX")"
python3.11 -IB tools/build_tesserocr.py download "$OCR/inputs"
```

Continue offline in the same shell. The [builder](../tools/build_tesserocr.py) rechecks every size and SHA-256. It compiles the binding from the source distribution with an explicit 15.0 target, matching Tesseract 5.5.4 and Leptonica 1.87.0 headers and loader-relative TAPI text stubs. It repacks the ten unchanged upstream libraries, licenses and notices with wheel build number 1 and a new `RECORD`.

```sh
python3.11 -IB tools/build_tesserocr.py build "$OCR/inputs" "$OCR/wheelhouse"
python3.11 -IB tools/build_tesserocr.py verify "$OCR/wheelhouse" > "$OCR/tesserocr.txt"
```

The wheelhouse must contain only the reviewed candidate. Verification checks its digest, tag and build number. It reads the Mach-O commands of the extension and every dylib, requiring thin arm64, a macOS minimum no later than 15.0 and a complete graph of loader-relative dependencies apart from system libraries. On a mismatch, stop and review the build independently before changing the pin.

## Stage the verified wheel

The generated requirement pins the reviewed hash. Install from that wheelhouse alone into a fresh staging directory. Keep the other runtime dependencies separate from this step.

```sh
SITE="$OCR/site-packages"
test ! -e "$SITE"
python3.11 -IB -m pip --isolated install --no-index --no-deps --no-cache-dir \
  --only-binary=:all: --require-hashes --no-compile --find-links="$OCR/wheelhouse" \
  --target "$SITE" -r "$OCR/tesserocr.txt"
python3.11 -IB tools/build_tesserocr.py verify "$OCR/wheelhouse" --installed "$SITE"
```

Copy both `tesserocr` and `tesserocr-2.13.0.dist-info` in full into the fresh runtime's site-packages. Preserve `tesserocr/.dylibs` and `tesserocr-2.13.0.dist-info/licenses/.wheel-licenses`. Exclude tesserocr from any separate dependency resolution. Repeat the last check with `--installed` pointing at the final unsigned site-packages directory. It compares all wheel files except the `RECORD` rewritten by pip. No separate Tesseract installation is needed on the user's Mac.

## Language files

The [staging tool](../tools/prepare_ocr.py) uses only the Python standard library. It pins [tessdata_fast revision 87416418657359cb625c412a48b6e1d6d41c29bd](https://github.com/tesseract-ocr/tessdata_fast/tree/87416418657359cb625c412a48b6e1d6d41c29bd). It verifies the size and SHA-256 of each file before publishing the complete directory at `Contents/Resources/tessdata`.

For a fully offline build, put `eng.traineddata`, `rus.traineddata`, `heb.traineddata` and the upstream `LICENSE` from that revision in a local directory. From the repository root, run

```sh
APP="$PWD/.build/Build/Products/Release/Andantino.app"
python3 -I -B tools/prepare_ocr.py --app "$APP" --source /path/to/verified/tessdata_fast
```

For a connected build, the following command explicitly allows fetching those four files from the pinned revision.

```sh
APP="$PWD/.build/Build/Products/Release/Andantino.app"
python3 -I -B tools/prepare_ocr.py --app "$APP" --download
```

Choose one route. Running the tool again verifies the existing set. A mismatch stops the build. Rebuild in a clean directory. Keep the tool out of runtime startup and indexing. No language downloads occur during indexing.

## Before distribution

1. Preserve the language license and the wheel's `dist-info/licenses/LICENSE`. Include applicable licenses, copyrights and upstream notices for every bundled component and its native dependencies in the app's third-party notices. The wheel's own license covers the binding. Check each bundled library separately.
2. Sign the nested libraries, extension and OCR helper before signing the enclosing app. Verify the sealed bundle, notarization and normal macOS launch independently.
3. Recheck the deployment targets and loader paths in the packaged runtime. Test offline on Apple Silicon with macOS 15.0 and a newer version, without Homebrew. Confirm the bundled Python loads its own extension and finds all three language files. Use fictional English, Russian and Hebrew scans, a PDF with both text and scanned pages, and a blank page. Check the source page of each result. Also test with a missing language file in a disposable unsigned build. Failures must be visible and must never cause a network download.

## How this Preview handles scans

The normal PDF reader gets the text first. Only pages with no readable text go to OCR. A caption or header can make a page count as text even if the rest is a scan. Existing limits apply. The library tier examines only the first two pages. Encrypted documents are skipped. The original file stays unchanged.

Apple Vision runs on the Mac. Its fast recognizer can misread another alphabet as Latin, so the engine checks a local Tesseract result even when Vision returns text. It prefers Tesseract for Russian and Hebrew characters and uses it when Vision returns nothing. This heuristic can miss short or difficult text. Neither engine needs a cloud service or an Ollama model.

The index keeps the original file digest and separates OCR pages. Search and MCP return a one-based `ocr_page` for those excerpts. Use the PDF preview to check the suggested page. A recognized quote is not a verified match. Re-scan the folder after upgrading to index previously skipped pages.

## Reproduce the checks

Run from the source root with the Python dependencies installed. For the smoke test use an unsigned disposable Xcode product staged as above. Supply the same Python that includes tesserocr. The smoke test generates ten temporary PDFs and restricts the engine to system tools. It checks English, Hebrew, Russian, multiple scripts on a page, rotated text, ordinary PDF text, a mixed PDF and a blank page.

```sh
python3 -IB -m unittest discover -s tests -v
mkdir -p "$APP/Contents/Resources/engine"
cp engine/*.py "$APP/Contents/Resources/engine/"
RUNTIME="$APP/Contents/Resources/runtime"
"$RUNTIME/$(cat "$RUNTIME/python-bin")" -IB tests/smoke_ocr.py --app "$APP"
swiftc -swift-version 6 Andantino/Sources/Models.swift Andantino/Sources/SourcePDFView.swift tests/OCRModel/main.swift -o .build/check-ocr-model
.build/check-ocr-model
```

The index tests use synthetic vectors. They exercise the local full-text index and metadata migration without loading the embedding model.
