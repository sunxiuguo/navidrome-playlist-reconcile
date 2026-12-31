import hashlib
import json
import os
import stat
from pathlib import Path, PurePosixPath
import tempfile
import unittest

from reconcile import Playlist, Track, absolute_path, analyze, inventory, parse, portable_key, read_regular, run


def pl(*paths):
    return Playlist("fixture", tuple(Track(PurePosixPath(path), "#EXTINF:1,fixture") for path in paths))


class ReconciliationTests(unittest.TestCase):
    def setUp(self):
        self.old = PurePosixPath("/old")
        self.current = PurePosixPath("/current")
        self.available = {portable_key(PurePosixPath(i)): [PurePosixPath(i)] for i in
                          ["a.flac", "b.flac", "c.flac", "d.flac"]}

    def compare(self, old, current):
        return analyze(pl(*old), pl(*current), self.old, self.current, self.available, "test")

    def test_duplicate_and_reorder(self):
        r, output = self.compare(["/old/a.flac", "/old/b.flac", "/old/a.flac", "/old/c.flac"],
                                 ["/current/c.flac", "/current/b.flac", "/current/d.flac", "/current/a.flac"])
        self.assertEqual(r["removed_occurrences"], {"a.flac": 1})
        self.assertEqual(r["added_occurrences"], {"d.flac": 1})
        self.assertTrue(r["common_occurrence_order_changed"])
        self.assertEqual(output.count("/current/a.flac\n"), 2)
        self.assertEqual([l for l in output.splitlines() if l.startswith("/")],
                         ["/current/a.flac", "/current/b.flac", "/current/a.flac", "/current/c.flac"])

    def test_identical_after_root_mapping(self):
        r, out = self.compare(["/old/a.flac"], ["/current/a.flac"])
        self.assertEqual(r["status"], "identical")
        self.assertIsNone(out)

    def test_missing_exact_old_track_blocks_full_copy(self):
        r, out = self.compare(["/old/no.flac"], ["/current/a.flac"])
        self.assertEqual(r["status"], "blocked")
        self.assertEqual(r["missing_paths"], ["no.flac"])
        self.assertIsNone(out)

    def test_case_collision_is_not_guessed(self):
        self.available["a.flac"].append(PurePosixPath("A.flac"))
        r, out = self.compare(["/old/a.flac"], [])
        self.assertEqual(r["ambiguous_or_nonexact_paths"], ["a.flac"])
        self.assertIsNone(out)

    def test_unicode_case_nonexact_is_blocked(self):
        self.available["a.flac"] = [PurePosixPath("A.flac")]
        r, out = self.compare(["/old/a.flac"], [])
        self.assertEqual(r["status"], "blocked")
        self.assertIsNone(out)

    def test_empty_recovery_not_imported(self):
        r, out = self.compare([], ["/current/a.flac"])
        self.assertTrue(r["blocked_empty_original"])
        self.assertIsNone(out)

    def test_outside_old_root(self):
        with self.assertRaises(ValueError):
            self.compare(["/old-other/a.flac"], [])

    def test_bad_paths(self):
        for path in ("http://x/a.flac", "file:///a.flac", "../a.flac", "/old/../a.flac",
                     "/old//a.flac", "/old/a\\a.flac", "//server/file.flac", "/old/a\x00.flac"):
            with self.subTest(path=path), self.assertRaises(ValueError):
                absolute_path(path)

    def test_parser_extended_native(self):
        p = parse(Path("unused"), b"\xef\xbb\xbf#EXTM3U\r\n#PLAYLIST:Named\r\n#EXTINF:1,Name\r\n/old/a.flac\r\n")
        self.assertEqual(p.name, "Named")
        self.assertEqual(p.tracks[0].info, "#EXTINF:1,Name")

    def test_unicode_separator_does_not_create_two_tracks(self):
        for separator in ("\u0085", "\u2028", "\u2029", "\v", "\r"):
            data = ("#EXTM3U\n#PLAYLIST:x\n/old/a.flac" + separator + "/old/b.flac\n").encode("utf-8")
            with self.subTest(separator=separator), self.assertRaises(ValueError):
                parse(Path("unused"), data)

    def test_regular_input_rejects_symlink_fifo_and_wrong_suffix(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory).resolve()
            fixture = root / "input.m3u"; fixture.write_text("#EXTM3U\n#PLAYLIST:x\n")
            linked = root / "linked.m3u"; linked.symlink_to(fixture)
            fifo = root / "fifo.m3u"; os.mkfifo(fifo)
            wrong = root / "wrong.txt"; wrong.write_text("fixture")
            for path in (linked, fifo, wrong):
                with self.subTest(path=path), self.assertRaises(ValueError):
                    read_regular(path, {".m3u"})
            self.assertEqual(read_regular(fixture, {".m3u"}), fixture.read_bytes())

    def test_reject_remote_album_directive(self):
        with self.assertRaises(ValueError):
            parse(Path("unused"), b"#EXTM3U\n#PLAYLIST:x\n#EXTALBUMARTURL:https://example.com/a\n/old/a.flac\n")

    def test_no_silent_unsupported_format(self):
        for blob in (b"/old/a.flac\n", b"#EXTM3U\n#PLAYLIST:x\n#EXTINF:1,missing\n",
                     b"#EXTM3U\n#PLAYLIST:x\n#PLAYLIST:y\n", b"#EXTM3U\n#PLAYLIST:x\n/old/a.txt\n"):
            with self.subTest(blob=blob), self.assertRaises(ValueError):
                parse(Path("unused"), blob)

    def test_batch_exclusive_write_and_hash(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d).resolve()
            lib = root / "media"
            lib.mkdir()
            (lib / "a.flac").write_bytes(b"synthetic placeholder")
            old = root / "old.m3u"; now = root / "new.m3u"
            old.write_text("#EXTM3U\n#PLAYLIST:Old\n/old/a.flac\n/old/a.flac\n")
            now.write_text("#EXTM3U\n#PLAYLIST:Now\n")
            plan = root / "plan.json"
            plan.write_text(json.dumps({"old_library_root": "/old",
                "playlists": [{"id": "one", "old": old.name, "current": now.name}]}))
            originals = (old.read_bytes(), now.read_bytes(), (lib / "a.flac").read_bytes())
            output = root / "out"
            result = run(plan, lib, output)
            rec = result["playlists"][0]
            data = (output / rec["file"]).read_bytes()
            self.assertEqual(stat.S_IMODE(output.stat().st_mode), 0o700)
            self.assertEqual(stat.S_IMODE((output / rec["file"]).stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE((output / "report.json").stat().st_mode), 0o600)
            self.assertEqual(hashlib.sha256(data).hexdigest(), rec["recovery_sha256"])
            self.assertEqual(parse(output / rec["file"]).tracks[0].path, PurePosixPath(str(lib / "a.flac")))
            self.assertEqual(len(parse(output / rec["file"]).tracks), 2)
            self.assertEqual(originals, (old.read_bytes(), now.read_bytes(), (lib / "a.flac").read_bytes()))
            with self.assertRaises(FileExistsError):
                run(plan, lib, output)
            with self.assertRaises(ValueError):
                run(plan, lib, lib / "out")
            alias = root / "alias"; alias.symlink_to(root, target_is_directory=True)
            with self.assertRaises(ValueError):
                run(plan, lib, alias / "other")
            plan.write_text(json.dumps({"old_library_root": "/old", "playlists":
                [{"id": "X", "old": old.name, "current": now.name},
                 {"id": "x", "old":old.name,"current":now.name}]}))
            with self.assertRaises(ValueError):
                run(plan, lib, root / "dupe")
            self.assertFalse((root / "dupe").exists())

    def test_symlinks_not_inventory(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d).resolve()
            lib = root / "lib"; lib.mkdir()
            external = root / "external"; external.mkdir()
            (external / "a.flac").write_bytes(b"x")
            (lib / "link.flac").symlink_to(external / "a.flac")
            (lib / "dir").symlink_to(external, target_is_directory=True)
            self.assertEqual(inventory(lib), {})


if __name__ == "__main__":
    unittest.main()
