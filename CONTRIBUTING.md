# Contributing to Andantino

Keep a contribution focused on one reproducible improvement. Check the existing issues and pull requests, and coordinate overlapping work with their author.

## Start with the current source and limits

Read the [README](README.md), [build guide](docs/build.md) and [versioning notes](docs/versioning.md). The source revision and published download can differ. The current Mac target is **Apple Silicon, macOS 15 or later**. The optional translation helper requires macOS 26 and an installed language pair.

The **0.2.1 download remains a Preview**: it has an ad hoc signature, no Developer ID or Apple notarization, and a clean Mac launch is unconfirmed. Keep macOS protections enabled. A source build alone does not reproduce the complete packaged runtime, models or OCR resources; follow the existing build guide for those boundaries.

## Use fictional documents

Start a reproduction with the [fictional sample PDFs](docs/examples) or [fictional OCR scans](docs/scans). Include the query, expected passage/page and actual result. Explain whether the problem concerns indexing, search, OCR, source preview, installation or the MCP bridge.

Public reports and screenshots must omit personal documents, names, absolute home paths, indexes, credentials and unedited logs. A connected AI client may forward excerpts to its provider; approve both the folder and destination before connecting it. See [local data](docs/local-data.md), the [MCP guide](docs/mcp.md) and [private reporting guidance](SECURITY.md).

## Check the part you changed

The existing [CI workflow](.github/workflows/ci.yml) is the source for the required checks. Its lightweight syntax checks are:

```sh
python3 -I -m compileall -q engine tests tools
bash -n install.sh
```

For Python engine or index changes, follow the workflow's **Engine and search index** job, including the dependency versions in [requirements-app.txt](engine/requirements-app.txt). That job requires a nonempty test suite with no skipped tests. Syntax checks alone do not establish engine behavior.

For native changes, use the current Xcode command in the [build guide](docs/build.md) and the workflow's **Swift app and offline runtime dependencies** job on Apple Silicon. Build the app and engine from the same revision. Report the macOS/Xcode versions and checks actually run; distinguish a build or CI result from a clean-machine launch or a complete packaged runtime.

For a documentation change, check relative links and run `git diff --check`. In the pull request, state the user-visible change, source revision, relevant platform, verification results and any unverified step. Use fictional material for before/after examples.

## Review, distribution and rights

Keep the pull request small and respond to review about the change itself. Releases, tags, signed downloads and deployment changes require maintainer approval; passing a pull request's checks does not authorize a release.

Follow the [MIT license](LICENSE) and preserve [NOTICE.md](NOTICE.md) and third-party attribution. Original code, studio branding, artwork, models and other dependencies have different rights. Contribute only material you can share under the applicable terms.
