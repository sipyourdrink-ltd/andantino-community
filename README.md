# Andantino 0.2.0 Preview (5)

Andantino searches a folder selected on your Mac. The offline app uses a bundled Python engine, local embedding and reranking models, and PDFKit for text PDFs. Image-only pages require OCR before indexing. In the app, add a folder and wait for the document count. Search for a phrase from a document, then choose Preview Source to inspect the page.

## Build the client

Open Andantino.xcodeproj with Xcode and select the Andantino target. The deployment target is macOS 15 on Apple Silicon. To regenerate the project, run XcodeGen with project.yml. From this folder, compile the client with

```sh
xcodebuild -project Andantino.xcodeproj -scheme Andantino -configuration Release -derivedDataPath .build CODE_SIGNING_ALLOWED=NO build
```

This source snapshot includes the Swift client, local search engine, translation helper and read-only MCP bridge. It excludes the private project history, branding artwork, model weights, Python distribution and generated binaries. The standalone client build needs engine resources to search. It will not reproduce the complete signed bundle by itself. Use the matching Preview for the offline payload. Replacing bundle resources invalidates its signature.

## Offline resources

The engine scripts live in Contents/Resources/engine. Runtime dependencies are listed in engine/requirements-app.txt. The packaged runtime uses CPython 3.11 on arm64. The optional translation helper requires the macOS 26 Translation framework and an installed language pair.

The distributed model revisions are [BAAI/bge-m3](https://huggingface.co/BAAI/bge-m3/tree/5617a9f61b028005a4858fdac845db406aefb181) and [BAAI/bge-reranker-v2-m3](https://huggingface.co/BAAI/bge-reranker-v2-m3/tree/953dc6f6f85a1b2dbfca4c34a2796e7dde08d41e). No user documents are needed to obtain them.

## Use an existing test index

Create a separate synthetic library with two PDFs. Put a unique phrase on the second page of one. Confirm the selected index contains only documents the client may read. The bridge can return excerpts to the connected agent. Do not connect a private library to a cloud client without explicit consent.

Set INDEX to the absolute path of the existing local index containing lance/chunks.lance. For a Preview installed in Applications, use

```sh
RES="/Applications/Andantino.app/Contents/Resources"
PY="$RES/runtime/python/cpython-3.11.15-macos-aarch64-none/bin/python3.11"
BRIDGE="$RES/engine/andantino_bridge.py"
"$PY" -IB "$BRIDGE" --index "${INDEX:?Set INDEX first}" status
"$PY" -IB "$BRIDGE" --index "$INDEX" search "Nectarine"
"$PY" -IB "$BRIDGE" --index "$INDEX" stdio
```

For an MCP client use the full Python path as the command and supply each argument separately. Use the absolute bridge path, then --index, the approved index path and stdio after -IB. This bridge offers status and full-text search. It cannot create or change an index. Verify the returned quote and page against the original synthetic PDF.

## License

The original code is licensed under MIT. See LICENSE and NOTICE.md. Artwork is distributed only in the application. The Preview uses a local ad hoc signature and has no Apple notarization.
