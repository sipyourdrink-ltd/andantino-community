# Build Andantino from source

## macOS client

Open Andantino.xcodeproj with Xcode and select the Andantino target. The deployment target is macOS 15 on Apple Silicon. To regenerate the project, run XcodeGen with project.yml. From this folder, compile the client with

```sh
xcodebuild -project Andantino.xcodeproj -scheme Andantino -configuration Release -derivedDataPath .build CODE_SIGNING_ALLOWED=NO build
```

This source snapshot includes the Swift client, local search engine, translation helper and read-only MCP bridge. It excludes the private project history, branding artwork, model weights, Python distribution and generated binaries. The standalone client build needs engine resources to search. It will not reproduce the complete signed bundle by itself.

The [source version](versioning.md) can be newer than the download. The [published Preview](https://github.com/sipyourdrink-ltd/andantino-community/releases/tag/v0.2.0-preview.6) includes its own offline payload. Replacing bundle resources invalidates its signature.

Build the Swift client and Python engine from the same revision. The current
source uses a per-launch credential for the [local HTTP API](local-api.md).
The native app supplies it automatically; standalone engine launchers must use
the documented private stdin protocol.

## Offline resources

For a frozen build, `Contents/Resources/runtime/python-bin` contains one relative
path such as `python/cpython-3.11.15-macos-aarch64-none/bin/python3.11`. The patch
number can vary. Use real directories and regular files along this path, including
the manifest and executable. A malformed packaged runtime stops startup. Only a
build without the runtime directory uses the legacy development setup.

For this Preview, [prepare the offline OCR resources](ocr-build.md) before signing. The Xcode target embeds the native Apple Vision helper. The offline runtime also needs the Tesseract binding and English, Russian and Hebrew language files.

The engine scripts live in Contents/Resources/engine. Runtime dependencies are listed in [requirements-app.txt](../engine/requirements-app.txt). The packaged runtime uses CPython 3.11 on arm64. The optional translation helper requires the macOS 26 Translation framework and an installed language pair.

The distributed model revisions are [BAAI/bge-m3](https://huggingface.co/BAAI/bge-m3/tree/5617a9f61b028005a4858fdac845db406aefb181) and [BAAI/bge-reranker-v2-m3](https://huggingface.co/BAAI/bge-reranker-v2-m3/tree/953dc6f6f85a1b2dbfca4c34a2796e7dde08d41e). No user documents are needed to obtain them.

[Install the offline Preview](install.md) · [Connect an agent](mcp.md)
