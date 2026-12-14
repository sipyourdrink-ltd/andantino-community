# Release names

For the next feature or fix release, use the marketing version as the only public version. For example, the next patch is **Andantino 0.2.1** with tag **v0.2.1**. Keep the internal build counter in CFBundleVersion. Increment it for each new build, even when the marketing version stays the same.

1. Set MARKETING_VERSION and CURRENT_PROJECT_VERSION in project.yml. Keep the checked-in Xcode project in sync.
2. Run `python3 tools/release_name.py` on macOS. Use its title and tag for the release. Use the same public version in About, the download instructions and the site. Derive new asset names and checksums from the new build. Keep published tags, files and versioned download links intact.
3. Verify the final bundle metadata and About panel. Keep the ad hoc signature and missing Apple notarization warning visible until the distributed build has a verified Developer ID signature and notarization. A version number does not establish either.

The naming tool only prints names. It never builds, tags or publishes anything.

Run `python3 -IB -m unittest discover -s tests -p test_release.py` to check the source version, MCP handshake and published download instructions. While preparing a new build, keep the installer and its instructions on the published release until the new image and its checksums are verified.
