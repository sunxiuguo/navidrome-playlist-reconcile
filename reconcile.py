#!/usr/bin/env python3
"""Review old/current native Navidrome M3U exports and prepare non-destructive copies."""
from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import sys
import unicodedata


MAX_INPUT_BYTES = 64 * 1024 * 1024
ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,47}$")
AUDIO = {".aac", ".aiff", ".alac", ".ape", ".flac", ".m4a", ".mp3", ".mpc",
         ".ogg", ".opus", ".wav", ".wma", ".wv", ".dsf", ".dff"}


@dataclass(frozen=True)
class Track:
    path: PurePosixPath
    info: str | None = None


@dataclass(frozen=True)
class Playlist:
    name: str
    tracks: tuple[Track, ...]


def absolute_path(text: str) -> PurePosixPath:
    if (not isinstance(text, str) or not text.startswith("/") or text.startswith("//")
            or "\\" in text or any(unicodedata.category(c) in {"Cc", "Zl", "Zp"} for c in text)):
        raise ValueError("Only clean absolute Unix paths from native exports are supported")
    if any(part in {"", ".", ".."} for part in text.split("/")[1:]):
        raise ValueError("Path is not canonical")
    return PurePosixPath(text)


def read_regular(path: Path, suffixes: set[str]) -> bytes:
    # Trusted local operator chooses paths; don't follow symlink paths or open devices/FIFOs.
    path = path.absolute()
    if path.suffix.lower() not in suffixes or path.resolve(strict=True) != path:
        raise ValueError("Input must be a canonical non-symlink file with an expected extension")
    if not stat.S_ISREG(path.stat(follow_symlinks=False).st_mode):
        raise ValueError("Input must be a regular file")
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_INPUT_BYTES:
            raise ValueError("Input is not a regular file or exceeds the 64 MiB limit")
        data = handle.read(MAX_INPUT_BYTES + 1)
        if len(data) > MAX_INPUT_BYTES:
            raise ValueError("Input exceeds the 64 MiB limit")
        return data


def write_private(path: Path, contents: str):
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(contents)


def parse(path: Path, source_bytes: bytes | None = None) -> Playlist:
    # Read only explicitly supplied playlist exports; do not open the media.
    raw = (read_regular(path, {".m3u", ".m3u8"}) if source_bytes is None else source_bytes).decode("utf-8-sig")
    lines = [line.removesuffix("\r") for line in raw.split("\n")]
    if any(unicodedata.category(c) in {"Cc", "Zl", "Zp"} for line in lines for c in line):
        raise ValueError("Embedded controls or Unicode line separators are unsupported")
    if not lines or lines[0] != "#EXTM3U":
        raise ValueError(f"{path.name}: not a native Extended M3U export")
    name = None
    pending = None
    tracks = []
    for line in lines[1:]:
        if not line:
            continue
        if line.startswith("#PLAYLIST:"):
            if name is not None or tracks or pending is not None:
                raise ValueError("Unexpected duplicate or late playlist title")
            name = line[len("#PLAYLIST:"):]
            continue
        if line.startswith("#EXTINF:"):
            if pending is not None:
                raise ValueError("Two metadata lines before a track")
            pending = line
            continue
        if line.startswith("#"):
            raise ValueError(f"Unsupported playlist directive: {line.split(':', 1)[0]}")
        track = absolute_path(line)
        if track.suffix.lower() not in AUDIO:
            raise ValueError(f"Unsupported audio suffix {track.suffix!r}")
        tracks.append(Track(track, pending))
        pending = None
    if pending is not None or name is None:
        raise ValueError("Incomplete track metadata or missing #PLAYLIST")
    return Playlist(name, tuple(tracks))


def relative(track: Track, root: PurePosixPath) -> PurePosixPath:
    try:
        result = track.path.relative_to(root)
    except ValueError as exc:
        raise ValueError("Track is outside the declared library root") from exc
    if not result.parts:
        raise ValueError("Track is the library root")
    return result


def portable_key(path: PurePosixPath) -> str:
    # Conservative superset of Navidrome's case-insensitive, Unicode-normalized lookup.
    return unicodedata.normalize("NFC", path.as_posix()).casefold()


def inventory(root: Path) -> dict[str, list[PurePosixPath]]:
    if not root.is_dir() or root.is_symlink() or root.resolve() != root:
        raise ValueError("Current library root must be an existing canonical, non-symlink directory")
    by_key: dict[str, list[PurePosixPath]] = {}
    def fail_walk(error):
        raise error
    for base, dirs, filenames in os.walk(root, followlinks=False, onerror=fail_walk):
        # Never traverse a symlink. Exact files reached through symlinks are not eligible.
        dirs[:] = [d for d in dirs if not (Path(base) / d).is_symlink()]
        for fname in filenames:
            item = Path(base) / fname
            if item.suffix.lower() not in AUDIO or item.is_symlink() or not item.is_file():
                continue
            rel = PurePosixPath(item.relative_to(root).as_posix())
            by_key.setdefault(portable_key(rel), []).append(rel)
    return by_key


def occurrences(paths):
    seen = Counter()
    labels = []
    for path in paths:
        seen[path] += 1
        labels.append((path, seen[path]))
    return labels


def analyze(old: Playlist, current: Playlist, old_root: PurePosixPath,
            current_root: PurePosixPath, available, label: str):
    previous = [relative(t, old_root) for t in old.tracks]
    now = [relative(t, current_root) for t in current.tracks]
    before, after = Counter(previous), Counter(now)
    removed = before - after
    added = after - before
    old_seq, new_seq = occurrences(previous), occurrences(now)
    old_set, new_set = set(old_seq), set(new_seq)
    order_changed = [x for x in old_seq if x in new_set] != [x for x in new_seq if x in old_set]
    missing, ambiguous = [], []
    for path in dict.fromkeys(previous):
        matches = available.get(portable_key(path), [])
        if not matches:
            missing.append(path.as_posix())
        elif matches != [path]:
            # No case/Unicode "repair" and no guessing among collisions.
            ambiguous.append(path.as_posix())
    diff = previous != now
    digest = hashlib.sha256(json.dumps([p.as_posix() for p in previous], ensure_ascii=False,
                                        separators=(",", ":")).encode()).hexdigest()[:16]
    recovered_name = f"Recovered-{label}-{digest}"
    status = "identical" if not diff else ("blocked" if missing or ambiguous or not previous else "copy_ready")
    report = {
        "id": label, "old_name": old.name, "current_name": current.name,
        "old_count": len(previous), "current_count": len(now),
        "old_order": [p.as_posix() for p in previous],
        "current_order": [p.as_posix() for p in now],
        "removed_occurrences": {p.as_posix(): n for p, n in removed.items()},
        "added_occurrences": {p.as_posix(): n for p, n in added.items()},
        "common_occurrence_order_changed": order_changed,
        "missing_paths": missing, "ambiguous_or_nonexact_paths": ambiguous,
        "status": status, "file": recovered_name + ".m3u" if status == "copy_ready" else None,
        "blocked_empty_original": bool(diff and not previous),
    }
    if status != "copy_ready":
        return report, None
    # Native import honors #PLAYLIST and absolute paths; metadata is informational.
    # Keep duplicate occurrences and order, never auto-import or overwrite the originals.
    lines = ["#EXTM3U", "#PLAYLIST:" + recovered_name]
    for track, path in zip(old.tracks, previous):
        if track.info is not None:
            lines.append(track.info)
        lines.append((current_root / path).as_posix())
    return report, "\n".join(lines) + "\n"


def run(plan_path: Path, root: Path, output: Path):
    plan_path = plan_path.absolute()
    plan = json.loads(read_regular(plan_path, {".json"}).decode("utf-8"))
    if not isinstance(plan, dict) or set(plan) != {"old_library_root", "playlists"}:
        raise ValueError("Plan must have exactly old_library_root and playlists")
    old_root = absolute_path(plan["old_library_root"])
    current_root = absolute_path(str(root))
    # Output directory must be fresh and outside the auto-scanned library, including aliases.
    output = output.absolute()
    if output.resolve() != output:
        raise ValueError("Output must be canonical and not traverse a symlink")
    if output.is_relative_to(root) or root.is_relative_to(output):
        raise ValueError("Recovery output must be outside the media library, in a new directory")
    if output.exists():
        raise FileExistsError("Refusing to overwrite an existing recovery directory")
    entries = plan["playlists"]
    if not isinstance(entries, list) or not entries:
        raise ValueError("Plan requires a non-empty list of explicit old/current pairs")
    available = inventory(root)
    reports, pending, used = [], {}, set()
    for pair in entries:
        if not isinstance(pair, dict) or set(pair) != {"id", "old", "current"}:
            raise ValueError("Playlist pair must contain exactly id, old, current")
        label = pair["id"]
        if not isinstance(label, str) or not ID.fullmatch(label) or label.lower() in used:
            raise ValueError("Pair IDs must be unique, filesystem-safe identifiers")
        used.add(label.lower())
        if not all(isinstance(pair[key], str) and pair[key] for key in ("old", "current")):
            raise ValueError("Explicit export paths must be non-empty strings")
        old_file, current_file = [(plan_path.parent / pair[key]).absolute() for key in ("old", "current")]
        old_bytes, current_bytes = [read_regular(p, {".m3u", ".m3u8"}) for p in (old_file, current_file)]
        old, current = parse(old_file, old_bytes), parse(current_file, current_bytes)
        report, contents = analyze(old, current, old_root, current_root, available, label)
        report["old_export_sha256"] = hashlib.sha256(old_bytes).hexdigest()
        report["current_export_sha256"] = hashlib.sha256(current_bytes).hexdigest()
        reports.append(report)
        if contents is not None:
            report["recovery_sha256"] = hashlib.sha256(contents.encode("utf-8")).hexdigest()
            pending[report["file"]] = contents
    result = {"schema": 1, "playlists": reports,
              "limitation": "File presence is not Navidrome indexing; verify each import by re-export."}
    report_text = json.dumps(result, ensure_ascii=False, indent=2) + "\n"
    if len(report_text.encode("utf-8")) > MAX_INPUT_BYTES or any(
            len(contents.encode("utf-8")) > MAX_INPUT_BYTES for contents in pending.values()):
        raise ValueError("Prepared output exceeds 64 MiB; use smaller explicit batches")
    output.mkdir(mode=0o700, parents=False, exist_ok=False)
    # Exclusive writes and a final report make partial I/O failures visible. No original data changes.
    for name, contents in pending.items():
        write_private(output / name, contents)
    write_private(output / "report.json", report_text)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--plan", required=True, type=Path)
    parser.add_argument("--library-root", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    try:
        report = run(args.plan, args.library_root, args.out)
    except (ValueError, TypeError, OSError) as exc:
        print(f"Recovery preparation failed: {exc}", file=sys.stderr)
        return 2
    counts = Counter(item["status"] for item in report["playlists"])
    print(json.dumps(counts, sort_keys=True))
    return 1 if counts["blocked"] else 0


if __name__ == "__main__":
    sys.exit(main())
