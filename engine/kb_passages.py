"""Narrow indexed passage reads to one source without opening original files."""

from pathlib import Path, PurePosixPath

MAX_SOURCE_CHARS = 1024
MAX_CHUNK_INDEX = 2**31 - 1
MAX_CONTEXT_PASSAGES = 5


def _relative_source(source: str) -> PurePosixPath:
    if (not isinstance(source, str) or not 1 <= len(source) <= MAX_SOURCE_CHARS
            or not source.strip() or "\\" in source
            or any(ord(char) < 32 or ord(char) == 127 for char in source)):
        raise ValueError("Use a relative source path returned by search")
    relative = PurePosixPath(source)
    if (relative.is_absolute() or not relative.parts or ".." in relative.parts
            or relative.as_posix() != source):
        raise ValueError("Use a relative source path returned by search")
    return relative


def context_window(chunk_idx: int, radius: int = 1) -> tuple[int, int]:
    """Bound an exact indexed citation to at most five adjacent chunk numbers."""
    if type(chunk_idx) is not int or not 0 <= chunk_idx <= MAX_CHUNK_INDEX:
        raise ValueError("chunk_idx must be an integer from 0 to 2147483647")
    if type(radius) is not int or not 0 <= radius <= 2:
        raise ValueError("radius must be an integer from 0 to 2")
    return max(0, chunk_idx - radius), min(MAX_CHUNK_INDEX, chunk_idx + radius)


def validate_context_arguments(arguments: dict) -> None:
    if arguments.keys() - {"source", "chunk_idx", "radius"}:
        raise ValueError("read_passages accepts only source, chunk_idx and radius")
    _relative_source(arguments.get("source"))
    context_window(arguments.get("chunk_idx"), arguments.get("radius", 1))


def source_filter(library: Path | None, approved_where: str | None, source: str) -> str:
    """Return a strictly narrower filter for an MCP-relative citation path.

    A book-level search keeps one passage per source. When that passage points
    to the right book but does not answer the question, a follow-up can search
    this source with ``per_chunk=True``. Keep the caller's approved-library
    filter intact: a source argument must never admit a held or changed book.

    This only builds a filter over the existing index. It neither opens nor
    resolves the path supplied by the client, and accepts no SQL from it.
    """
    if (library is None or not library.is_absolute()
            or ".." in library.parts
            or not isinstance(approved_where, str) or not approved_where.strip()):
        raise ValueError("Indexed passage reads require an approved library")
    relative = _relative_source(source)
    path = (library / Path(*relative.parts)).as_posix()
    return "(" + approved_where + ") AND path = '" + path.replace("'", "''") + "'"
