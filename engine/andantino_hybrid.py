"""Shared contract for document and query embeddings. No model runtime imports."""

import json
import math
import re

MODEL = "qwen3-embedding:0.6b"
DIMENSIONS = 1024
NUM_CTX = 8192
QUERY_PREFIX = "Instruct: Given a search query, retrieve relevant passages that answer the query\nQuery: "


def contract(gguf_sha256, ollama_version):
    """The model blob digest is distinct from Ollama's tag manifest digest."""
    if not isinstance(gguf_sha256, str) or not re.fullmatch("[0-9a-f]{64}", gguf_sha256):
        raise ValueError("Pin the full lowercase GGUF SHA-256")
    if not isinstance(ollama_version, str) or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", ollama_version):
        raise ValueError("Pin the exact Ollama release, without a leading v")
    return {
        "version": 1, "model": MODEL, "gguf_sha256": gguf_sha256,
        "ollama_version": ollama_version, "dimensions": DIMENSIONS,
        "normalization": "l2", "query_prefix": QUERY_PREFIX, "document_prefix": "",
        "truncate": False, "num_ctx": NUM_CTX,
    }


def embed_request(texts, *, cpu=False):
    """Callers supply unmodified document chunks or one prefixed query."""
    return {
        "model": MODEL, "input": texts, "dimensions": DIMENSIONS,
        "truncate": False, "keep_alive": "120s",
        "options": {"num_ctx": NUM_CTX, **({"num_gpu": 0, "num_batch": 128} if cpu else {})},
    }


def validate_vector(vector):
    # Ollama /api/embed returns normalized vectors. Never repair an invalid row.
    if (not isinstance(vector, list) or len(vector) != DIMENSIONS
            or not all(type(x) in (int, float) and -1 <= x <= 1 for x in vector)
            or not math.isclose(math.hypot(*vector), 1, abs_tol=1e-4)):
        raise ValueError("Expected a finite, L2-normalized 1024-dimensional embedding")
    return vector


class QueryVector:
    """The isolated worker may use this one vector only for the matching query."""

    def __init__(self, query, vector):
        self.query = query
        self.vector = validate_vector(vector)

    def encode(self, texts, *, kind):
        if kind != "query" or texts != [self.query]:
            raise ValueError("Unexpected embedding request")
        return [self.vector]


def index_matches(index, table, expected):
    import pyarrow as pa

    stamp = index / "hybrid.json"
    try:
        if ("vector" not in table.schema.names
                or table.schema.field("vector").type != pa.list_(pa.float32(), DIMENSIONS)
                or stamp.is_symlink() or not stamp.is_file() or stamp.stat().st_size > 4096):
            return False
        data = json.loads(stamp.read_text(encoding="utf-8"), object_pairs_hook=_unique_members)
        # Keep booleans and numbers distinct when comparing JSON values.
        return json.dumps(data, sort_keys=True) == json.dumps(expected, sort_keys=True)
    except (OSError, ValueError, RecursionError):
        return False


def _unique_members(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError("Duplicate JSON member")
    return data


def verify_artifact(show, expected):
    """Check the local GGUF layer behind a tag. Reject adapters and remote models."""
    modelfile = show["modelfile"]
    sources = re.findall(r"^FROM[ \t]+(.+)$", modelfile, re.MULTILINE)
    if (show.get("remote_model") or show.get("remote_host")
            or show["details"]["format"] != "gguf"
            or len(sources) != 1
            or not sources[0].endswith("/blobs/sha256-" + expected["gguf_sha256"])
            or re.search(r"^(ADAPTER|DRAFT)\s", modelfile, re.MULTILINE)):
        raise ValueError("Unexpected Ollama model artifact")


def manifest_digest(response):
    """Use the same manifest before and after inference to detect a tag change."""
    entries = [model for model in response["models"] if model.get("name") == MODEL]
    if len(entries) != 1 or not re.fullmatch("[0-9a-f]{64}", entries[0]["digest"]):
        raise ValueError("Missing or ambiguous Ollama model")
    return entries[0]["digest"]
