"""The folder walk reads only files that resolve inside the chosen folder."""

import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "engine"))
with patch.dict(os.environ, {"KB_ROOT": tempfile.gettempdir()}):
    import kb_harvest as harvest


class WalkScopeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.folder = self.tmp / "Orchard"
        self.outside = self.tmp / "Elsewhere"
        self.folder.mkdir()
        self.outside.mkdir()

    def write(self, path, text="Orchard sunrise in the northern valley."):
        path.write_text(text)
        return path

    def walk(self, *roots):
        work = self.tmp / "work"
        harvest.phase_walk(list(roots), work, work / "candidates.jsonl", work / "skipped.jsonl")
        read = lambda name: [json.loads(line) for line in (work / name).read_text().splitlines()]
        found = {row["path"] for row in read("candidates.jsonl")}
        skips = {row["path"]: row["reason"] for row in read("skipped.jsonl")}
        self.log = (work / "skipped.jsonl").read_text()
        return found, skips

    def test_a_link_leaving_the_folder_is_skipped(self):
        target = self.write(self.outside / "far-file.txt")
        link = self.folder / "note.txt"
        link.symlink_to(target)
        found, skips = self.walk(self.folder)
        self.assertEqual(found, set())
        self.assertEqual(skips, {str(link): "symlink-outside-folder"})
        self.assertNotIn("far-file", self.log)

    def test_a_link_staying_in_the_folder_is_read(self):
        target = self.write(self.folder / "real.txt")
        link = self.folder / "alias.txt"
        link.symlink_to("real.txt")
        found, skips = self.walk(self.folder)
        self.assertEqual(found, {str(target), str(link)})
        self.assertEqual(skips, {})

    def test_a_chain_of_links_is_judged_by_where_it_ends(self):
        inside = self.write(self.folder / "real.txt")
        outside = self.write(self.outside / "far.txt")
        (self.folder / "in-2.txt").symlink_to(inside)
        (self.folder / "in-1.txt").symlink_to(self.folder / "in-2.txt")
        (self.outside / "hop.txt").symlink_to(outside)
        (self.folder / "out-1.txt").symlink_to(self.outside / "hop.txt")
        # Out of the folder and back in again ends inside.
        (self.outside / "back.txt").symlink_to(inside)
        (self.folder / "back-1.txt").symlink_to(self.outside / "back.txt")
        found, skips = self.walk(self.folder)
        self.assertEqual(found, {str(self.folder / name)
                                 for name in ("real.txt", "in-1.txt", "in-2.txt", "back-1.txt")})
        self.assertEqual(skips, {str(self.folder / "out-1.txt"): "symlink-outside-folder"})

    def test_a_broken_link_is_recorded(self):
        (self.folder / "gone.txt").symlink_to("missing.txt")
        (self.folder / "away.txt").symlink_to(self.outside / "missing.txt")
        (self.folder / "loop.txt").symlink_to("loop.txt")
        found, skips = self.walk(self.folder)
        self.assertEqual(found, set())
        self.assertEqual(skips, {str(self.folder / "gone.txt"): "stat:FileNotFoundError",
                                 str(self.folder / "loop.txt"): "stat:OSError",
                                 str(self.folder / "away.txt"): "symlink-outside-folder"})

    def test_a_folder_reached_through_a_link_keeps_its_own_files(self):
        self.write(self.folder / "real.txt")
        (self.folder / "alias.txt").symlink_to("real.txt")
        entry = self.tmp / "Shortcut"
        entry.symlink_to(self.folder, target_is_directory=True)
        found, skips = self.walk(entry)
        self.assertEqual(found, {str(entry / "real.txt"), str(entry / "alias.txt")})
        self.assertEqual(skips, {})

    def test_each_root_is_its_own_boundary(self):
        other = self.tmp / "Vineyard"
        other.mkdir()
        here = self.write(self.folder / "here.txt")
        there = self.write(other / "there.txt")
        (self.folder / "borrowed.txt").symlink_to(there)
        (other / "borrowed.txt").symlink_to(here)
        found, skips = self.walk(self.folder, other)
        self.assertEqual(found, {str(here), str(there)})
        self.assertEqual(skips, {str(self.folder / "borrowed.txt"): "symlink-outside-folder",
                                 str(other / "borrowed.txt"): "symlink-outside-folder"})

    def test_an_unreadable_subfolder_is_recorded(self):
        kept = self.write(self.folder / "real.txt")
        locked = self.folder / "Locked"
        locked.mkdir()
        self.write(locked / "hidden.txt")
        locked.chmod(0)
        self.addCleanup(locked.chmod, 0o700)
        found, skips = self.walk(self.folder)
        self.assertEqual(found, {str(kept)})
        self.assertEqual(skips, {str(locked): "unreadable-folder:PermissionError"})


if __name__ == "__main__":
    unittest.main()
