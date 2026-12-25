"""Narrow indexed passage searches to one citation without reading source files."""

from pathlib import Path, PurePosixPath

MAX_SOURCE_CHARS = 1024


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
        raise ValueError("Source-focused search requires an approved library")
    if (not isinstance(source, str) or not 1 <= len(source) <= MAX_SOURCE_CHARS
            or not source.strip() or "\\" in source
            or any(ord(char) < 32 or ord(char) == 127 for char in source)):
        raise ValueError("Use a relative source path returned by search")
    relative = PurePosixPath(source)
    if (relative.is_absolute() or not relative.parts or ".." in relative.parts
            or relative.as_posix() != source):
        raise ValueError("Use a relative source path returned by search")
    path = (library / Path(*relative.parts)).as_posix()
    return "(" + approved_where + ") AND path = '" + path.replace("'", "''") + "'"
