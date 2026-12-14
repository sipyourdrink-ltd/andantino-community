"""Runtime guard for the local knowledge base. Import it FIRST.

Invariant: the KB runtime is `.venv-kb` plus Homebrew's site-packages (the venv
is built with --system-site-packages on purpose: torch, sentence-transformers
and pyarrow come from Homebrew). The per-user site directory
(`~/Library/Python/3.11/lib/python/site-packages`) is NOT part of it.

That flag also switches the per-user directory on, and it sits ahead of
Homebrew on sys.path. Whatever an unrelated `pip install --user` left there
(a scipy/numpy/tokenizers of another vintage) then shadows the pinned set, and
a binary built for another macOS can fail to load only when the search path
lazily imports it (scikit-learn, the reranker) -- stats work, every query
fails. So the directory is dropped from sys.path here, before numpy / scipy /
sklearn / torch are imported, and PYTHONNOUSERSITE is exported so child
interpreters inherit the same rule.

If something from that directory was already imported by the time this runs,
nothing crashes; `status()` names the modules so a health call can report them.
"""

from __future__ import annotations

import argparse
import os
import site
import sys


def _real(p: str) -> str:
    return os.path.realpath(os.path.expanduser(p))


def _user_site() -> str | None:
    try:
        return site.getusersitepackages()
    except Exception:  # noqa: BLE001 - no user site on this interpreter
        return None


def _shadowing(user_site: str | None) -> list[str]:
    """Top-level modules already imported from the per-user directory."""
    if not user_site:
        return []
    root = _real(user_site) + os.sep
    found: set[str] = set()
    for name, mod in list(sys.modules.items()):
        f = getattr(mod, "__file__", None)
        if f and _real(f).startswith(root):
            found.add(name.split(".")[0])
    return sorted(found)


def enforce() -> dict:
    """Remove the per-user site directory from sys.path. Idempotent."""
    usp = _user_site()
    removed = False
    if usp:
        target = _real(usp)
        kept = [p for p in sys.path if not (p and _real(p) == target)]
        removed = len(kept) != len(sys.path)
        sys.path[:] = kept
        sys.path_importer_cache.pop(usp, None)
    os.environ["PYTHONNOUSERSITE"] = "1"
    return {"user_site": usp, "removed": removed, "shadowed": _shadowing(usp)}


_STATE = enforce()


def status() -> dict:
    """What the guard did, recomputed for the current moment (for health output)."""
    usp = _STATE["user_site"]
    root = _real(usp) if usp else None
    return {
        "user_site": usp,
        "user_site_on_path": bool(root and any(p and _real(p) == root for p in sys.path)),
        "removed_at_import": _STATE["removed"],
        "imported_from_user_site": _shadowing(usp),
    }


def parse_cli_args(parser: argparse.ArgumentParser) -> argparse.Namespace:
    """Handle help before selecting an index. Call before importing kb_common.

    kb_common binds paths at import. Export a supplied --kb-root so the
    server's child processes inherit the same index.
    """
    args = parser.parse_args()
    flag = getattr(args, "kb_root", None)
    root = flag if flag is not None else os.environ.get("KB_ROOT", "")
    if not os.path.isabs(root):
        option = "--kb-root" if flag is not None else "KB_ROOT"
        parser.error(f"{option} must be an absolute index directory")
    if flag is not None:
        os.environ["KB_ROOT"] = os.path.normpath(flag)
    return args
