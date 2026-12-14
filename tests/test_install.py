"""Exercise the actual Bash entry point with a pipe, a terminal and tiny local files."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import os
from pathlib import Path
import re
from select import select
import shutil
import subprocess
import tempfile
import sys
import unittest

SCRIPT = (Path(__file__).resolve().parents[1] / "install.sh").read_text()
IMAGE = "Andantino-0.2.0-6-OCR-Offline-ULMO.dmg"
PARTS = (b"alpha", b"beta")

# Each simulated Mac command runs in a temporary HOME. The PATH contains no
# network, signing, mounting, privilege or launch tools from the host.
# Bash 3.2 does not reliably exit on a failed [[ ... ]] under set -e.
COMMAND = r'''#!/bin/bash
set -eu
tool=${0##*/}
printf '%s %s\n' "$tool" "$*" >> "$HOME/log"
case $tool in
  uname) if [[ $1 == -s ]]; then echo "${OS_NAME:-Darwin}"; else echo "${ARCH:-arm64}"; fi ;;
  sw_vers) echo "${OS_VERSION:-15.1}" ;;
  uuidgen) echo 12345678-1234-1234-1234-123456789ABC ;;
  df) printf 'blocks\ndisk 0 0 %s\n' "${FREE:-20000000}" ;;
  stat)
    if [[ $OSTYPE == darwin* ]]; then exec /usr/bin/stat "$@"; fi
    case $2 in %l) fmt=%h ;; %z) fmt=%s ;; %Lp) fmt=%a ;; esac
    /usr/bin/stat -c "$fmt" "$3" ;;
  curl)
    [[ $* == '-q --fail --location --proto =https --proto-redir =https '* ]] || exit 1
    [[ $* == *' --continue-at - '* ]] || exit 1
    while [[ $1 != --output ]]; do shift; done
    [[ $3 == "https://github.com/sipyourdrink-ltd/andantino-community/releases/download/v0.2.0-preview.6/$2" ]] || exit 1
    bytes=alpha
    if [[ $2 == *.part02 ]]; then bytes=beta; fi
    if [[ $MODE == interrupt && $2 == *.part02 ]]; then printf be > "$2"; exit 18; fi
    if [[ $MODE == mismatch ]]; then bytes=wrong; fi
    saved=
    if [[ -f $2 ]]; then saved=$(cat "$2"); fi
    printf '%s' "${bytes:${#saved}}" >> "$2" ;;
  xattr)
    [[ $2 == com.apple.quarantine ]] || exit 1
    attr="$HOME/image.marker"
    if [[ -d ${!#} ]]; then attr="${!#}/.marker"; fi
    case $1 in
      -p) cat "$attr" ;;
      -w) [[ $MODE != marker_error ]] || exit 1; printf '%s' "$3" > "$attr" ;;
      *) exit 1 ;;
    esac ;;
  hdiutil)
    case $1 in
      verify) [[ -s $HOME/image.marker && $MODE != bad_image ]] || exit 1 ;;
      attach)
        [[ $* == 'attach -readonly -nobrowse -noautoopen -mountpoint '* ]] || exit 1
        cp -R "$HOME/fixture" "$6/Andantino.app" ;;
      detach)
        [[ $2 == "$HOME/Downloads/Andantino-R6-OCR/.mount."* ]] || exit 1
        rm -rf "$2/Andantino.app" ;;
    esac ;;
  plutil)
    case $2 in
      CFBundleIdentifier) echo com.sipyourdrink.andantino ;;
      CFBundleShortVersionString) echo 0.2.0 ;;
      CFBundleVersion) echo "${BUILD:-6}" ;;
      CFBundleExecutable) echo Andantino ;;
    esac ;;
  codesign) [[ $* == '--verify --deep --strict '* && $MODE != bad_signature ]] || exit 1 ;;
  spctl)
    if [[ $1 == --status ]]; then echo "assessments ${POLICY:-enabled}"; exit 0; fi
    [[ $* == '--assess --type execute '* && $MODE != reject ]] || exit 1
    if [[ ${!#} == *'/.Andantino.'* ]]; then
      [[ -s ${!#}/.marker && $MODE != reject_copy ]] || exit 1
      if [[ $MODE == existing_copy ]]; then mkdir "$HOME/Applications/Andantino.app"; fi
    fi ;;
  ditto) cp -R "$1" "$2" ;;
  *) exit 1 ;;
esac
'''


class InstallTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="Test Mac ")
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name).resolve()
        (self.home / "Downloads").mkdir()
        self.downloads = self.home / "Downloads/Andantino-R6-OCR"
        self.app = self.home / "Applications/Andantino.app"
        self.image = self.downloads / IMAGE
        self.index = self.home / "Library/Application Support/Andantino/kb/existing"
        self.index.parent.mkdir(parents=True)
        self.index.write_text("original")
        self.log = self.home / "log"
        tools = self.home / "tools"
        tools.mkdir()
        for name in "awk cat cp date mkdir mktemp mv rm rmdir shasum".split():
            (tools / name).symlink_to(shutil.which(name))
        for name in "uname sw_vers uuidgen df stat curl xattr hdiutil plutil codesign spctl ditto".split():
            (tools / name).write_text(COMMAND)
            (tools / name).chmod(0o700)
        contents = self.home / "fixture/Contents"
        (contents / "Resources/models").mkdir(parents=True)
        for name in ("Info.plist", "MacOS/Andantino", "Helpers/AndantinoOCR",
                     "Resources/engine/kb_serve.py", "Resources/runtime/python-bin"):
            path = contents / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("fictional")
            path.chmod(0o700)

        # Only the temporary test copy gets fixture sizes, hashes and paths.
        fields = {"system_apps": '"$HOME/system/Applications"', "whole": hashlib.sha256(b"".join(PARTS)).hexdigest()}
        for i, data in enumerate(PARTS, 1):
            fields[f"size{i}"] = len(data)
            fields[f"sha{i}"] = hashlib.sha256(data).hexdigest()
        self.script = SCRIPT.replace("PATH=/usr/bin:/bin:/usr/sbin:/sbin", 'PATH="$HOME/tools"')
        self.assertIn('export PATH="$HOME/tools"', self.script)
        for key, value in fields.items():
            self.script, count = re.subn(rf"^{key}=.*$", f"{key}={value}", self.script, flags=re.M)
            self.assertEqual(count, 1)

    def install(self, mode="", *, answer="y", status=1, manual=False, **settings):
        self.log.write_text("")
        args = []
        if manual:
            installer = self.downloads / "install.sh"
            installer.write_text(self.script)
            args.append(str(installer))
        master, slave = os.openpty()

        # Claim a separate controlling terminal in a fresh process. Stdin
        # stays a pipe, exactly as it does for curl | bash.
        terminal = """
import fcntl, os, sys, termios
fd = int(sys.argv[1])
fcntl.ioctl(fd, termios.TIOCSCTTY, 0)
os.close(fd)
os.execv("/bin/bash", ["bash", *sys.argv[2:]])
"""

        def run_bash():
            return subprocess.run(
                [sys.executable, "-IB", "-c", terminal, str(slave), *args],
                input="" if manual else self.script, text=True, cwd=self.home,
                env={"HOME": str(self.home), "MODE": mode, **settings},
                pass_fds=(slave,), start_new_session=True, timeout=10,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            )

        try:
            # On macOS a session leader can block on exit until the PTY's
            # output is drained. Read the prompt separately from stdout.
            with ThreadPoolExecutor(max_workers=1) as worker:
                child = worker.submit(run_bash)
                output = bytearray()
                while not child.done():
                    if select([master], [], [], 0.02)[0]:
                        output.extend(os.read(master, 4096))
                        if answer is not None and b"[y/N] " in output:
                            os.write(master, (answer + "\n").encode())
                            answer = None
                result = child.result()
        finally:
            os.close(master)
            os.close(slave)
        self.calls = self.log.read_text()
        self.assertEqual(result.returncode, status, result.stdout + self.calls)
        self.assertEqual(self.index.read_text(), "original")
        self.assertFalse((self.downloads / ".working").exists())
        self.assertFalse(list(self.downloads.glob(".mount.*")))
        self.assertFalse(list(self.home.rglob(".Andantino.*")))
        return result.stdout

    def test_piped_success_and_quarantine(self):
        output = self.install(status=0)
        self.assertIn(f"Installed {self.app}", output)
        self.assertEqual(self.image.read_bytes(), b"".join(PARTS))
        marker = (self.home / "image.marker").read_text()
        self.assertTrue(marker.startswith("0081;"))
        self.assertEqual((self.app / ".marker").read_text(), marker)
        self.assertEqual(self.calls.count("codesign --verify"), 2)
        self.assertEqual(self.calls.count("spctl --assess"), 2)
        self.assertLess(self.calls.index("spctl --assess"), self.calls.index("ditto "))
        self.assertIn("hdiutil detach", self.calls)

    def test_manual_download_uses_local_parts_and_the_same_checks(self):
        self.downloads.mkdir(mode=0o700)
        for i, data in enumerate(PARTS, 1):
            (self.downloads / f"{IMAGE}.part0{i}").write_bytes(data)
        self.assertIn("Gatekeeper did not accept", self.install("reject", manual=True))
        self.assertNotIn("curl ", self.calls)
        self.assertEqual(self.image.read_bytes(), b"".join(PARTS))
        self.assertFalse(self.app.exists())

    def test_resume_uses_complete_first_part_and_partial_second(self):
        self.assertIn("resume", self.install("interrupt"))
        self.assertEqual((self.downloads / (IMAGE + ".part02")).read_bytes(), b"be")
        (self.home / "system/Applications").mkdir(parents=True)
        output = self.install(status=0)
        self.assertIn("2 of 4 bytes already saved", output)
        self.assertEqual(self.calls.count("curl "), 1)
        self.assertTrue((self.home / "system/Applications/Andantino.app").is_dir())

    def test_decline_or_incomplete_script_does_nothing(self):
        self.install(answer="", status=0)
        self.assertFalse(self.downloads.exists())
        self.script = self.script.rstrip()[:-1]
        self.install(status=2)
        self.assertEqual(self.calls, "")

    def test_unsupported_host_and_existing_app(self):
        self.assertIn("Apple Silicon", self.install(OS_NAME="Linux"))
        self.assertIn("Apple Silicon", self.install(ARCH="x86_64"))
        self.assertIn("macOS 15", self.install(OS_VERSION="14.6"))
        for path in (self.app, self.home / "system/Applications/Andantino.app"):
            path.mkdir(parents=True)
            (path / "existing").write_text("original")
            self.assertIn("already exists", self.install())
            self.assertEqual((path / "existing").read_text(), "original")
            self.assertNotIn("curl ", self.calls)
            shutil.rmtree(path)
        self.assertFalse(self.downloads.exists())

    def test_mismatched_part_or_cached_image_stops_before_mount(self):
        self.assertIn("Hash mismatch", self.install("mismatch"))
        self.assertNotIn("hdiutil", self.calls)
        self.image.write_bytes(b"123456789")
        self.assertIn("Hash mismatch", self.install())
        self.assertNotIn("hdiutil", self.calls)

    def test_rejection_preserves_verified_download_and_marker(self):
        self.assertIn("Gatekeeper did not accept", self.install("reject"))
        self.assertNotIn("ditto ", self.calls)
        self.assertIn("hdiutil detach", self.calls)
        self.assertEqual(self.image.read_bytes(), b"".join(PARTS))
        self.assertFalse(self.app.exists())
        (self.home / "image.marker").write_text("0083;ab12;Safari;0123-ABCD")
        self.install("reject_copy")
        self.assertFalse(self.app.exists())
        self.assertNotIn("curl ", self.calls)
        self.assertEqual((self.home / "image.marker").read_text(), "0083;ab12;Safari;0123-ABCD")

    def test_space_marker_image_bundle_and_signature_fail_closed(self):
        self.assertIn("free space", self.install(FREE="0"))
        self.assertNotIn("curl ", self.calls)
        self.assertIn("download marker", self.install("marker_error"))
        self.assertIn("Disk image verification", self.install("bad_image"))
        self.assertNotIn("hdiutil attach", self.calls)
        self.assertIn("does not match", self.install(BUILD="8"))
        self.assertIn("Signature verification", self.install("bad_signature"))
        self.assertIn("Gatekeeper", self.install(POLICY="disabled"))
        self.assertNotIn("ditto ", self.calls)
        self.assertFalse(self.app.exists())

    def test_an_app_appearing_before_install_is_untouched(self):
        self.assertIn("already exists", self.install("existing_copy"))
        self.assertEqual(list(self.app.iterdir()), [])
