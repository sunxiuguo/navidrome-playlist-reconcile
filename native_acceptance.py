#!/usr/bin/env python3
"""Isolated native v0.61.0 -> v0.65.0 synthetic recovery, no real server/database."""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import subprocess
import sys
import tarfile
import tempfile
import time

from reconcile import parse, run
from verify_recovery import verify

ARCHIVE_SHA256 = {
    "0.61.0": "6693da5b7d930c9ff60a7be719b8906ba0de6dff19fcf1023fed88feb23803b0",
    "0.65.0": "27a0509daa301c42a8e2b72acbec5152ac549b53f34f882eb48354c68ee7a3e8",
}


def extract(archive: Path, version: str, target: Path):
    data = archive.read_bytes()
    if hashlib.sha256(data).hexdigest() != ARCHIVE_SHA256[version]:
        raise ValueError(f"Wrong official v{version} archive digest")
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as bundle:
        members = [m for m in bundle.getmembers() if m.isfile() and Path(m.name).name == "navidrome"]
        if len(members) != 1:
            raise ValueError("Unexpected executable archive layout")
        target.write_bytes(bundle.extractfile(members[0]).read())
    target.chmod(0o700)


def start(binary, config, env, root, ready, synthetic_setup=False):
    # Development-only initial admin in an empty synthetic instance, never a real account.
    # Keep generated password only in this ephemeral child environment.
    env = dict(env)
    if synthetic_setup:
        env["ND_DEVAUTOCREATEADMINPASSWORD"] = secrets.token_urlsafe(24)
    log_path = root / "startup.log"
    with log_path.open("w+b") as log:
        process = subprocess.Popen([str(binary), "-c", str(config), "--nobanner"],
                                   env=env, cwd=root, stdout=log, stderr=subprocess.STDOUT)
        try:
            end = time.monotonic() + 30
            while time.monotonic() < end:
                if process.poll() is not None:
                    raise RuntimeError("Isolated native server exited before ready")
                if ready in log_path.read_text(encoding="utf-8", errors="replace"):
                    return
                time.sleep(0.25)
            raise RuntimeError("Isolated native server startup timeout")
        finally:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()


def acceptance(archive61: Path, archive65: Path):
    if sys.flags.optimize:
        raise ValueError("Native acceptance requires Python assertions (do not use -O)")
    with tempfile.TemporaryDirectory(prefix="navidrome-reconcile-native-") as d:
        root = Path(d).resolve()
        binaries = {}
        for version, archive in (("0.61.0", archive61), ("0.65.0", archive65)):
            executable = root / ("navidrome-" + version)
            extract(archive, version, executable)
            binaries[version] = executable
        lib, db61, db65, exports = [root / x for x in ("music", "db61", "db65", "exports")]
        lib.mkdir(); db61.mkdir(); exports.mkdir(); (root / "home").mkdir()
        env = {"PATH": os.environ["PATH"], "HOME": str(root / "home"),
               "LC_ALL": "C.UTF-8", "ND_ENABLEEXTERNALSERVICES": "false"}
        for label in ("A", "B", "C", "D"):
            subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "lavfi",
                            "-i", "anullsrc=r=44100:cl=mono", "-t", "1", "-metadata",
                            "title=Fixture_" + label, "-metadata", "artist=Fixture",
                            "-c:a", "flac", str(lib / (label + ".flac"))],
                           check=True, env=env, cwd=root, timeout=30)
        # All media are one-second generated silence; no recordings are used.
        def source(labels):
            (lib / "curated.m3u").write_text("#EXTM3U\n#PLAYLIST:Curated Fixture\n" +
                "".join(str(lib / (label + ".flac")) + "\n" for label in labels), encoding="utf-8")
        source(("A", "B", "A", "C"))
        media_hashes = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in lib.glob("*.flac")}
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        def config(name, database, legacy):
            path = root / name
            path.write_text(f'Address = "127.0.0.1"\nPort = {port}\nMusicFolder = "{lib}"\n'
                            f'DataFolder = "{database}"\nEnableExternalServices = false\n'
                            'AutoImportPlaylists = true\nDefaultPlaylistPublicVisibility = false\n' + ('ScanSchedule = "0"\n' if legacy else ""),
                            encoding="utf-8")
            return path
        conf61 = config("v61.toml", db61, True)
        conf65old = config("v65-before-migration.toml", db65, True)
        conf65 = config("v65.toml", db65, False)
        def command(ver, conf, *args, scanner=False):
            result = subprocess.run([str(binaries[ver]), "-c", str(conf), "--nobanner", *args],
                    env={**env, "ND_SCANNER_ENABLED": "true" if scanner else "false"},
                    cwd=root, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    text=True, timeout=60)
            return result.stdout
        start(binaries["0.61.0"], conf61, env, root, "Scan completed", synthetic_setup=True)
        old_list = json.loads(command("0.61.0", conf61, "pls", "list", "-f", "json"))
        assert len(old_list) == 1
        old_file = exports / "old.m3u"
        command("0.61.0", conf61, "pls", "-p", old_list[0]["id"], "-o", str(old_file))
        assert [t.path.name for t in parse(old_file).tracks] == ["A.flac", "B.flac", "A.flac", "C.flac"]
        # Simulate the reported upstream overwrite via the old native scanner, then migrate a copy.
        shutil.copytree(db61, db65)
        source(("C", "B", "D", "A"))
        command("0.61.0", conf65old, "scan", "--full", scanner=True)
        start(binaries["0.65.0"], conf65, {**env, "ND_SCANNER_ENABLED": "false"}, root,
              "Navidrome server is ready")
        before_path = exports / "before-list.json"
        before_path.write_text(command("0.65.0", conf65, "pls", "list", "-f", "json"))
        before = json.loads(before_path.read_text())
        assert len(before) == 1 and before[0]["name"] == "Curated Fixture"
        current_id = before[0]["id"]
        current_file = exports / "current.m3u"
        command("0.65.0", conf65, "pls", "-p", current_id, "-o", str(current_file))
        assert [t.path.name for t in parse(current_file).tracks] == ["C.flac", "B.flac", "D.flac", "A.flac"]
        plan = exports / "plan.json"
        plan.write_text(json.dumps({"old_library_root": str(lib), "playlists":
                [{"id": "fixture", "old": old_file.name, "current": current_file.name}]}))
        output = root / "recovery"
        report = run(plan, lib, output)["playlists"][0]
        assert report["removed_occurrences"] == {"A.flac": 1}
        assert report["added_occurrences"] == {"D.flac": 1} and report["common_occurrence_order_changed"]
        assert report["status"] == "copy_ready"
        source_before = (lib / "curated.m3u").read_bytes()
        imported = command("0.65.0", conf65, "pls", "import", "-u", before[0]["ownerName"], str(output / report["file"]))
        assert "4/4 tracks matched" in imported
        after_path = exports / "after-list.json"
        after_path.write_text(command("0.65.0", conf65, "pls", "list", "-f", "json"))
        after = json.loads(after_path.read_text())
        assert len(after) == 2
        recovery_id = next(row["id"] for row in after if row["id"] != current_id)
        post_current, post_recovered = exports / "post-current.m3u", exports / "post-recovered.m3u"
        command("0.65.0", conf65, "pls", "-p", current_id, "-o", str(post_current))
        command("0.65.0", conf65, "pls", "-p", recovery_id, "-o", str(post_recovered))
        receipt = verify(output / "report.json", "fixture", lib, before_path, after_path,
                         current_id, recovery_id, post_current, post_recovered)
        assert (lib / "curated.m3u").read_bytes() == source_before
        assert media_hashes == {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in lib.glob("*.flac")}
        print("NATIVE PASS: 0.61.0 old export -> 0.65.0 current -> new ID, 4/4 ordered tracks, duplicate A retained, original export + media/source M3U unchanged")
        print(json.dumps({key: value for key, value in receipt.items() if key not in {"current_id", "recovered_id"}}, indent=2))


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--archive61", required=True, type=Path)
    ap.add_argument("--archive65", required=True, type=Path)
    args = ap.parse_args()
    acceptance(args.archive61, args.archive65)
