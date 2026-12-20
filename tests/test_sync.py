# Copyright (C) 2026 Jakob Steltner
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>.

import os
import shutil
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
TOOL = REPO / "mixxx-migrator.py"
EXAMPLE = REPO / "example-data" / "mixxxdb.sqlite"

SRC_DIR_B = "/example/music"
DST_DIR_A = "/home/test/Music"


def run_tool(*args, force=True, lang="en", env=None, cwd=None):
    """Runs the tool. By default --force is passed (all safety checks off)
    and English is set, so the tests are independent of the system state;
    force=False turns the checks on."""
    cmd = [sys.executable, str(TOOL)]
    if force:
        cmd.append("--force")
    if lang:
        cmd += ["--lang", lang]
    cmd += [str(a) for a in args]
    return subprocess.run(cmd, capture_output=True, text=True, env=env, cwd=cwd)


def toml_escape(value):
    """Escapes a value for a TOML basic string (double the backslashes)."""
    return str(value).replace("\\", "\\\\")


def user_config_env(base):
    """Env in which the tool's user config directory points to base (platform-specific)."""
    env = dict(os.environ)
    if os.name == "nt":
        env["APPDATA"] = str(base)
    else:
        env["XDG_CONFIG_HOME"] = str(base)
    return env


def make_dst_db(path, directory=DST_DIR_A, schema_version="40"):
    """Minimal target DB on A: settings (schema version) + directories."""
    if path.exists():
        path.unlink()
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE settings (name TEXT UNIQUE NOT NULL, value TEXT, "
        "locked INTEGER DEFAULT 0, hidden INTEGER DEFAULT 0)"
    )
    for key in ("mixxx.schema.version", "mixxx.schema.last_used_version"):
        conn.execute("INSERT INTO settings(name, value) VALUES (?, ?)", (key, schema_version))
    conn.execute("INSERT INTO settings(name, value) VALUES ('mixxx.schema.min_compatible_version', '3')")
    conn.execute("CREATE TABLE directories (directory TEXT UNIQUE)")
    conn.execute("INSERT INTO directories(directory) VALUES (?)", (directory,))
    conn.commit()
    conn.close()
    # fixed old mtime so the mtime check (target must not be newer than source)
    # does not trigger in the tests - source is a fresh copy of the example
    os.utime(path, (1_700_000_000, 1_700_000_000))


def add_second_directory(src_db, directory="/other/lib"):
    conn = sqlite3.connect(src_db)
    conn.execute("INSERT INTO directories(directory) VALUES (?)", (directory,))
    conn.execute(
        "INSERT INTO track_locations(location, filename, directory) VALUES (?, ?, ?)",
        (f"{directory}/a.mp3", "a.mp3", directory),
    )
    conn.commit()
    conn.close()


@pytest.fixture
def src_db(tmp_path):
    p = tmp_path / "src" / "mixxxdb.sqlite"
    p.parent.mkdir()
    shutil.copy2(EXAMPLE, p)
    return p


@pytest.fixture
def dst_env(tmp_path):
    settings = tmp_path / "settings"
    settings.mkdir()
    dst = settings / "mixxxdb.sqlite"
    make_dst_db(dst)
    return settings, dst


def query(db, sql, params=()):
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        return conn.execute(sql, params).fetchall()
    finally:
        conn.close()


def test_sync_1_to_1(dst_env, src_db):
    settings, dst = dst_env
    r = run_tool("--source-db", src_db, "--settings-dir", settings)
    assert r.returncode == 0, r.stderr

    assert query(dst, "SELECT directory FROM directories") == [(DST_DIR_A,)]
    # LibraryHashes.directory_path was rewritten as well
    assert query(dst, "SELECT directory_path FROM LibraryHashes") == [(DST_DIR_A,)]
    rows = query(dst, "SELECT location, filename, directory FROM track_locations")
    assert len(rows) == 121
    for location, filename, directory in rows:
        assert directory == DST_DIR_A
        assert location == f"{DST_DIR_A}/{filename}"
    # library.location/track_analysis.track_id remain unchanged IDs
    lib = query(dst, "SELECT COUNT(*) FROM library")
    assert lib[0][0] > 0
    assert query(dst, "PRAGMA integrity_check") == [("ok",)]
    # Backup wurde angelegt
    backups = list((settings / "backups").glob("mixxxdb.sqlite.*.bak"))
    assert len(backups) == 1


def test_dry_run_changes_nothing(dst_env, src_db):
    settings, dst = dst_env
    before = dst.read_bytes()
    r = run_tool("--source-db", src_db, "--settings-dir", settings, "--dry-run")
    assert r.returncode == 0, r.stderr
    assert "Dry-Run" in r.stdout
    assert dst.read_bytes() == before
    assert not (settings / "backups").exists() or not list((settings / "backups").glob("*.bak"))


def test_schema_mismatch_aborts(dst_env, src_db, tmp_path):
    settings, dst = dst_env
    make_dst_db(dst, schema_version="39")  # Ziel-DB auf anderem Schema-Stand
    before = dst.read_bytes()
    r = run_tool("--source-db", src_db, "--settings-dir", settings, force=False)
    assert r.returncode == 5
    assert "Schema mismatch" in r.stderr
    assert dst.read_bytes() == before
    assert not (settings / "backups").exists()


def test_expected_schema_version(dst_env, src_db):
    settings, dst = dst_env
    r = run_tool("--source-db", src_db, "--settings-dir", settings,
                 "--expected-schema-version", "41", force=False)
    assert r.returncode == 5
    r = run_tool("--source-db", src_db, "--settings-dir", settings,
                 "--expected-schema-version", "40", "--dry-run", force=False)
    assert r.returncode == 0, r.stderr


def test_force_allows_schema_mismatch(dst_env, src_db):
    settings, dst = dst_env
    make_dst_db(dst, schema_version="39")
    r = run_tool("--source-db", src_db, "--settings-dir", settings)  # --force default
    assert r.returncode == 0, r.stderr


def test_backup_rotation(dst_env, src_db):
    settings, dst = dst_env
    for _ in range(3):
        r = run_tool("--source-db", src_db, "--settings-dir", settings,
                     "--keep-backups", "2")
        assert r.returncode == 0, r.stderr
    backups = sorted((settings / "backups").glob("mixxxdb.sqlite.*.bak"))
    assert len(backups) == 2


def test_ambiguous_mapping_aborts(dst_env, src_db):
    settings, dst = dst_env
    add_second_directory(src_db)
    # Target also has two directories -> auto-mapping ambiguous
    conn = sqlite3.connect(dst)
    conn.execute("INSERT INTO directories(directory) VALUES ('/home/test/Other')")
    conn.commit()
    conn.close()
    before = dst.read_bytes()
    r = run_tool("--source-db", src_db, "--settings-dir", settings)
    assert r.returncode == 3
    assert "path_map" in r.stderr
    assert dst.read_bytes() == before


def test_explicit_path_map_longest_prefix_wins(dst_env, src_db):
    settings, dst = dst_env
    add_second_directory(src_db)
    r = run_tool(
        "--source-db", src_db, "--settings-dir", settings,
        "--path-map", f"{SRC_DIR_B}={DST_DIR_A}",
        "--path-map", "/other/lib=/home/test/Other",
        "--path-map", "/data=/should-not-win",
    )
    assert r.returncode == 0, r.stderr
    dirs = [row[0] for row in query(dst, "SELECT DISTINCT directory FROM track_locations")]
    assert sorted(dirs) == sorted([DST_DIR_A, "/home/test/Other"])
    loc = query(dst, "SELECT location FROM track_locations WHERE filename = 'a.mp3'")
    assert loc == [("/home/test/Other/a.mp3",)]


def test_idempotent(dst_env, src_db):
    settings, dst = dst_env
    assert run_tool("--source-db", src_db, "--settings-dir", settings).returncode == 0
    first = query(dst, "SELECT location, directory FROM track_locations ORDER BY id")
    assert run_tool("--source-db", src_db, "--settings-dir", settings).returncode == 0
    second = query(dst, "SELECT location, directory FROM track_locations ORDER BY id")
    assert first == second


def test_missing_source_db(dst_env, tmp_path):
    settings, _ = dst_env
    r = run_tool("--source-db", tmp_path / "gibts-nicht.sqlite", "--settings-dir", settings)
    assert r.returncode == 2


def test_missing_target_db(src_db, tmp_path):
    settings = tmp_path / "leer"
    settings.mkdir()
    r = run_tool("--source-db", src_db, "--settings-dir", settings)
    assert r.returncode == 2


def test_config_file(dst_env, src_db, tmp_path):
    settings, dst = dst_env
    cfg = tmp_path / "config.toml"
    cfg.write_text(
        f'settings_dir = "{toml_escape(settings)}"\n'
        f'source_db = "{toml_escape(src_db)}"\n'
        f'keep_backups = 3\n'
        f'[path_map]\n'
        f'"{SRC_DIR_B}" = "{DST_DIR_A}"\n'
    )
    r = run_tool("--config", cfg)
    assert r.returncode == 0, r.stderr
    assert query(dst, "SELECT directory FROM directories") == [(DST_DIR_A,)]


def test_config_explicit_missing_aborts(tmp_path):
    r = run_tool("--config", tmp_path / "gibts-nicht.toml")
    assert r.returncode == 2
    assert "not found" in r.stderr


def test_config_search_cwd(dst_env, src_db, tmp_path):
    settings, dst = dst_env
    (tmp_path / "mixxx-migrator.toml").write_text(
        f'settings_dir = "{toml_escape(settings)}"\nsource_db = "{toml_escape(src_db)}"\n'
    )
    r = run_tool(cwd=tmp_path)  # no --config -> CWD wins
    assert r.returncode == 0, r.stderr
    assert "mixxx-migrator.toml" in r.stdout
    assert query(dst, "SELECT directory FROM directories") == [(DST_DIR_A,)]


def test_config_search_user_dir(dst_env, src_db, tmp_path):
    settings, dst = dst_env
    xdg = tmp_path / "xdg"
    (xdg / "mixxx-migrator").mkdir(parents=True)
    user_cfg = xdg / "mixxx-migrator" / "mixxx-migrator.toml"
    user_cfg.write_text(f'settings_dir = "{toml_escape(settings)}"\nsource_db = "{toml_escape(src_db)}"\n')
    empty_cwd = tmp_path / "leer"
    empty_cwd.mkdir()
    env = user_config_env(xdg)
    r = run_tool(cwd=empty_cwd, env=env)
    assert r.returncode == 0, r.stderr
    assert str(user_cfg) in r.stdout


def test_config_cwd_beats_user_dir(dst_env, src_db, tmp_path):
    settings, dst = dst_env
    xdg = tmp_path / "xdg"
    (xdg / "mixxx-migrator").mkdir(parents=True)
    (xdg / "mixxx-migrator" / "mixxx-migrator.toml").write_text(
        f'settings_dir = "/nonexistent"\nsource_db = "{toml_escape(src_db)}"\n'
    )
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    cwd_cfg = cwd / "mixxx-migrator.toml"
    cwd_cfg.write_text(f'settings_dir = "{toml_escape(settings)}"\nsource_db = "{toml_escape(src_db)}"\n')
    env = user_config_env(xdg)
    r = run_tool(cwd=cwd, env=env)
    assert r.returncode == 0, r.stderr
    assert str(cwd_cfg) in r.stdout


@pytest.fixture
def fake_mixxx(tmp_path):
    """Starts a process whose file name is 'mixxx' (copy of sleep). POSIX only."""
    if os.name != "posix":
        pytest.skip("fake process via sleep copy only on POSIX")
    sleep = shutil.which("sleep")
    if sleep is None:
        pytest.skip("sleep binary not found")
    exe = tmp_path / "mixxx"
    shutil.copy(sleep, exe)
    proc = subprocess.Popen([str(exe), "60"])
    try:
        yield proc
    finally:
        proc.kill()
        proc.wait()


def test_mixxx_running_aborts_by_default(dst_env, src_db, fake_mixxx):
    settings, dst = dst_env
    before = dst.read_bytes()
    r = run_tool("--source-db", src_db, "--settings-dir", settings, force=False)
    assert r.returncode == 6
    assert "Mixxx is still running" in r.stderr
    assert dst.read_bytes() == before
    assert not (settings / "backups").exists()


def test_force_skips_mixxx_running_check(dst_env, src_db, fake_mixxx):
    settings, dst = dst_env
    r = run_tool("--force", "--source-db", src_db, "--settings-dir", settings, force=False)
    assert r.returncode == 0, r.stderr
    assert query(dst, "SELECT directory FROM directories") == [(DST_DIR_A,)]


def test_check_mixxx_not_running_unit(monkeypatch):
    m = import_tool()

    monkeypatch.setattr(m, "find_mixxx_pids", lambda: [])
    m.check_mixxx_not_running()  # kein Fehler

    monkeypatch.setattr(m, "find_mixxx_pids", lambda: [123, 456])
    with pytest.raises(m.SyncError) as exc:
        m.check_mixxx_not_running()
    assert exc.value.code == 6


def test_language_german_cli(dst_env, src_db):
    settings, dst = dst_env
    make_dst_db(dst, schema_version="39")
    r = run_tool("--source-db", src_db, "--settings-dir", settings, lang="de", force=False)
    assert r.returncode == 5
    assert "Schema-Mismatch" in r.stderr


def test_language_german_from_env(dst_env, src_db):
    settings, dst = dst_env
    make_dst_db(dst, schema_version="39")
    env = dict(os.environ)
    env["LANG"] = "de_DE.UTF-8"
    env.pop("LC_ALL", None)
    env.pop("LC_MESSAGES", None)
    r = run_tool("--source-db", src_db, "--settings-dir", settings, lang=None, env=env, force=False)
    assert r.returncode == 5
    assert "Schema-Mismatch" in r.stderr


def test_language_english_from_env(dst_env, src_db):
    settings, dst = dst_env
    make_dst_db(dst, schema_version="39")
    env = dict(os.environ)
    env["LANG"] = "en_US.UTF-8"
    env.pop("LC_ALL", None)
    env.pop("LC_MESSAGES", None)
    r = run_tool("--source-db", src_db, "--settings-dir", settings, lang=None, env=env, force=False)
    assert r.returncode == 5
    assert "Schema mismatch" in r.stderr


def test_language_french_cli(dst_env, src_db):
    settings, dst = dst_env
    make_dst_db(dst, schema_version="39")
    r = run_tool("--source-db", src_db, "--settings-dir", settings, lang="fr", force=False)
    assert r.returncode == 5
    assert "Incompatibilité de schéma" in r.stderr


def test_language_french_from_env(dst_env, src_db):
    settings, dst = dst_env
    make_dst_db(dst, schema_version="39")
    env = dict(os.environ)
    env["LANG"] = "fr_FR.UTF-8"
    env.pop("LC_ALL", None)
    env.pop("LC_MESSAGES", None)
    r = run_tool("--source-db", src_db, "--settings-dir", settings, lang=None, env=env, force=False)
    assert r.returncode == 5
    assert "Incompatibilité de schéma" in r.stderr


def make_music_files(src_db, music_dir):
    """Creates empty files under music_dir for all track_locations of the source DB."""
    conn = sqlite3.connect(f"file:{src_db}?mode=ro", uri=True)
    rows = conn.execute("SELECT location FROM track_locations").fetchall()
    conn.close()
    for (loc,) in rows:
        (music_dir / Path(loc).name).touch()
    return len(rows)


def test_files_exist_ok(dst_env, src_db, tmp_path):
    settings, dst = dst_env
    music = tmp_path / "music"
    music.mkdir()
    n = make_music_files(src_db, music)
    make_dst_db(dst, directory=str(music))
    r = run_tool("--source-db", src_db, "--settings-dir", settings, force=False)
    assert r.returncode == 0, r.stderr
    assert f"Checked {n} track_locations" in r.stdout
    assert query(dst, "SELECT directory FROM directories") == [(str(music),)]


def test_files_missing_aborts(dst_env, src_db, tmp_path):
    settings, dst = dst_env
    music = tmp_path / "music"
    music.mkdir()
    make_music_files(src_db, music)
    # remove one file -> existence check must abort
    victim = next(music.iterdir())
    victim.unlink()
    make_dst_db(dst, directory=str(music))
    before = dst.read_bytes()
    r = run_tool("--source-db", src_db, "--settings-dir", settings, force=False)
    assert r.returncode == 7
    assert "do not exist" in r.stderr
    assert dst.read_bytes() == before
    assert not (settings / "backups").exists()


def test_force_skips_missing_files(dst_env, src_db, tmp_path):
    """With --force the file-existence check is skipped entirely."""
    settings, dst = dst_env
    music = tmp_path / "music"
    music.mkdir()
    make_music_files(src_db, music)
    next(music.iterdir()).unlink()
    make_dst_db(dst, directory=str(music))
    r = run_tool("--source-db", src_db, "--settings-dir", settings)  # --force default
    assert r.returncode == 0, r.stderr


def test_dry_run_reports_missing_files(dst_env, src_db, tmp_path):
    settings, dst = dst_env
    music = tmp_path / "music"
    music.mkdir()
    make_dst_db(dst, directory=str(music))  # no files -> all missing
    r = run_tool("--source-db", src_db, "--settings-dir", settings,
                 "--dry-run", force=False)
    assert r.returncode == 0, r.stderr
    assert "do not exist" in r.stdout
    assert not (settings / "backups").exists()


def test_version():
    r = run_tool("--version", force=False)
    assert r.returncode == 0
    m = import_tool()
    out_major = r.stdout.strip().rsplit(" ", 1)[-1].split(".")[0]
    assert out_major == m.VERSION.split(".")[0]


def test_help_localized():
    r_en = run_tool("--help", lang="en", force=False)
    assert "Sync a Mixxx database" in r_en.stdout
    r_de = run_tool("--help", lang="de", force=False)
    assert "Mixxx-Datenbank von Rechner B" in r_de.stdout
    r_fr = run_tool("--help", lang="fr", force=False)
    assert "base de données Mixxx de la machine B" in r_fr.stdout


def test_message_catalogs_have_same_keys():
    m = import_tool()
    keys = set(m.MESSAGES["en"])
    for lang, catalog in m.MESSAGES.items():
        assert set(catalog) == keys, f"catalog {lang!r} differs from 'en'"


def import_tool():
    """Loads the tool as a module (file name with hyphen -> importlib)."""
    import importlib.util

    spec = importlib.util.spec_from_file_location("mixxx_migrator", TOOL)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_default_settings_dir(monkeypatch, tmp_path):
    m = import_tool()
    assert m.default_settings_dir(os_name="posix", platform="linux") == "~/.mixxx"
    assert m.default_settings_dir(os_name="posix", platform="darwin") == "~/Library/Application Support/Mixxx"
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    assert m.default_settings_dir(os_name="nt", platform="win32") == str(tmp_path / "Mixxx")


def test_detect_separator(tmp_path):
    m = import_tool()
    db = tmp_path / "t.sqlite"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE directories (directory TEXT UNIQUE)")
    conn.execute("INSERT INTO directories VALUES (?)", ("C:\\Music\\Lib",))
    assert m.detect_separator(conn) == "\\"
    conn.execute("UPDATE directories SET directory = '/home/test/Music'")
    assert m.detect_separator(conn) == "/"
    conn.close()


def test_backslash_paths_windows_style(dst_env, src_db):
    """DBs with backslash paths (Windows style) -> location is built with '\\'."""
    settings, dst = dst_env
    make_dst_db(dst, directory="C:\\Music\\Lib")
    conn = sqlite3.connect(src_db)
    conn.execute("UPDATE directories SET directory = replace(directory, '/', '\\')")
    conn.execute("UPDATE LibraryHashes SET directory_path = replace(directory_path, '/', '\\')")
    conn.execute(
        "UPDATE track_locations SET directory = replace(directory, '/', '\\'), "
        "location = replace(location, '/', '\\')"
    )
    conn.commit()
    conn.close()
    r = run_tool("--source-db", src_db, "--settings-dir", settings)
    assert r.returncode == 0, r.stderr
    assert query(dst, "SELECT directory FROM directories") == [("C:\\Music\\Lib",)]
    assert query(dst, "SELECT directory_path FROM LibraryHashes") == [("C:\\Music\\Lib",)]
    rows = query(dst, "SELECT location, filename, directory FROM track_locations")
    assert len(rows) == 121
    for location, filename, directory in rows:
        assert location == directory + "\\" + filename


# ---------------------------------------------------------------------------
# Reverse sync (--reverse): local DB is copied onto the central DB in the sync
# folder (with backup next to the central file)
# ---------------------------------------------------------------------------


def dump_db(db):
    """Full SQL dump for content comparison of two DBs."""
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        return "\n".join(conn.iterdump())
    finally:
        conn.close()


@pytest.fixture
def central_db(tmp_path):
    """Central DB in the 'sync folder' (copy of the example)."""
    p = tmp_path / "sync" / "mixxxdb.sqlite"
    p.parent.mkdir()
    shutil.copy2(EXAMPLE, p)
    return p


@pytest.fixture
def local_env(tmp_path):
    """Machine A: settings folder with local DB (copy of the example)."""
    settings = tmp_path / "settingsA"
    settings.mkdir()
    local = settings / "mixxxdb.sqlite"
    shutil.copy2(EXAMPLE, local)
    return settings, local


def test_reverse_copies_local_over_central(local_env, central_db):
    settings, local = local_env
    before_local = local.read_bytes()
    r = run_tool("--reverse", "--source-db", central_db, "--settings-dir", settings)
    assert r.returncode == 0, r.stderr
    assert "Reverse mode" in r.stdout
    # central DB now has the same content as the local DB (incl. the local paths)
    assert dump_db(central_db) == dump_db(local)
    assert query(central_db, "SELECT directory FROM directories") == [(SRC_DIR_B,)]
    assert query(central_db, "PRAGMA integrity_check") == [("ok",)]
    # local DB unchanged
    assert local.read_bytes() == before_local
    # backup is next to the central file
    backups = list((central_db.parent / "backups").glob("mixxxdb.sqlite.*.bak"))
    assert len(backups) == 1
    # lock file next to the central file, no work copy left behind
    assert Path(str(central_db) + ".mixxx-migrator.lock").exists()
    assert not list(central_db.parent.glob(".*.work.*"))


def test_reverse_dry_run_writes_nothing(local_env, central_db):
    settings, _ = local_env
    before = central_db.read_bytes()
    r = run_tool("--reverse", "--dry-run", "--source-db", central_db, "--settings-dir", settings)
    assert r.returncode == 0, r.stderr
    assert "Dry-Run" in r.stdout
    assert central_db.read_bytes() == before
    assert not (central_db.parent / "backups").exists()


def test_reverse_schema_mismatch_aborts(local_env, central_db):
    settings, _ = local_env
    conn = sqlite3.connect(central_db)
    conn.execute("UPDATE settings SET value = '39' WHERE name = 'mixxx.schema.version'")
    conn.commit()
    conn.close()
    # reset mtime so the mtime check does not trigger before the schema check
    os.utime(central_db, (1_700_000_000, 1_700_000_000))
    before = central_db.read_bytes()
    r = run_tool("--reverse", "--source-db", central_db, "--settings-dir", settings, force=False)
    assert r.returncode == 5
    assert "Schema mismatch" in r.stderr
    assert central_db.read_bytes() == before
    assert not (central_db.parent / "backups").exists()


def test_reverse_missing_central_db(local_env, tmp_path):
    settings, _ = local_env
    r = run_tool("--reverse", "--source-db", tmp_path / "sync" / "nix.sqlite",
                 "--settings-dir", settings)
    assert r.returncode == 2
    assert "Central database not found" in r.stderr


def test_reverse_missing_local_db(central_db, tmp_path):
    settings = tmp_path / "leer"
    settings.mkdir()
    r = run_tool("--reverse", "--source-db", central_db, "--settings-dir", settings)
    assert r.returncode == 2
    assert "Local database not found" in r.stderr


def test_reverse_skips_file_check(local_env, central_db):
    """In reverse mode no file-existence check is done (central paths do not
    exist on this machine) - even with checks enabled."""
    settings, _ = local_env
    r = run_tool("--reverse", "--source-db", central_db, "--settings-dir", settings,
                 force=False)
    assert r.returncode == 0, r.stderr


def test_reverse_idempotent(local_env, central_db):
    settings, local = local_env
    for _ in range(2):
        r = run_tool("--reverse", "--source-db", central_db, "--settings-dir", settings)
        assert r.returncode == 0, r.stderr
    assert dump_db(central_db) == dump_db(local)
    assert len(list((central_db.parent / "backups").glob("*.bak"))) == 2


def test_reverse_backup_rotation(local_env, central_db):
    settings, _ = local_env
    for _ in range(3):
        r = run_tool("--reverse", "--source-db", central_db, "--settings-dir", settings,
                     "--keep-backups", "2")
        assert r.returncode == 0, r.stderr
    assert len(list((central_db.parent / "backups").glob("*.bak"))) == 2


def test_reverse_then_forward_on_next_machine(local_env, central_db, dst_env):
    """Workflow: A backwards onto the central DB; B forwards from the central DB."""
    settings_a, _ = local_env
    r = run_tool("--reverse", "--source-db", central_db, "--settings-dir", settings_a)
    assert r.returncode == 0, r.stderr
    # central DB now contains the paths of A
    assert query(central_db, "SELECT directory FROM directories") == [(SRC_DIR_B,)]
    # machine B: normal forward sync from the central DB (auto-mapping 1:1)
    settings_b, dst_b = dst_env
    r = run_tool("--source-db", central_db, "--settings-dir", settings_b)
    assert r.returncode == 0, r.stderr
    assert query(dst_b, "SELECT directory FROM directories") == [(DST_DIR_A,)]
    rows = query(dst_b, "SELECT location, directory FROM track_locations")
    assert len(rows) == 121
    for location, directory in rows:
        assert directory == DST_DIR_A
        assert location == f"{DST_DIR_A}/{Path(location).name}"


def test_reverse_via_config(local_env, central_db, tmp_path):
    settings, local = local_env
    cfg = tmp_path / "config.toml"
    cfg.write_text(f'settings_dir = "{toml_escape(settings)}"\nsource_db = "{toml_escape(central_db)}"\nreverse = true\n')
    r = run_tool("--config", cfg)
    assert r.returncode == 0, r.stderr
    assert dump_db(central_db) == dump_db(local)


def test_no_reverse_overrides_config(dst_env, central_db, tmp_path):
    """reverse = true in the config, but --no-reverse on the CLI -> forward sync."""
    settings, dst = dst_env
    cfg = tmp_path / "config.toml"
    cfg.write_text(f'settings_dir = "{toml_escape(settings)}"\nsource_db = "{toml_escape(central_db)}"\nreverse = true\n')
    r = run_tool("--config", cfg, "--no-reverse")
    assert r.returncode == 0, r.stderr
    assert query(dst, "SELECT directory FROM directories") == [(DST_DIR_A,)]
    # central DB was only read, not overwritten
    assert query(central_db, "SELECT directory FROM directories") == [(SRC_DIR_B,)]


def test_reverse_mixxx_running_aborts(local_env, central_db, fake_mixxx):
    settings, _ = local_env
    before = central_db.read_bytes()
    r = run_tool("--reverse", "--source-db", central_db, "--settings-dir", settings,
                 force=False)  # checks on by default
    assert r.returncode == 6
    assert "Mixxx is still running" in r.stderr
    assert central_db.read_bytes() == before
    assert not (central_db.parent / "backups").exists()


# ---------------------------------------------------------------------------
# mtime check (exit code 8) and --force
# ---------------------------------------------------------------------------


def test_mtime_forward_target_newer_aborts(dst_env, src_db):
    """Forward: local target DB newer than source -> abort with exit 8."""
    settings, dst = dst_env
    future = time.time() + 3600
    os.utime(dst, (future, future))
    before = dst.read_bytes()
    r = run_tool("--source-db", src_db, "--settings-dir", settings, force=False)
    assert r.returncode == 8
    assert "is newer than" in r.stderr
    assert dst.read_bytes() == before
    assert not (settings / "backups").exists()


def test_mtime_forward_source_newer_ok(dst_env, src_db, tmp_path):
    settings, dst = dst_env
    music = tmp_path / "music"
    music.mkdir()
    make_music_files(src_db, music)
    make_dst_db(dst, directory=str(music))
    now = time.time()
    os.utime(src_db, (now + 3600, now + 3600))  # source newer -> sync allowed
    os.utime(dst, (now - 3600, now - 3600))
    r = run_tool("--source-db", src_db, "--settings-dir", settings, force=False)
    assert r.returncode == 0, r.stderr


def test_mtime_equal_mtime_ok(dst_env, src_db):
    """Equal mtimes -> sync allowed (dry-run, so the file check does not trigger)."""
    settings, dst = dst_env
    same = 1_700_000_000
    os.utime(src_db, (same, same))
    os.utime(dst, (same, same))
    r = run_tool("--source-db", src_db, "--settings-dir", settings, "--dry-run", force=False)
    assert r.returncode == 0, r.stderr


def test_force_skips_mtime_check(dst_env, src_db):
    settings, dst = dst_env
    future = time.time() + 3600
    os.utime(dst, (future, future))  # target newer, but --force (default in run_tool)
    r = run_tool("--source-db", src_db, "--settings-dir", settings)
    assert r.returncode == 0, r.stderr


def test_mtime_reverse_central_newer_aborts(local_env, central_db):
    """Reverse: central file newer than local DB -> abort with exit 8."""
    settings, local = local_env
    now = time.time()
    os.utime(central_db, (now + 3600, now + 3600))
    os.utime(local, (now, now))
    before = central_db.read_bytes()
    r = run_tool("--reverse", "--source-db", central_db, "--settings-dir", settings,
                 force=False)
    assert r.returncode == 8
    assert "is newer than" in r.stderr
    assert central_db.read_bytes() == before
    assert not (central_db.parent / "backups").exists()


def test_mtime_reverse_local_newer_ok(local_env, central_db):
    """Reverse: local DB newer than central -> normal case, sync allowed."""
    settings, local = local_env
    now = time.time()
    os.utime(local, (now + 3600, now + 3600))
    os.utime(central_db, (now, now))
    r = run_tool("--reverse", "--source-db", central_db, "--settings-dir", settings,
                 force=False)
    assert r.returncode == 0, r.stderr
    assert dump_db(central_db) == dump_db(local)


def test_force_in_config_allows_schema_mismatch(dst_env, src_db, tmp_path):
    settings, dst = dst_env
    make_dst_db(dst, schema_version="39")
    cfg = tmp_path / "config.toml"
    cfg.write_text(f'settings_dir = "{toml_escape(settings)}"\nsource_db = "{toml_escape(src_db)}"\nforce = true\n')
    r = run_tool("--config", cfg, force=False)  # force comes from the config
    assert r.returncode == 0, r.stderr


def test_deploy_retries_on_permission_error(monkeypatch, tmp_path):
    """WinError 5 (file locked) is retried; on success the target is replaced."""
    m = import_tool()
    work = tmp_path / ".db.work.1"
    work.write_bytes(b"new")
    target = tmp_path / "mixxxdb.sqlite"
    target.write_bytes(b"old")

    real_replace = os.replace
    calls = {"n": 0}

    def flaky(a, b):
        calls["n"] += 1
        if calls["n"] < 3:
            raise PermissionError(5, "Access denied")
        return real_replace(a, b)

    monkeypatch.setattr(m.os, "replace", flaky)
    monkeypatch.setattr(m.time, "sleep", lambda s: None)
    m.deploy(work, target)
    assert target.read_bytes() == b"new"
    assert calls["n"] == 3


def test_deploy_raises_sync_error_when_locked(monkeypatch, tmp_path):
    """Persistent lock -> SyncError with exit code 9, target and work file untouched."""
    m = import_tool()
    work = tmp_path / ".db.work.1"
    work.write_bytes(b"new")
    target = tmp_path / "mixxxdb.sqlite"
    target.write_bytes(b"old")

    def always_locked(a, b):
        raise PermissionError(5, "Access denied")

    monkeypatch.setattr(m.os, "replace", always_locked)
    monkeypatch.setattr(m.time, "sleep", lambda s: None)
    with pytest.raises(m.SyncError) as exc:
        m.deploy(work, target)
    assert exc.value.code == m.EXIT_DEPLOY == 9
    assert target.read_bytes() == b"old"
    assert work.exists()


def test_run_closes_db_handles_before_deploy(monkeypatch, dst_env, src_db):
    """run() must close the read-only connections before deploy(): on Windows
    os.replace() on the target fails with WinError 5 while a handle is open."""
    m = import_tool()
    settings, dst = dst_env
    cfg = {
        "reverse": False, "settings_dir": settings, "db_filename": "mixxxdb.sqlite",
        "force": True, "dry_run": False, "path_map": {},
        "expected_schema_version": None, "keep_backups": 3,
    }
    opened = []
    real_connect_ro = m.connect_ro

    def tracking_connect_ro(path):
        conn = real_connect_ro(path)
        opened.append(conn)
        return conn

    def is_open(conn):
        try:
            conn.execute("SELECT 1")
            return True
        except sqlite3.ProgrammingError:
            return False

    states_at_deploy = {}
    real_deploy = m.deploy

    def spy_deploy(work_path, target):
        states_at_deploy["open"] = [is_open(c) for c in opened]
        return real_deploy(work_path, target)

    monkeypatch.setattr(m, "connect_ro", tracking_connect_ro)
    monkeypatch.setattr(m, "deploy", spy_deploy)
    assert m.run(cfg, src_db, dst) == 0
    assert opened, "connect_ro was not used"
    assert not any(states_at_deploy["open"]), "a DB handle was still open at deploy()"
