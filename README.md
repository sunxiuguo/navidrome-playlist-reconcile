# Playlist Reconcile for Navidrome

**Keep the edited playlist and today's library.** Compare older and current native Navidrome playlist exports, review occurrence-level additions/removals and changes in order, and prepare separately named recovery copies. Verify the recovery by exporting from Navidrome again.

[The original report](https://github.com/navidrome/navidrome/issues/6847) describes curated playlist edits lost after a rescan/upgrade. The maintainer explained that an old backup is necessary to recover those edits; Navidrome 0.65 helps prevent later overwrites but cannot reconstruct already-lost data. Navidrome already has native playlist import and export; this tool adds **comparison, conservative path checks, recovery copy preparation and post-import verification**, not another exporter or a database restoration tool.

**New to the tool?** [Try the five-minute, compare-only example](QUICKSTART.md) with fictional playlists and no server or music files.

## Scope / safety

- Requires an older **native Extended M3U export** containing the prior edits and a current native export. Without preserved old data, there is nothing to recover.
- Runs locally with Python 3.10+, standard library only. Use a trusted local plan: it reads explicitly selected regular .m3u/.m3u8 exports and .json plans/list snapshots (each up to 64 MiB) and lists ordinary files under the explicitly specified current media root. It does not read audio or connect to Navidrome, and never modifies media or source playlists or imports into Navidrome itself. Do not give it database files, configuration or sensitive documents. This is not a sandbox for hostile filesystem races.
- Linux/Unix server paths, one old and one current library root per plan. The relative file paths must match exactly. Existing target root and filesystem spellings must be canonical. Missing, symlinked, case/Unicode-ambiguous and unsupported paths block the entire recovery copy for that playlist; no missing tracks are silently discarded. Unsupported extended directives, embedded Unicode line separators/control characters and non-native formats are refused. Literal LF in a filename cannot be distinguished from a line boundary in a native export and is unsupported. Empty old playlists are flagged rather than auto-prepared.
- The native importer can still miss a file that's present on disk but not indexed. Do not treat file presence or an import's exit code as proof. Re-export and verify the actual track order and duplicates before using the copy.
- The report lists filenames locally. The new output directory and files are created owner-only (0700/0600); symlinked paths are refused. Do not share reports, database backups or music without reviewing their contents.

## Workflow: export, compare, recover, verify

1. Export the old playlist from the **matching old Navidrome version and an isolated copy of a backup**, with its scanner disabled. Preserve the untouched original backup. An old backup may hold credentials and other personal data: keep it on your own system. Use the official [v0.61.0](https://github.com/navidrome/navidrome/tree/v0.61.0) CLI's `pls list -f json` and `pls -p FULL_ID -o old.m3u`. Export the current playlist by full ID with your installed native CLI. In v0.65.0 the compatibility form `pls -p FULL_ID -o current.m3u` is still supported. Use new export filenames; don't overwrite earlier exports. Consult official configuration documentation for your environment.
2. Create a plan next to the exports. Explicitly identify matching old/current playlists; names and IDs may change during a migration. Do not infer matches solely from names.

   ```json
   {
     "old_library_root": "/old/music",
     "playlists": [
       {"id": "curated", "old": "old.m3u", "current": "current.m3u"}
     ]
   }
   ```

   Use distinct IDs and files for multiple playlists. Run:

   ```sh
   python reconcile.py --plan plan.json --library-root /srv/music --out /srv/recovery/new-review-001
   ```

   The output directory must be new, its parent must exist and it must be outside the media root (not a parent or descendant of it). Each `report.json` entry distinguishes identical/blocked/copy_ready, shows exact relative old/current ordered lists including repeats, multiset changes, order of surviving occurrences, and the export/expected-copy hashes. For each eligible changed playlist there is a new `Recovered-<id>-<digest>.m3u`. Paths are absolute under the actual destination media root. A blocked pair has no recovery file. If the resulting report or a recovery file would exceed 64 MiB, divide the work into smaller explicit batches. Exit 1 means at least one blocked pair (other ready copies may exist), exit 2 is refusal/error (an I/O failure can leave incomplete new output; don't import from it).
3. Start from a backup before changing a live server. Review the report: if anything is missing or ambiguous, fix the source/path issue first. With Navidrome **v0.65.0**, first explicitly verify that the server's `DefaultPlaylistPublicVisibility` is **false** (or use a private isolated instance). The import visibility follows the server default, not the original playlist. Do not import if private visibility cannot be assured; this tool does not change your server settings. Save its current native before-list output outside the music root with `navidrome pls list -f json` (use your normal configuration flags). If you have verified the path is fresh, outside **all** auto-scanned library roots and has never been imported, import a selected recovery file to the same owner with native `navidrome pls import -u OWNER /absolute/path/to/Recovered-....m3u`. **Do not use --sync** or reuse any existing playlist's path. Verify the tool reports all tracks matched; don't import a blocked or partial result. This creates a separate playlist, not a merge or replacement. Native behavior tested only in an isolated v0.65.0 instance.
4. Save the after-list JSON to a new file. Re-export **both** the original current playlist by its full current ID and the new recovery playlist by its distinct full ID. Run:

   ```sh
   python verify_recovery.py --report /srv/recovery/new-review-001/report.json \
     --pair curated --library-root /srv/music \
     --before-list before.json --after-list after.json \
     --original-id CURRENT_FULL_ID --recovered-id NEW_FULL_ID \
     --post-current after-original.m3u --post-recovered after-recovered.m3u
   ```

   A success checks a new native ID, same owner, private recovery visibility, unchanged existing list-visible IDs/metadata, unchanged current playlist export bytes, exact old track order and duplicates. It does not prove all unrelated playlist track contents are unchanged (those would require separate original exports). Differences fail verification; retain both playlists and review before deleting or editing anything.

## Actual synthetic test

The developer tests use the real Linux amd64 Navidrome release binaries, four generated one-second silent FLAC files, isolated temporary databases and loopback only, not a real music library or user account. The native v0.61.0 scanner imports an M3U containing **A B A C** and exports the prior curated order. On a copy, a changed source **C B D A** is rescanned with v0.61.0, then the copy is migrated with v0.65.0. The tool reports one removed A occurrence, one added D occurrence and changed common occurrence order. v0.65.0 imports the recovery as a distinct new playlist: all four tracks match, re-exported order is **A B A C**, the current original **C B D A** is untouched, recovery remains private, and the generated audio/source M3U bytes are unchanged.

Run the unit suite:

```sh
python -m unittest -v
```

Run the isolated native acceptance using two official archives downloaded from [v0.61.0](https://github.com/navidrome/navidrome/releases/tag/v0.61.0) and [v0.65.0](https://github.com/navidrome/navidrome/releases/tag/v0.65.0), Linux amd64:

```sh
python native_acceptance.py --archive61 navidrome_0.61.0_linux_amd64.tar.gz \
  --archive65 navidrome_0.65.0_linux_amd64.tar.gz
```

Requires FFmpeg and a Linux amd64 environment with localhost networking. Archive SHA-256 is pinned and checked before extracting only the executable. The harness creates and removes its isolated fixture; the native dev-user credentials are synthetic, randomized and disposable, never reused. The application code itself needs neither Navidrome nor FFmpeg for comparison.

No actual reporter playlist, third-party library, customer information, production server, or copyrighted recordings were used. No affiliation with Navidrome. No claims of user adoption or guaranteed recovery.

## License

MIT. The independent implementation does not vendor Navidrome source or binaries.
