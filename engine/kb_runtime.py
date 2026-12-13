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


def kb_root_from_argv(argv: list[str] | None = None) -> str | None:
    """Export `--kb-root DIR` as KB_ROOT before kb_common computes its paths.

    kb_common reads KB_ROOT once, at import, so an entry script calls this
    before importing it. The variable is inherited by every child process the
    script spawns (the server's kb_query, kb_harvest and kb_index runs), so
    they all land on the same root. Returns the absolute root, or None when
    the flag is absent or has no value (argparse then reports the error).
    """
    args = sys.argv[1:] if argv is None else argv
    for i, a in enumerate(args):
        if a == "--kb-root":
            if i + 1 >= len(args):
                return None
            val = args[i + 1]
        elif a.startswith("--kb-root="):
            val = a.split("=", 1)[1]
        else:
            continue
        root = os.path.abspath(os.path.expanduser(val))
        os.environ["KB_ROOT"] = root
        return root
    return None
