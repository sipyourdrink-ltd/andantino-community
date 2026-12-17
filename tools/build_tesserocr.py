"""Build and check Andantino's CPython 3.11 arm64 tesserocr wheel for macOS 15.0."""

from __future__ import annotations

import argparse
import hashlib
import io
import os
from pathlib import Path, PurePosixPath
import platform
import shutil
import struct
import subprocess
import sys
import tarfile
import tempfile
from urllib.request import urlopen
import zipfile


INPUTS = Path(__file__).with_name("tesserocr-inputs.tsv")
VERSION = "2.13.0"
PACKAGE = f"tesserocr-{VERSION}"
TAG = "cp311-cp311-macosx_15_0_arm64"
UPSTREAM = f"{PACKAGE}-{TAG}.whl"
CANDIDATE = f"{PACKAGE}-1-{TAG}.whl"
SHA256 = "5e057f3f67cbf9b69a74a3a0082e3de2a42c42847eb47e8ed8f4d6a9db513bb0"
EXTENSION = "tesserocr/tesserocr.cpython-311-darwin.so"
LIBS = "tesserocr/.dylibs"
DIST = f"{PACKAGE}.dist-info"
LICENSES = {f"{DIST}/licenses/{name}" for name in (
    "LICENSE",
    ".wheel-licenses/Leptonica-1.87.0-LICENSE.txt",
    ".wheel-licenses/Tesseract-5.5.4-LICENSE.txt",
    ".wheel-licenses/WebP-1.6.0-PATENTS.txt",
    ".wheel-licenses/OCR-THIRD-PARTY-NOTICES.txt",
)}


def stage_inputs(target: Path, source: Path | None) -> None:
    """Only 'download' uses the network. Build from private copies of verified bytes."""
    for line in INPUTS.read_text().splitlines():
        digest, size, name, url = line.split("\t")
        if source is None:
            stream = urlopen(url, timeout=60)
        else:
            path = source / name
            if path.is_symlink() or not path.is_file():
                raise ValueError(f"Expected a local regular file at {path}")
            stream = path.open("rb")
        with stream:
            data = stream.read(int(size) + 1)
        if len(data) != int(size) or hashlib.sha256(data).hexdigest() != digest:
            raise ValueError(f"Unexpected size or SHA-256 for {name}")
        path = target / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)


def unpack(work: Path) -> None:
    source, src = work / "source", work / "src"
    for archive in source.glob("*.tar.gz"):
        with tarfile.open(archive) as tar:
            for member in tar:
                if member.isfile() and (
                    archive.name == f"{PACKAGE}.tar.gz"
                    or member.name.endswith((".h", ".h.in", "/LICENSE", "/leptonica-license.txt"))
                ):
                    tar.extract(member, src, filter="data")
    # Never extract the upstream extension. Keep all ten native libraries unchanged.
    with zipfile.ZipFile(source / UPSTREAM) as wheel:
        for name in wheel.namelist():
            if name.startswith(f"{LIBS}/") and name.endswith(".dylib"):
                wheel.extract(name, work / "upstream")

    # setuptools includes these files under dist-info/licenses alongside the MIT license.
    licenses = src / PACKAGE / ".wheel-licenses"
    licenses.mkdir()
    shutil.copyfile(src / "tesseract-5.5.4/LICENSE", licenses / "Tesseract-5.5.4-LICENSE.txt")
    shutil.copyfile(src / "leptonica-1.87.0/leptonica-license.txt", licenses / "Leptonica-1.87.0-LICENSE.txt")
    notices = (source / "P6-THIRD_PARTY_NOTICES.txt").read_bytes()
    start = notices.index(b"ANDANTINO OCR THIRD-PARTY NOTICES")
    (licenses / "OCR-THIRD-PARTY-NOTICES.txt").write_bytes(notices[start:])
    # This separate patent notice precedes the OCR appendix in Preview 6.
    start = notices.index(b"----- libwebp-1.6.0-PATENTS -----")
    end = notices.index(b"The bundled OCR native libraries", start)
    (licenses / "WebP-1.6.0-PATENTS.txt").write_bytes(notices[start:end])


def prepare_prefix(work: Path, env: dict[str, str]) -> None:
    prefix = work / "prefix"
    pc = prefix / "lib/pkgconfig"
    pc.mkdir(parents=True)
    env["PKG_CONFIG_PATH"] = env["PKG_CONFIG_LIBDIR"] = str(pc)
    for name, package, version, folder, library in (
        ("tesseract", "tesseract", "5.5.4", "include/tesseract", "libtesseract.5.5.4.dylib"),
        ("leptonica", "lept", "1.87.0", "src", "libleptonica.6.0.0.dylib"),
    ):
        headers = work / "src" / f"{name}-{version}" / folder
        include = prefix / "include" / name
        include.mkdir(parents=True)
        for header in headers.glob("*.h"):
            shutil.copyfile(header, include / header.name)
        if name == "tesseract":
            template = "version.h"
            values = {"GENERIC_MAJOR_VERSION": "5", "GENERIC_MINOR_VERSION": "5",
                      "GENERIC_MICRO_VERSION": "4", "PACKAGE_VERSION": version}
        else:
            template = "endianness.h"
            values = {"APPLE_UNIVERSAL_BUILD": "0", "ENDIANNESS": "L_LITTLE_ENDIAN"}
        text = (headers / f"{template}.in").read_text()
        for key, value in values.items():
            text = text.replace(f"@{key}@", value)
        (include / template).write_text(text)

        # Only the link-time text stub gets a new install name.
        stub = prefix / "lib" / f"{library}.tbd"
        subprocess.run(["xcrun", "-no-cache", "tapi", "stubify", "--filetype=tbd-v4",
                        "-o", stub, work / "upstream" / LIBS / library], env=env, check=True)
        text = stub.read_text()
        old = f"/DLC/{LIBS}/{library}"
        if text.count(old) != 1:
            raise ValueError(f"Unexpected install name in {stub}")
        (prefix / "lib" / f"lib{name}.tbd").write_text(text.replace(old, f"@loader_path/.dylibs/{library}"))
        (pc / f"{package}.pc").write_text(
            f"prefix={prefix}\nName: {name}\nDescription: {name} headers and local TAPI linker stub\n"
            f"Version: {version}\nLibs: -L{prefix}/lib -l{name}\nCflags: -I{prefix}/include\n"
        )
        for flag, expected in (("--modversion", version), ("--variable=prefix", str(prefix))):
            if subprocess.check_output(["pkg-config", flag, package], text=True, env=env).strip() != expected:
                raise ValueError(f"Wrong pkg-config {flag} for {package}")


def build(work: Path) -> None:
    if (sys.platform != "darwin" or platform.machine() != "arm64" or sys.byteorder != "little"
            or sys.implementation.name != "cpython" or sys.version_info[:2] != (3, 11)):
        raise ValueError("Build with native arm64 CPython 3.11 on macOS")
    if not hasattr(tarfile, "data_filter"):
        raise ValueError("Use a CPython 3.11 patch release with tarfile extraction filters")
    if any(c.isspace() or c == ":" for c in str(work)):
        raise ValueError("Use a build directory without whitespace or colons")
    uv, pkg_config = shutil.which("uv"), shutil.which("pkg-config")
    if not uv or not pkg_config:
        raise ValueError("Expected uv and pkg-config on PATH")
    for directory in ("home/.cache", "tmp/clangcache", "prefix/bin", "raw", "candidate"):
        (work / directory).mkdir(parents=True)
    (work / "prefix/bin/pkg-config").symlink_to(Path(pkg_config).absolute())
    flags = f"-mmacosx-version-min=15.0 -O2 -DNDEBUG -g0 -ffile-prefix-map={work}=."
    env = dict(
        HOME=str(work / "home"), CFFIXED_USER_HOME=str(work / "home"), TMPDIR=f"{work}/tmp/",
        PATH=f"{work}/build/bin:{work}/prefix/bin:/usr/bin:/bin:/usr/sbin:/sbin",
        XDG_CACHE_HOME=str(work / "home/.cache"), CLANG_MODULE_CACHE_PATH=str(work / "tmp/clangcache"),
        XCRUN_NO_CACHE="1", LC_ALL="en_US.UTF-8", LANG="en_US.UTF-8", PYTHONDONTWRITEBYTECODE="1",
        PIP_CONFIG_FILE=os.devnull, PIP_NO_INDEX="1", PIP_NO_CACHE_DIR="1", PIP_DISABLE_PIP_VERSION_CHECK="1",
        MACOSX_DEPLOYMENT_TARGET="15.0", ARCHFLAGS="-arch arm64", SOURCE_DATE_EPOCH="1770000000",
        CFLAGS=flags, CXXFLAGS=flags, LDFLAGS="-mmacosx-version-min=15.0",
    )
    env["SDKROOT"] = subprocess.check_output(
        ["xcrun", "-no-cache", "--sdk", "macosx", "--show-sdk-path"], text=True, env=env
    ).strip()

    def run(*args):
        subprocess.run(args, cwd=work, env=env, check=True)

    python = work / "build/bin/python"
    run(sys.executable, "-IB", "-m", "venv", "--without-pip", "build")
    run(Path(uv).absolute(), "--no-config", "--offline", "--no-cache", "pip", "install",
        "--no-index", "--no-deps", "--no-build", "--python", python, *sorted((work / "tools").glob("*.whl")))
    run(python, "-IB", "-m", "pip", "check")
    unpack(work)
    prepare_prefix(work, env)
    run(python, "-IB", "-m", "pip", "wheel", "--no-deps", "--no-index", "--no-cache-dir",
        "--no-build-isolation", "--wheel-dir", "raw", f"./src/{PACKAGE}")
    run(python, "-IB", "-m", "wheel", "unpack", "-d", "staged", f"raw/{UPSTREAM}")
    shutil.copytree(work / "upstream" / LIBS, work / "staged" / PACKAGE / LIBS)
    run(python, "-IB", "-m", "wheel", "pack", "--build-number=1", "-d", "candidate", f"staged/{PACKAGE}")


# Only the thin arm64 Mach-O layout in this wheel. Read load commands without importing OCR.
# LC_LOAD_DYLIB, LC_LOAD_WEAK_DYLIB, LC_REEXPORT_DYLIB, LC_LAZY_LOAD_DYLIB, LC_LOAD_UPWARD_DYLIB.
DYLIB_LOADS = {0xC, 0x80000018, 0x8000001F, 0x20, 0x80000023}
SYSTEM_LIBS = {"/usr/lib/" + name for name in (
    "libSystem.B.dylib", "libc++.1.dylib", "libz.1.dylib", "libcurl.4.dylib",
)}


def dependencies(name: str, image: bytes) -> set[str]:
    magic, cpu, subtype, kind, count, size = struct.unpack_from("<6I", image)
    if (magic, cpu, subtype, kind) != (0xFEEDFACF, 0x0100000C, 0, 8 if name == EXTENSION else 6):
        raise ValueError(f"Expected a thin arm64 Mach-O image in {name}")
    pos, end = 32, 32 + size
    minimum = None
    deps = set()
    for _ in range(count):
        cmd, length = struct.unpack_from("<II", image, pos)
        if length < 8 or length % 8 or pos + length > end or end > len(image):
            raise ValueError(f"Invalid load command in {name}")
        if cmd == 0x32:  # LC_BUILD_VERSION, PLATFORM_MACOS
            target, version = struct.unpack_from("<II", image, pos + 8)
            if length < 24 or minimum is not None or target != 1 or not 0 < version <= (15 << 16):
                raise ValueError(f"Expected macOS 15.0 or earlier in {name}")
            minimum = version
        elif cmd in (0x24, 0x25, 0x2F, 0x30):  # Legacy LC_VERSION_MIN_* commands
            raise ValueError(f"Unexpected legacy deployment target in {name}")
        elif cmd in DYLIB_LOADS:
            offset, = struct.unpack_from("<I", image, pos + 8)
            if not 24 <= offset < length:
                raise ValueError(f"Invalid dylib load in {name}")
            start = pos + offset
            path = image[start:image.index(b"\0", start, pos + length)].decode()
            if path not in SYSTEM_LIBS:
                if not path.startswith("@loader_path/"):
                    raise ValueError(f"External dependency in {name}: {path}")
                deps.add(str(PurePosixPath(name).parent / path.removeprefix("@loader_path/")))
        pos += length
    if pos != end or minimum is None:
        raise ValueError(f"Invalid or missing deployment target in {name}")
    return deps


def check_native(wheel: zipfile.ZipFile) -> None:
    graph = {n: dependencies(n, wheel.read(n)) for n in wheel.namelist() if n.endswith((".so", ".dylib"))}
    if len(graph) != 11 or any(
        PurePosixPath(n).parent != PurePosixPath(LIBS) or not n.endswith(".dylib")
        for n in graph if n != EXTENSION
    ):
        raise ValueError("Expected ten bundled dylibs and the CPython extension")
    pending, seen = {EXTENSION}, set()
    while pending:
        name = pending.pop()
        if name not in graph:
            raise ValueError(f"Missing bundled image {name}")
        seen.add(name)
        pending.update(graph[name] - seen)
    if seen != graph.keys():
        raise ValueError("Unreachable bundled library")


def verify(wheelhouse: Path, installed: Path | None = None) -> Path:
    path = wheelhouse / CANDIDATE
    if set(wheelhouse.iterdir()) != {path} or path.is_symlink() or not path.is_file():
        raise ValueError(f"Expected only {CANDIDATE} in {wheelhouse}")
    data = path.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    if digest != SHA256:
        raise ValueError(f"Unreviewed wheel SHA-256 {digest}, expected {SHA256}")
    with zipfile.ZipFile(io.BytesIO(data)) as wheel:
        if not LICENSES.issubset(wheel.namelist()):
            raise ValueError("Missing wheel licenses or notices")
        metadata = wheel.read(f"{DIST}/WHEEL").decode().splitlines()
        if f"Tag: {TAG}" not in metadata or "Build: 1" not in metadata:
            raise ValueError("Unexpected wheel tag or build")
        check_native(wheel)
        if installed is not None:
            for name in wheel.namelist():
                if name == f"{DIST}/RECORD":  # pip rewrites this file at installation.
                    continue
                target = installed / name
                if (target.is_symlink() or not target.resolve().is_relative_to(installed.resolve())
                        or target.read_bytes() != wheel.read(name)):
                    raise ValueError(f"Installed file differs from the verified wheel: {target}")
    return path


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    download = commands.add_parser("download", help="fetch verified sources and build tools")
    download.add_argument("output", type=Path)
    rebuild = commands.add_parser("build", help="build offline from local inputs")
    rebuild.add_argument("inputs", type=Path)
    rebuild.add_argument("output", type=Path)
    check = commands.add_parser("verify", help="verify the wheelhouse and emit a local pip requirement")
    check.add_argument("wheelhouse", type=Path)
    check.add_argument("--installed", type=Path, help="also compare the unsigned site-packages directory")
    args = parser.parse_args()
    try:
        if args.command == "verify":
            verify(args.wheelhouse, args.installed)
            print(f"tesserocr=={VERSION} --hash=sha256:{SHA256}")
            return
        if os.path.lexists(args.output):
            raise ValueError(f"Use a new output directory: {args.output}")
        with tempfile.TemporaryDirectory(dir=args.output.parent, prefix=".ocr-") as tmp:
            work = Path(tmp).resolve()
            if args.command == "download":
                result = work / "inputs"
                stage_inputs(result, None)
            else:
                stage_inputs(work, args.inputs)
                build(work)
                result = work / "candidate"
                verify(result)
            result.rename(args.output)
    except (OSError, ValueError, struct.error, tarfile.TarError, zipfile.BadZipFile, subprocess.CalledProcessError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    os.umask(0o077)
    main()
