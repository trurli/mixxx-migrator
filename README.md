# mixxx-migrator

[Deutsch: README.de.md](README.de.md) · [Français: README.fr.md](README.fr.md)

Synchronizes the Mixxx database (`mixxxdb.sqlite`) from machine B onto machine A.
The tool runs on **A**, takes a database file from **B** that has already been
synced (e.g. via Syncthing), rewrites the paths in the tables `directories` and
`track_locations` to the correct paths on A, and copies the result into the
settings folder of A. With `--reverse` the direction is swapped: the local
database is copied onto a central database file in a synced folder (e.g.
Dropbox/Syncthing), so changes can be pushed back after a session (see below).

Standard library only (Python >= 3.11, `tomllib`). Runs on **Linux, macOS and
Windows** (lock via `fcntl`/`msvcrt`, process check via `/proc` / `pgrep` /
Windows Toolhelp snapshot).

Localized in **English, German and French**: via `--lang en|de|fr`, the config key
`language`, or the `LANG`/`LC_MESSAGES`/`LC_ALL` environment variable.

The default `settings_dir` is platform-specific: `~/.mixxx` on Linux,
`~/Library/Application Support/Mixxx` on macOS, `%LOCALAPPDATA%\Mixxx` on Windows.

## Example

Minimal call — only `--source-db` is required (the settings folder defaults to
the platform-specific Mixxx folder, see above):

```bash
python3 mixxx-migrator.py --source-db /path/to/synced/mixxxdb.sqlite
```

For anything beyond that (custom settings folder, backup count, path mapping,
checks, ...), see Configuration below, or copy `mixxx-migrator.example.toml` to
one of the config search paths.

## Prerequisite

**Mixxx must not be running while this tool runs** — Mixxx overwrites the
database on exit and would undo the sync. By default the tool checks whether a
process named `mixxx` is running and aborts with exit code 6 (`--force` skips
the check).

## Workflow

1. **mtime check** (default on, exit code 8): the file to be overwritten must
   not be newer than the incoming file, otherwise it contains unsynced changes.
   Forward: the local DB must not be newer than `--source-db`. Reverse: the
   central file must not be newer than the local DB.
2. Check whether a `mixxx` process is running (default on, exit code 6 if yes).
3. The target DB `<settings_dir>/<db_filename>` on A is opened read-only; the
   correct target paths (`SELECT directory FROM directories`) and the schema
   version are read from it.
4. The source DB (B) is opened read-only; schema version and source directories
   are read. **If the schema versions (`mixxx.schema.version`) do not match,
   the tool aborts (exit code 5).**
5. The path mapping source -> target is computed (auto-detect or explicit
   `path_map`).
5. A consistent working copy of the source DB is created; inside one
   transaction the following are rewritten:
   - `directories.directory`
   - `track_locations.directory` and `track_locations.location`
     (`location = directory || <sep> || filename`)
   - `LibraryHashes.directory_path`
   - the `location`/`analyze_path` columns of the foreign-library tables
     (`itunes_library`, `traktor_library`, `rhythmbox_library`,
     `rekordbox_library`, `serato_library`), if those tables exist and are
     populated (`<old directory><sep><rest>` -> `<new directory><sep><rest>`)
   Afterwards `PRAGMA integrity_check` (must be `ok`) and a comparison of
   `PRAGMA foreign_key_check` before/after the rewrite (must not introduce new
   violations).
6. **File existence check** (default on, exit code 7 if files are missing; forward
   mode only): every rewritten `track_locations.location` is checked against the
   local filesystem — the music must already be synced (e.g. via Syncthing).
7. A backup of the existing target DB is written to
   `<settings_dir>/backups/<db_filename>.<UTC timestamp>.bak`; the oldest
   backups are deleted until only `keep_backups` remain.
8. The working copy is moved atomically (`os.replace`) to the target location.

The file sync of the music and the DB from B to A (e.g. Syncthing) is **not**
part of this tool.

## Safety checks and --force

By default the tool aborts on the first failed safety check:

| Check | Exit code | Skipped by `--force` |
|---|---|---|
| mtime: file to be overwritten must not be newer than the incoming file | 8 | yes |
| schema versions of source and target must match | 5 | yes |
| no `mixxx` process may be running | 6 | yes |
| all rewritten track files must exist locally (forward mode only) | 7 | yes |

`--force` (config: `force = true`) skips all four checks. Structural errors
(missing files, ambiguous path mapping, lock, `integrity_check`, FK regression)
are never bypassed, and neither is the explicit pin `expected_schema_version`.
The mtime check is always on and can only be skipped with `--force`; it relies
on the sync tool preserving modification times (Syncthing does, Dropbox not
reliably) and on synchronized machine clocks.

Since 2.0.0 the individual check switches (`--allow-schema-mismatch`,
`--no-check-mixxx-running`, `--no-check-files-exist`, `--allow-missing-files`
and their config keys) no longer exist — use `--force`.

## Reverse sync: central database in a synced folder

If the database file itself lives in a folder that is synced between machines
(Dropbox, Syncthing, ...), you can push your local changes back after a session:

```bash
python3 mixxx-migrator.py --reverse --source-db /path/to/synced/mixxxdb.sqlite
```

`--reverse` swaps source and target of the copy: the local database
(`<settings_dir>/<db_filename>`) is copied over the central file. A backup is
written to `backups/` next to the central file and only the last
`keep_backups` are kept. No paths are rewritten and no file-existence check
is performed — the central file is only a transport file between machines.
On the next machine a normal forward sync adjusts the paths again for that
machine:

```
machine A: forward sync -> Mixxx session -> --reverse
machine B: forward sync -> Mixxx session -> --reverse
...
```

Note: after a reverse sync the central file contains the paths of the machine
that synced last. A forward sync on another machine must therefore be able to
map those paths: with one directory on each side the automatic 1:1 mapping
applies; otherwise add a `path_map` entry for the source paths on the
receiving machine. Never open the central file directly with Mixxx.

## Configuration

All options can be set in a TOML file and overridden via CLI:

```bash
python3 mixxx-migrator.py --config mixxx-migrator.toml
# or directly:
python3 mixxx-migrator.py --source-db /path/to/B/mixxxdb.sqlite --settings-dir ~/.mixxx
```

**Config search order**: 1. `--config PATH` (must exist, otherwise exit code 2),
2. `./mixxx-migrator.toml` in the current working directory,
3. user config dir: `$XDG_CONFIG_HOME/mixxx-migrator/mixxx-migrator.toml` or
   `~/.config/mixxx-migrator/mixxx-migrator.toml` (POSIX),
   `%%APPDATA%%\mixxx-migrator\mixxx-migrator.toml` (Windows).
If no config file is found, defaults + CLI arguments are used. The loaded file
is printed as `Config file: ...`.

See `mixxx-migrator.example.toml` for all options:

| Option | Default | Meaning |
|---|---|---|
| `language` | `auto` | message language: `en`, `de`, `fr`, or `auto` (from `LANG` env) |
| `settings_dir` | platform-specific (see above) | Mixxx settings folder on A |
| `db_filename` | `mixxxdb.sqlite` | database file name in the settings folder |
| `source_db` | – (required) | database from machine B |
| `keep_backups` | `5` | number of backups to keep |
| `dry_run` | `false` | only show, write nothing |
| `reverse` | `false` | copy the local DB over the central `--source-db` file, backup next to it (paths are adjusted at the next forward sync) |
| `expected_schema_version` | – | required schema version of both DBs (not bypassed by `force`) |
| `force` | `false` | skip all safety checks (mtime, schema mismatch, file existence, mixxx running) |
| `path_map` | `{}` | explicit prefix mappings `"<old>" = "<new>"`, longest prefix wins |

### Automatic mapping

Without `path_map`, the mapping is automatic: exactly 1 directory on each side
-> 1:1; exactly 1 on A -> all B directories map there; exactly 1 on B -> maps
to the first (alphabetically sorted) A directory. With several directories on
both sides and no `path_map`, the tool aborts with exit code 3.

## Exit codes

| Code | Meaning |
|---|---|
| 0 | success |
| 2 | config/path error (missing files, invalid options) |
| 3 | path mapping not unique (path_map needed) |
| 4 | database error (settings/directories missing, integrity_check, FK regression) |
| 5 | schema version mismatch |
| 6 | Mixxx is still running (check enabled) |
| 7 | track files missing locally (existence check enabled) |
| 8 | target file is newer than the source file (mtime check) |
| 9 | target file could not be replaced (locked/open, e.g. WinError 5 on Windows) |

## Tests

```bash
python3 -m pytest tests/ -v
```

The tests use `example-data/mixxxdb.sqlite` as the database from B and build
target DBs in temporary directories.

## License

Copyright (C) 2026 Jakob Steltner.

This program is free software: you can redistribute it and/or modify it under
the terms of the GNU General Public License as published by the Free Software
Foundation, either version 3 of the License, or (at your option) any later
version. See [LICENSE](LICENSE) for the full text.

This program is distributed in the hope that it will be useful, but WITHOUT
ANY WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS
FOR A PARTICULAR PURPOSE. See the GNU General Public License for more details.
