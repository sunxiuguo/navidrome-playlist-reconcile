#!/usr/bin/env python3
"""Verify native re-exports and list snapshots after importing a prepared copy."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sys

from reconcile import absolute_path, parse, relative, read_regular


def by_id(path: Path):
    rows = json.loads(read_regular(path, {".json"}).decode("utf-8"))
    if not isinstance(rows, list):
        raise ValueError("Native playlist listing must be a JSON array")
    result = {}
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("id"), str) or row["id"] in result:
            raise ValueError("Native playlist listing has missing or duplicate IDs")
        result[row["id"]] = row
    return result


def verify(report_path: Path, pair: str, root: Path, before_list: Path, after_list: Path,
           original_id: str, recovered_id: str, post_current: Path, post_recovered: Path):
    report = json.loads(read_regular(report_path, {".json"}).decode("utf-8"))
    if not isinstance(report, dict) or report.get("schema") != 1 or not isinstance(report.get("playlists"), list):
        raise ValueError("Unsupported preparation report")
    if not all(isinstance(row, dict) for row in report["playlists"]):
        raise ValueError("Malformed preparation report")
    matches = [row for row in report["playlists"] if row.get("id") == pair]
    if len(matches) != 1 or matches[0]["status"] != "copy_ready":
        raise ValueError("Pair does not have a prepared recovery copy")
    entry = matches[0]
    before, after = by_id(before_list), by_id(after_list)
    if original_id == recovered_id or original_id not in before or original_id not in after:
        raise ValueError("Current playlist identity is not preserved")
    if recovered_id in before or recovered_id not in after:
        raise ValueError("Recovery playlist must have a new identity")
    # Existing list entries must not disappear or change their native list-visible metadata.
    if any(after.get(key) != value for key, value in before.items()):
        raise ValueError("An existing playlist's list-visible metadata changed")
    if before[original_id].get("name") != entry["current_name"]:
        raise ValueError("Original ID does not match the current export's name")
    copy_name = Path(entry["file"]).stem
    if after[recovered_id].get("name") != copy_name:
        raise ValueError("Native recovery name does not match the prepared copy")
    if before[original_id].get("ownerId") != after[recovered_id].get("ownerId"):
        raise ValueError("Recovered copy owner differs from the current playlist owner")
    if after[recovered_id].get("public") is not False:
        raise ValueError("Recovered playlist must be private; review server visibility before import")
    current_bytes = read_regular(post_current, {".m3u", ".m3u8"})
    if hashlib.sha256(current_bytes).hexdigest() != entry["current_export_sha256"]:
        raise ValueError("Current playlist re-export changed")
    restored = parse(post_recovered)
    current_root = absolute_path(str(root))
    if restored.name != copy_name or [relative(t, current_root).as_posix() for t in restored.tracks] != entry["old_order"]:
        raise ValueError("Recovered playlist does not preserve the old exact sequence and duplicates")
    return {"pair": pair, "current_id": original_id, "recovered_id": recovered_id,
            "tracks": len(restored.tracks), "current_export_unchanged": True,
            "existing_playlist_list_rows_unchanged": True, "recovery_is_private": True,
            "recovery_order_and_duplicates_match": True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("report", "library-root", "before-list", "after-list", "post-current", "post-recovered"):
        parser.add_argument("--" + name, required=True, type=Path)
    for name in ("pair", "original-id", "recovered-id"):
        parser.add_argument("--" + name, required=True)
    a = parser.parse_args()
    try:
        result = verify(a.report, a.pair, a.library_root, a.before_list, a.after_list,
                        a.original_id, a.recovered_id, a.post_current, a.post_recovered)
    except (ValueError, KeyError, TypeError, OSError) as exc:
        print(f"Verification failed: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
