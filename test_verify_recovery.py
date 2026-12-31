import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from verify_recovery import verify


class NativeVerifyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.before = self.root / "before.json"; self.after = self.root / "after.json"
        self.current = self.root / "current.m3u"; self.copy = self.root / "copy.m3u"
        self.report = self.root / "report.json"
        self.original = {"id": "current", "name": "Current", "ownerId": "owner", "public": False}
        self.recovered = {"id": "new", "name": "Recovered-fixture", "ownerId": "owner", "public": False}
        self.before.write_text(json.dumps([self.original]))
        self.after.write_text(json.dumps([self.original, self.recovered]))
        self.current.write_bytes(b"#EXTM3U\n#PLAYLIST:Current\n/music/B.flac\n")
        self.copy.write_bytes(b"#EXTM3U\n#PLAYLIST:Recovered-fixture\n/music/A.flac\n/music/A.flac\n/music/B.flac\n")
        self.report.write_text(json.dumps({"schema": 1, "playlists": [{"id": "fixture",
            "status": "copy_ready", "file": "Recovered-fixture.m3u", "current_name": "Current",
            "current_export_sha256": hashlib.sha256(self.current.read_bytes()).hexdigest(),
            "old_order": ["A.flac", "A.flac", "B.flac"]}]}))

    def tearDown(self):
        self.tmp.cleanup()

    def check(self):
        return verify(self.report, "fixture", Path("/music"), self.before, self.after,
                      "current", "new", self.current, self.copy)

    def test_pass(self):
        self.assertEqual(self.check()["tracks"], 3)

    def test_native_dropped_duplicate_is_failure(self):
        self.copy.write_bytes(b"#EXTM3U\n#PLAYLIST:Recovered-fixture\n/music/A.flac\n/music/B.flac\n")
        with self.assertRaises(ValueError):
            self.check()

    def test_sequence_change_is_failure(self):
        self.copy.write_bytes(b"#EXTM3U\n#PLAYLIST:Recovered-fixture\n/music/B.flac\n/music/A.flac\n/music/A.flac\n")
        with self.assertRaises(ValueError):
            self.check()

    def test_overwritten_original_is_failure(self):
        self.current.write_bytes(b"#EXTM3U\n#PLAYLIST:Current\n/music/A.flac\n")
        with self.assertRaises(ValueError):
            self.check()

    def test_same_id_already_present(self):
        self.before.write_text(json.dumps([self.original, self.recovered]))
        with self.assertRaises(ValueError):
            self.check()

    def test_public_recovery_is_rejected(self):
        self.after.write_text(json.dumps([self.original, {**self.recovered, "public": True}]))
        with self.assertRaises(ValueError):
            self.check()

    def test_owner_mismatch(self):
        self.after.write_text(json.dumps([self.original, {**self.recovered, "ownerId": "other"}]))
        with self.assertRaises(ValueError):
            self.check()


if __name__ == "__main__":
    unittest.main()
