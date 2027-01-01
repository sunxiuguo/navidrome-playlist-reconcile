# Try playlist reconciliation in five minutes

No Navidrome server, account, FFmpeg, or music files required. Run this **synthetic, compare-only** example from the repository root on Linux/macOS with Python 3.10+. It creates temporary empty placeholder files and two fictional exported playlists. Do not import them into a music server.

The former order is A B A C; today's order is C B D A. The extra occurrence of A and the original order are recoverable in a separately named copy. In the second scenario, an old track is missing and the tool must refuse to prepare a recovery copy.

```sh
python3 - <<'PY'
from pathlib import Path
import hashlib, json, subprocess, sys, tempfile

tool = Path("reconcile.py").resolve(strict=True)
def make_m3u(root, sequence, title):
    return "#EXTM3U\n#PLAYLIST:" + title + "\n" + "".join(
        f"{root}/{name}.flac\n" for name in sequence
    )
with tempfile.TemporaryDirectory(prefix="playlist-reconcile-demo-") as tmp:
    work = Path(tmp).resolve()
    for missing in (False, True):
        case = work / ("missing" if missing else "complete")
        media = case / "music"
        media.mkdir(parents=True)
        for name in ("a", "b", "c", "d"):
            if not (missing and name == "c"):
                (media / f"{name}.flac").touch()
        old = case / "old.m3u"
        current = case / "current.m3u"
        old.write_text(make_m3u("/old/music", "abac", "Before"))
        current.write_text(make_m3u(media, "cbda", "Now"))
        plan = case / "plan.json"
        plan.write_text(json.dumps({
            "old_library_root": "/old/music",
            "playlists": [{"id": "demo", "old": "old.m3u", "current": "current.m3u"}]
        }))
        inputs = [old, current, plan, *media.iterdir()]
        before = {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in inputs}
        out = case / "review"
        proc = subprocess.run([
            sys.executable, str(tool), "--plan", str(plan),
            "--library-root", str(media), "--out", str(out)
        ], check=False, capture_output=True, text=True)
        assert proc.returncode == int(missing), proc.stderr
        p = json.loads((out / "report.json").read_text())["playlists"][0]
        assert p["removed_occurrences"] == {"a.flac": 1}
        assert p["added_occurrences"] == {"d.flac": 1}
        assert p["common_occurrence_order_changed"] is True
        if missing:
            assert p["status"] == "blocked" and p["missing_paths"] == ["c.flac"]
            assert p["file"] is None and not list(out.glob("*.m3u"))
            print("MISSING: blocked, no recovery copy")
        else:
            assert p["status"] == "copy_ready"
            restored = (out / p["file"]).read_text().splitlines()
            order = [Path(line).stem for line in restored if line.startswith("/")]
            assert order == list("abac")
            print("COMPLETE: removed A x1, added D x1, order changed; copy A B A C")
        assert set(media.iterdir()) == set(inputs[3:])
        assert before == {p: hashlib.sha256(p.read_bytes()).hexdigest() for p in inputs}
        print("Original exports, plan and placeholders unchanged")
PY
```

Expected output:

```text
COMPLETE: removed A x1, added D x1, order changed; copy A B A C
Original exports, plan and placeholders unchanged
MISSING: blocked, no recovery copy
Original exports, plan and placeholders unchanged
```

The example cleans up its own temporary data. It proves only the local comparison/copy-preparation behavior. A real recovery requires **both** a suitable old Extended M3U export and the current native export, intact media paths, and the separate native import/re-export verification in [the README](README.md). File presence alone never proves that a server has indexed a track. If trying it with your own data, keep filenames, exports, reports and backups private; a description of whether comparison succeeded and which step was confusing is enough feedback.
