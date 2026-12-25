# Run Andantino on a Linux NAS or VPS

Start with a disposable document. The [Compose file](../compose.yaml) separates indexing from search.

- `index` builds a LanceDB full-text index from an explicit file list. It runs once with networking disabled. Only this job can write to the index.
- `mcp` serves authenticated HTTP requests at `/mcp`. Current source builds expose `status`, `search` and `read_passages`. The source and index mounts are read-only. A sandboxed worker reads the approved index without network access. [Bounded passage context](mcp.md#read-neighboring-indexed-passages) reuses the index without model calls.

The Compose configuration below defaults to full-text search and requires no embedding model. Optional hybrid HTTP search uses a separately prepared vector index and a matching local Ollama model. The sandboxed reader performs retrieval, and the HTTP process obtains the query embedding from Ollama. The [Mac app and stdio bridge](mcp.md) run independently.

**Privacy.** Indexing stores extracted text and paths on disk. Protect the index, backups and selection file like the originals. A connected client can retrieve excerpts repeatedly and may send them to its provider. Only select material you have permission to store and share.

## 1. Prepare the host

Use Linux on x86-64 or arm64, Docker Engine with Compose v2, and a shell with OpenSSL. Run the commands from the repository root as a non-root account with permission to run Docker. The image build needs network access. The reader requires Landlock ABI 3 or later and a container runtime that permits Landlock and seccomp. The image includes libseccomp. If confinement fails, the reader refuses to open the index.

Use a fresh directory outside the repository. Replace the example host with the exact Tailscale DNS name of the HTTPS server, including `:8443`. Omit the scheme, trailing dot and path.

```sh
export ANDANTINO_HOME="$HOME/.local/share/andantino"
umask 077
mkdir -p "$ANDANTINO_HOME/books" "$ANDANTINO_HOME/index" "$ANDANTINO_HOME/config"
(
  set -Ce
  openssl rand -hex 32 > "$ANDANTINO_HOME/mcp_token"
  cat > "$ANDANTINO_HOME/server.env" <<SETTINGS
ANDANTINO_UID=$(id -u)
ANDANTINO_GID=$(id -g)
ANDANTINO_BOOKS=$ANDANTINO_HOME/books
ANDANTINO_INDEX=$ANDANTINO_HOME/index
ANDANTINO_CONFIG=$ANDANTINO_HOME/config
ANDANTINO_TOKEN_FILE=$ANDANTINO_HOME/mcp_token
ANDANTINO_HOST=library.example-tailnet.ts.net:8443
ANDANTINO_PORT=8788
SETTINGS
)
```

The subshell refuses to overwrite existing files. In a new shell, set `ANDANTINO_HOME` again. Edit `server.env` if the host paths or IDs differ. Shell variables with the same names override values in [Compose's environment file](https://docs.docker.com/compose/how-tos/environment-variables/variable-interpolation/). Keep the token itself out of that file.

| Setting | Container location | Required access |
| --- | --- | --- |
| `ANDANTINO_BOOKS` | `/books` | Both jobs can traverse the source directory. The indexer reads selected files. |
| `ANDANTINO_INDEX` | `/data/index` | A dedicated directory, initially empty. The indexer writes here and the server reads here. |
| `ANDANTINO_CONFIG` | `/config` | The indexer reads `selected.json`. |
| `ANDANTINO_TOKEN_FILE` | `/run/secrets/mcp_token` | The server reads this [file-based secret](https://docs.docker.com/compose/how-tos/use-secrets/). Use 64 lowercase hex characters with an optional final newline and mode `0600`. |

Compose defaults to `10001:10001` if UID and GID are omitted. The example matches the account creating the files. On a NAS, account for ACLs and any user namespace mapping. Keep the secret outside the source, configuration and index directories. Use separate source and index directories. Keep the container paths fixed because the index records paths under `/books`.

## 2. Select a file and build the index

Create this example only in the fresh test directory.

```sh
printf '%s\n' '# Orchard' '' 'The quince trees near the gate flower in spring. The first harvest takes place in autumn.' \
  > "$ANDANTINO_HOME/books/example.md"
printf '%s\n' '["example.md"]' > "$ANDANTINO_HOME/config/selected.json"

docker compose --env-file "$ANDANTINO_HOME/server.env" config --quiet
docker compose --env-file "$ANDANTINO_HOME/server.env" build mcp
docker compose --env-file "$ANDANTINO_HOME/server.env" run --rm --no-deps index
```

Both jobs use the same image, `andantino:local` by default. Running the [profiled index job](https://docs.docker.com/compose/how-tos/profiles/) explicitly starts only the writer. Wait for it to finish. Expect `mode` to be `fts`, `ready` to be 1 and `chunks` to be positive. Check `skipped` and `truncated` even after a successful run. The private `fts-ingest-report.jsonl` in the index directory records paths and reasons.

For your own library, set `ANDANTINO_BOOKS` to the approved host directory and use a fresh index directory. Replace `selected.json` with a JSON array of individual files. Paths can be relative to `/books` or absolute inside that mount.

```json
["manuals/guide.pdf", "/books/notes/field-guide.epub"]
```

Avoid paths outside `/books`, parent traversal and directories. Symlinked files are skipped. Replacing the list changes which files the next completed scan makes searchable.

## 3. Check isolation and start the reader

Check the sandbox against the test index with the server's read-only mounts.

```sh
docker compose --env-file "$ANDANTINO_HOME/server.env" run --rm --no-deps mcp \
  engine/andantino_bridge.py --index /data/index status
```

Expect `read_only: true`, `mode: "fts"` and a positive chunk count. If it fails, check the kernel, container runtime, mount permissions and `library-readiness.json`. Keep sandbox enforcement enabled.

With optional hybrid search configured, `status` can report `mode: "hybrid"` when the index schema and model stamp match. Check the mode on each `search` result to see what ran. A query embedding failure or unavailable dense results triggers full-text search with a `fallback_reason`. Fallback hits carry BM25 scores. Hybrid results carry reciprocal rank fusion scores in `rrf`.

The embedding contract specifies an 8,192-token context. The CPU sidecar sets a runtime batch size of 128 to limit memory use.

See [hybrid search and incremental updates](linux-hybrid.md) for document preparation, exact-input vector reuse, representative benchmarking and the model sidecar configuration.

```sh
docker compose --env-file "$ANDANTINO_HOME/server.env" up -d mcp
docker compose --env-file "$ANDANTINO_HOME/server.env" ps
```

The application listens on port 8080 inside the container. Compose publishes it only on `127.0.0.1:8788` on the host. Leave this mapping on loopback. The default configuration requires the exact `ANDANTINO_HOST` header and a bearer token, and rejects requests with an Origin header. Native MCP clients can omit Origin.

- [Connect privately with Tailscale Serve and Claude Code](mcp-tailscale.md).
- [Configure a separate Cloudflare Access endpoint](mcp-cloudflare.md). Use its own hostname, port and authentication settings. Never route a public hostname to the bearer service.

## Refresh, resume or restart

Stop all readers, including the optional Access service if configured, before changing sources or reindexing. Keep the source stable while the job runs.

```sh
docker compose --env-file "$ANDANTINO_HOME/server.env" stop mcp
docker compose --env-file "$ANDANTINO_HOME/server.env" run --rm --no-deps index
```

An interrupted scan can leave the index unavailable. Rerun the same index command. The writer checks hashes and saved row counts to reuse completed files and publishes the readiness snapshot last. Review counts and repeat the sandbox status check before restarting.

```sh
docker compose --env-file "$ANDANTINO_HOME/server.env" up -d --force-recreate mcp
```

Use the same recreation command after rotating the secret or changing host settings. A simple restart can retain an old file mount. The server uses Docker's `unless-stopped` restart policy. Indexing is always a separate one-off operation. Removing a selection can leave old text in table versions or backups.

## Limits

These are configured ceilings. Actual storage and memory use depend on the files and host.

| Scope | Limit |
| --- | --- |
| Each container | 1.5 CPUs, 128 processes/threads, 128 MiB temporary filesystem, read-only root filesystem |
| Memory | 1 GiB per reader service, 2 GiB for the index job. The configured memory-plus-swap limit equals the memory limit. |
| Input | PDF up to 80 MiB with a text layer, EPUB up to 100 MiB and 500 MiB unpacked, text up to 4 MiB (`.txt`, `.md`, `.markdown`, `.rst`, `.org`, `.adoc`). No OCR. |
| Extraction | One converter at a time, 300 seconds and 16 MiB of converter output per PDF or EPUB. Up to 5,000 passages per file. |
| Approved scope | At most 1,500 searchable files and a 256 KiB filter. Long paths can lower the file count. |
| HTTP | 128 KiB request body, 8 concurrent handlers, one serialized worker per service. A worker call times out after 30 seconds. By default, the worker exits after 120 idle seconds and starts again on demand. |
| Search | Query of 1–500 nonblank characters. Default 5 hits, maximum 20. Up to 3,800 characters per HTTP passage. |

HTTP citations include a path relative to the approved folder, the last 512 characters of the heading path, starting line and chunk number. The line refers to extracted text. Check the original before citing a PDF page.

### Release reader memory between calls

For a memory-constrained host, add `--reader-idle-seconds 0` to the existing
`engine/andantino_http.py` command, preserving its other arguments. This waits
for the isolated reader to exit and removes its temporary directory before a
successful call returns. The next call starts a fresh reader, so it can take
longer. The flag accepts whole seconds from 0 to 120; the default remains 120.

Apply the setting to each configured reader service. Two services have separate
workers and locks: this setting releases retained reader memory between calls,
but it does not serialize requests across services or bound total host memory.
It does not change the embedding model, its keep-alive setting, the stored
vectors, authentication or the approved library. Measure memory, response time
and the host's other services after changing it; process cleanup alone does not
establish that a host resource problem is fixed.

[Indexer](../engine/kb_ingest_fts.py) · [HTTP transport](../engine/andantino_http.py) · [Linux confinement](../engine/andantino_sandbox.py)
