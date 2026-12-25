# Hybrid search and incremental library updates on Linux

The [Linux service](linux.md) can combine its full-text results with document vectors. Documents are embedded in a separate, bounded job. In the default `auto` search mode, an eligible hybrid index uses a local CPU model to embed the query; the sandboxed reader receives a validated vector and has no network access. An explicit `mode: "fts"` search reads text without requesting query embeddings.

## Fixed model contract

Use `qwen3-embedding:0.6b`, Ollama `0.40.26`, 1,024 dimensions, L2 normalization, and an explicitly verified GGUF SHA-256 on both machines. The model name alone is insufficient. The query has the instruction prefix in `engine/andantino_hybrid.py`; document inputs use the exact prepared chunk text. Truncation is disabled and the context is 8,192 tokens. CPU inference uses a runtime batch size of 128 to bound memory.

The supplied sidecar image is pinned by its multi-platform manifest digest. Populate its models directory beforehand using the same Ollama release, verify the actual GGUF file with SHA-256, then mount the directory read-only. The serving sidecar has an internal Docker network, no published port, one loaded model, a 2 GiB memory limit and 1.5 CPUs. It unloads the model after 120 idle seconds. Status requests do not load it.

## Prepare an immutable generation

Keep three separate artifacts: the resumable raw FTS generation, a prepared FTS candidate, and the final hybrid candidate. Mount the approved books at the same `/books` path for every stage. Keep the previous served generation intact until the replacement passes its checks.

1. Clone the previous raw FTS directory using a real copy, reflink, or filesystem snapshot. Preserve `.fts-ingest.sqlite3` and Lance data. Do not hard-link SQLite files. On the first run, start with an empty directory.
2. Run `engine/kb_ingest_fts.py` against the current explicit selection. Unchanged source hashes and row counts reuse completed extraction. Recheck skipped and truncated files; a partial or empty extraction is a review condition.
3. Stage document preparation. The command below expects `/data/index` to be the completed raw generation and `/output` to be a writable parent directory. The destination must be a fresh child, not the bind mount itself.

```sh
python -IB engine/kb_prepare_fts.py \
  --index /data/index --destination /output/prepared
```

Preparation reads bounded EPUB metadata, verifies it against the approved source hash, replaces the filename-derived root heading with a usable book title, and removes recognized, balanced standalone Pandoc div wrappers outside code blocks. Ambiguous titles and sections stay unchanged. The table retains `source_text` and `source_heading_path` for comparison, together with the original source hash, chunk number and starting line. `preparation.json` records the preparation version and aggregate counts. Source files and the raw generation remain untouched.

## Resume embeddings and reuse unchanged text

Mount the prepared generation at `/data/index` consistently for both the writer and final publisher. Keep the journal outside the index and source directories, in a private directory with mode `0700`; its file is `0600`.

The API shape below is pseudocode: supply the verified digest and your approved inference worker. An empty pending set performs no inference.

```python
from pathlib import Path
from andantino_hybrid import contract
from kb_vector_journal import VectorJournal

spec = contract(verified_gguf_sha256, "0.40.26")
with VectorJournal(Path("/data/index"), Path("/state/vectors.sqlite3"), spec) as journal:
    # Optional: a completed journal from the previous generation.
    reused = journal.seed_completed(Path("/state/previous-vectors.sqlite3"))
    while batch := journal.pending_batch(32):
        returned_rows = approved_worker(batch)
        # Validate the returned rows, then commit immediately on the index host.
        journal.commit_batch([row["id"] for row in batch], returned_rows)
```

The new journal is tied to one exact approved snapshot. Seeding requires a completed private version-2 journal with the identical embedding contract. Reuse matches the SHA-256 of the exact UTF-8 input text, independently of book path or position. Changed preparation or titles therefore cause only affected inputs to be embedded again. Old vectors never supply old citations: each output row keeps the newly approved source metadata.

Process a single outstanding batch per journal. Commit responses may arrive in a different row order, but must contain each expected opaque ID exactly once, with a finite unit vector of the correct dimension. Identical replay is safe. Conflicting replay, a changed snapshot, wrong model, or incomplete vector coverage fails closed. Do not print batch text or vectors, include them in job arguments or results, or persist them on a remote inference service.

For a representative first-run measurement, `pending_sample_batch(32)` selects from 1,000 fixed midpoint-stratified corpus rows. `sample_counts()` reports completion of that same set across restarts. After the benchmark, `completed_sample(200, sample_size=1000)` supplies private full inputs and vectors for comparison with the CPU model. These APIs return private data to the calling process; never put their result in logs. Measure total elapsed time, token counts, startup and transport overhead before forecasting the remaining run. Keep an explicit cumulative cost ledger and a server-enforced runtime ceiling.

## Publish and serve

The publisher requires a vector for every approved row. It streams a new table, preserves original and prepared source fields, builds its text index, writes the exact model stamp and readiness marker, then renames the completed candidate atomically.

```sh
python -IB engine/kb_attach_vectors.py \
  --index /data/index --cache /state/vectors.sqlite3 \
  --destination /output/hybrid \
  --gguf-sha256 "$VERIFIED_GGUF_SHA256" --ollama-version 0.40.26
```

Add the verified model directory and digest to the private Compose environment file:

```text
ANDANTINO_MODELS=/absolute/path/to/ollama-models
ANDANTINO_GGUF_SHA256=the_verified_64_character_lowercase_digest
```

Point `ANDANTINO_INDEX` to the verified hybrid generation and recreate the readers. For the bearer endpoint:

```sh
docker compose --env-file "$ANDANTINO_HOME/server.env" \
  -f compose.yaml -f compose.hybrid.yaml up -d mcp ollama
```

For both the bearer and separately authenticated Access endpoints:

```sh
docker compose --env-file "$ANDANTINO_HOME/server.env" \
  -f compose.yaml -f compose.cloudflare.yaml \
  -f compose.hybrid.yaml -f compose.cloudflare-hybrid.yaml \
  --profile cloudflare up -d mcp mcp-access ollama cloudflared
```

Run `config --quiet` with the same files before applying a deployment. Verify both authenticated clients, unauthenticated rejection, actual per-search mode, known supporting chapters and an unanswerable question. Check that the model unloads after inactivity and the service recovers after a container restart. Retain the old generation for rollback; point the environment file back to it and recreate the readers if acceptance fails.

`status` reports whether the index is eligible for hybrid search. Every `search` reports the mode that actually ran. In `auto` mode, missing query embeddings or invalid dense candidates produce full-text results with an explicit fallback reason. A hybrid label requires a usable dense leg. A cold CPU query may take longer than a word search.

An agent can request `mode: "fts"` for specific terms or a follow-up within a returned source. This skips Ollama requests for the query, including embedding and model-identity calls, even on a configured hybrid server. It also works with a client-supplied `alternate_query` and an approved `source` restriction. Successful explicit text searches report `mode: "fts"` and omit embedding fallback diagnostics. Omitted `mode` and `mode: "auto"` retain the existing behavior. See [Search without query embeddings](mcp.md#search-without-query-embeddings) for a complete request, and check `tools/list` before sending new fields; the published 0.2.1 Preview retains its older interface.

Selecting `fts` changes neither the stored document vectors nor the model contract. It does not unload a model already used by another request. Index reads still consume resources, so measure latency, memory pressure and the behavior of other services sharing the target host. This mode alone does not prove DNS stability or retrieval accuracy.

## A repeatable refresh

Keep selection, model pins, generation paths, the last completed journal and cost receipts in the private operator configuration. A refresh should run the same stages: inventory → clone raw generation → extract changed sources → prepare → seed exact inputs → forecast missing work → bounded embedding batches → verify → publish → recreate readers → smoke checks. A no-change run should perform no paid inference. A failed run resumes its pending work while the previous generation stays available.

The synthetic integration tests exercise two generations, including title changes, unchanged-input reuse, scope preservation and final vector attachment. Real corpus quality and capacity still need the operator's measured acceptance set.
