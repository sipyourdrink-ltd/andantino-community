"""Print the public name and tag from Xcode settings without creating a release."""
import json
from pathlib import Path
import re
import subprocess

ROOT = Path(__file__).resolve().parents[1]


def names(project):
    configs = [
        obj
        for obj in project["objects"].values()
        if obj.get("isa") == "XCBuildConfiguration"
        and obj.get("buildSettings", {}).get("PRODUCT_BUNDLE_IDENTIFIER") == "com.sipyourdrink.andantino"
    ]
    if not {"Debug", "Release"} <= {obj.get("name") for obj in configs}:
        raise ValueError("Expected Debug and Release configurations for Andantino")
    versions = {
        (obj["buildSettings"].get("MARKETING_VERSION"), obj["buildSettings"].get("CURRENT_PROJECT_VERSION"))
        for obj in configs
    }
    if len(versions) != 1:
        raise ValueError("Expected the same version and build in all Andantino configurations")
    (version, build), = versions
    if not re.fullmatch(r"(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}", str(version)):
        raise ValueError("Expected a plain major.minor.patch version")
    if not re.fullmatch(r"[1-9][0-9]*", str(build)):
        raise ValueError("Expected a positive integer build number")
    return {"title": f"Andantino {version}", "tag": f"v{version}"}


if __name__ == "__main__":
    path = ROOT / "Andantino.xcodeproj/project.pbxproj"
    data = subprocess.check_output(["/usr/bin/plutil", "-convert", "json", "-o", "-", path])
    print(json.dumps(names(json.loads(data))))
