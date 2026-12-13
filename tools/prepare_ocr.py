"""Stage verified offline OCR language files in a disposable macOS build."""

from __future__ import annotations

import argparse
import hashlib
import os
from pathlib import Path
import tempfile
from urllib.request import urlopen


REVISION = "87416418657359cb625c412a48b6e1d6d41c29bd"
BASE_URL = f"https://raw.githubusercontent.com/tesseract-ocr/tessdata_fast/{REVISION}"
FILES = {
    "eng.traineddata": (4113088, "7d4322bd2a7749724879683fc3912cb542f19906c83bcc1a52132556427170b2"),
    "rus.traineddata": (3861738, "e16e5e036cce1d9ec2b00063cf8b54472625b9e14d893a169e2b0dedeb4df225"),
    "heb.traineddata": (961404, "11f9e43ab227f786352a50f75c94c2e9906f1baba86d93276da19da7ce0904db"),
    "LICENSE": (11358, "cfc7749b96f63bd31c3c42b5c471bf756814053e847c10f3eb003417bc523d30"),
}


def verified(name: str, source: Path | None) -> bytes:
    size, digest = FILES[name]
    if source is None:
        with urlopen(f"{BASE_URL}/{name}", timeout=45) as response:
            data = response.read(size + 1)
    else:
        file = source / name
        if file.is_symlink() or not file.is_file():
            raise ValueError(f"Expected a regular file at {file}")
        with file.open("rb") as handle:
            data = handle.read(size + 1)
    if len(data) != size or hashlib.sha256(data).hexdigest() != digest:
        raise ValueError(f"Unexpected size or SHA-256 for {name}")
    return data


def prepare(app: Path, source: Path | None) -> Path:
    contents = app / "Contents"
    resources = contents / "Resources"
    if app.suffix != ".app" or any(
        p.is_symlink() or not p.is_dir() for p in (app, contents, resources)
    ):
        raise ValueError("Expected an existing .app build with a real Contents/Resources directory")
    if any(os.path.lexists(contents / name) for name in ("_CodeSignature", "CodeResources")):
        raise ValueError("Use a fresh build before signing the application")
    target = resources / "tessdata"
    if os.path.lexists(target):
        if target.is_symlink() or not target.is_dir() or {f.name for f in target.iterdir()} != set(FILES):
            raise ValueError("Unexpected tessdata directory. Start with a fresh build")
        for name in FILES:
            verified(name, target)
        return target

    # Publish the entire set together, including the license, or leave the build unchanged.
    with tempfile.TemporaryDirectory(prefix=".ocr-", dir=resources) as tmp:
        folder = Path(tmp) / "tessdata"
        folder.mkdir(mode=0o755)
        for name in FILES:
            file = folder / name
            file.write_bytes(verified(name, source))
            file.chmod(0o644)
        folder.chmod(0o755)
        folder.rename(target)
    return target


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--app", type=Path, required=True, help="unsigned .app build product")
    origin = parser.add_mutually_exclusive_group(required=True)
    origin.add_argument("--source", type=Path, help="offline directory with traineddata files and LICENSE")
    origin.add_argument("--download", action="store_true", help="fetch the pinned files at build time")
    args = parser.parse_args()
    try:
        target = prepare(args.app, args.source)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    print(f"Verified tessdata_fast {REVISION} at {target}")


if __name__ == "__main__":
    main()
