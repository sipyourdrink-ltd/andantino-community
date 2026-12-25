"""Check the source version separately from the last published download."""
from pathlib import Path
import plistlib
import re
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "engine"))
sys.path.insert(0, str(ROOT / "tools"))
import andantino_bridge as bridge
from release_name import names

SETTINGS = (ROOT / "project.yml").read_text()
VERSION, = re.findall(r'^ +MARKETING_VERSION: "([0-9.]+)"$', SETTINGS, re.M)
BUILD, = re.findall(r'^ +CURRENT_PROJECT_VERSION: "([0-9]+)"$', SETTINGS, re.M)
REPO = "https://github.com/sipyourdrink-ltd/andantino-community"


def project(version=VERSION, build=BUILD):
    return {"objects": {
        name: {
            "isa": "XCBuildConfiguration",
            "name": name,
            "buildSettings": {
                "PRODUCT_BUNDLE_IDENTIFIER": "com.sipyourdrink.andantino",
                "MARKETING_VERSION": version,
                "CURRENT_PROJECT_VERSION": build,
            },
        } for name in ("Debug", "Release")
    }}


class ReleaseTests(unittest.TestCase):
    def test_app_version_and_build_match_xcodegen(self):
        pbx = (ROOT / "Andantino.xcodeproj/project.pbxproj").read_text()
        self.assertEqual(re.findall(r"MARKETING_VERSION = ([^;]+);", pbx), [VERSION, VERSION])
        self.assertEqual(re.findall(r"CURRENT_PROJECT_VERSION = ([^;]+);", pbx), [BUILD, BUILD])
        info = plistlib.loads((ROOT / "Andantino/Info.plist").read_bytes())
        self.assertEqual(info["CFBundleShortVersionString"], "$(MARKETING_VERSION)")
        self.assertEqual(info["CFBundleVersion"], "$(CURRENT_PROJECT_VERSION)")
        self.assertEqual((ROOT / "NOTICE.md").read_text().splitlines()[0], "# Andantino " + VERSION)

    def test_public_names_ignore_internal_build_and_ocr_target(self):
        expected = {"title": f"Andantino {VERSION}", "tag": f"v{VERSION}"}
        for build in (BUILD, str(int(BUILD) + 1)):
            data = project(build=build)
            data["objects"]["ocr"] = {
                "isa": "XCBuildConfiguration",
                "name": "Release",
                "buildSettings": {"PRODUCT_BUNDLE_IDENTIFIER": "com.sipyourdrink.andantino.ocr"},
            }
            self.assertEqual(names(data), expected)

    def test_invalid_names_and_builds_fail(self):
        for version in ("", "1.2", "v1.2.3", "01.2.3", "1.02.3", "1.2.03", "1.2.3-rc.1", "1.2.3+9"):
            with self.subTest(version=version), self.assertRaises(ValueError):
                names(project(version=version))
        for build in ("", "0", "01", "-1", "1.2"):
            with self.subTest(build=build), self.assertRaises(ValueError):
                names(project(build=build))

    def test_missing_or_inconsistent_configurations_fail(self):
        data = project()
        del data["objects"]["Release"]
        with self.assertRaises(ValueError):
            names(data)
        for key, value in (("MARKETING_VERSION", VERSION + "1"), ("CURRENT_PROJECT_VERSION", BUILD + "1")):
            data = project()
            data["objects"]["Debug"]["buildSettings"][key] = value
            with self.subTest(key=key), self.assertRaises(ValueError):
                names(data)

    def test_mcp_reports_product_version_separately_from_protocol(self):
        for protocol in bridge.PROTOCOL_VERSIONS:
            with self.subTest(protocol=protocol):
                session = bridge.Session(None)
                result = session.request("initialize", {"protocolVersion": protocol})["result"]
                self.assertEqual(result["serverInfo"], {"name": "andantino-local", "version": VERSION})
                self.assertEqual(result["protocolVersion"], protocol)
                session.notify("notifications/initialized")
                tools = session.request("tools/list", {})["result"]["tools"]
                self.assertEqual({t["name"] for t in tools}, {"search", "status", "read_passages"})
                self.assertTrue(all(t["annotations"]["readOnlyHint"] for t in tools))

    def test_published_downloads_match_the_installer(self):
        script = (ROOT / "install.sh").read_bytes()
        fields = dict(re.findall(r"^(\w+)='?([^'\n]+)'?$", script.decode(), re.M))
        guide = (ROOT / "docs/install.md").read_text()
        tag = fields["base"].removeprefix(f"{REPO}/releases/download/")
        self.assertRegex(tag, r"^v[0-9]+\.[0-9]+\.[0-9]+(?:-preview\.[0-9]+)?$")
        for name in ("README.md", "docs/install.md", "docs/build.md"):
            text = (ROOT / name).read_text()
            self.assertEqual(set(re.findall(r"/releases/tag/([\w.-]+)", text)), {tag}, name)
        self.assertIn(f"/tree/{tag}/docs/scans", (ROOT / "docs/scans/README.md").read_text())
        self.assertIn(f"{REPO}/blob/{tag}/install.sh", guide)

        version, _, preview = tag[1:].partition("-preview.")
        if preview:
            self.assertTrue(fields["image"].startswith(f"Andantino-{version}-{preview}-"))
        else:
            self.assertEqual(fields["image"], f"Andantino-{version}.dmg")
            self.assertEqual(fields["dir"], f"Andantino-{version}")
        self.assertIn("~/Downloads/" + fields["dir"], guide)
        for key in ("sha1", "sha2", "whole"):
            self.assertRegex(fields[key], r"^[a-f0-9]{64}$")
        for i in (1, 2):
            part = fields["image"] + f".part0{i}"
            self.assertIn(fields["base"] + "/" + part, guide)
            self.assertIn(fields[f"sha{i}"] + " " + part, guide)
            self.assertTrue(0 < int(fields[f"size{i}"]) < 2**31)
        self.assertIn(fields["whole"] + " " + fields["image"], guide)
        if tag == "v0.2.0-preview.6":
            # The browser helper in the original release has its own immutable
            # hash. The current installer is free to change on main.
            self.assertIn("94a63b62a3e2904ed39fbea507f6efcde405491f60e0ec4d2824d8905984f55d", guide)
            self.assertEqual((fields["size1"], fields["size2"]), ("1183408772", "1183408771"))
            self.assertEqual(fields["sha1"], "c00c197126a3c0961b5edfaaf4f199179e1941cbcc7ff75140e9af6488cd3878")
            self.assertEqual(fields["sha2"], "424f174586ea706b702194ebd480897857937eee9a89767870b711bfb1940076")
            self.assertEqual(fields["whole"], "4c9829f1b643ad27f2cae56081d5cfad6cfbbdc5b097529aaa79d2caaf7190df")

    def test_primary_command_and_published_mac_version(self):
        command = "curl -fsSL https://raw.githubusercontent.com/sipyourdrink-ltd/andantino-community/main/install.sh | bash"
        installer = (ROOT / "install.sh").read_text()
        published = re.search(r"/releases/download/v([0-9]+\.[0-9]+\.[0-9]+)", installer).group(1)
        for name in ("README.md", "docs/install.md"):
            text = (ROOT / name).read_text()
            self.assertEqual(text.split("```sh\n")[1].splitlines()[0], command, name)
            self.assertNotRegex(text, r"(?:\d+\.\d+\.\d+|Preview) \(\d+\)")
            self.assertIn("0.2.0 Preview", text)
            self.assertIn(published, text)
            self.assertIn("Gatekeeper rejected", text)
        self.assertIn(f"The source version is **{VERSION}**", (ROOT / "README.md").read_text())
