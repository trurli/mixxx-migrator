#!/usr/bin/env python3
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

"""mixxx-migrator: Sync a Mixxx database from machine B to machine A.

Runs on A, takes a database file from B (e.g. synced via Syncthing), rewrites
the paths in `directories` and `track_locations` to the correct paths on A
(read from the current target database in the settings folder) and copies the
result into the settings folder of A. A backup is made before overwriting;
the last N backups are kept.

With `--reverse` the direction is swapped: the local database in the settings
folder is copied over a central database file (e.g. in a Dropbox/Syncthing
folder), with a backup next to that file. No paths are rewritten in reverse
mode - they are adjusted again by the next forward sync on the receiving
machine.

Safety checks (mtime of source vs target, schema version, running mixxx
process, track file existence) abort the sync, each with its own exit code;
--force skips them all.

Standard library only. Mixxx must not be running while this tool runs.

Localized in English, German and French: --lang en|de|fr, config key `language`,
or the LANG/LC_MESSAGES/LC_ALL environment variable (default).
"""

import argparse
import os
import shutil
import sqlite3
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

VERSION = "2.0.1"

EXIT_OK = 0
EXIT_CONFIG = 2      # config/path errors, missing files
EXIT_MAPPING = 3     # path mapping not unique
EXIT_DB = 4          # database errors (schema missing, integrity_check, ...)
EXIT_SCHEMA = 5      # schema version mismatch
EXIT_MIXXX_RUNNING = 6  # a mixxx process is still running
EXIT_FILES_MISSING = 7  # track files do not exist on this machine
EXIT_MTIME = 8          # the file to be overwritten is newer than the incoming file
EXIT_DEPLOY = 9         # target file could not be replaced (locked/open, e.g. WinError 5 on Windows)

DEFAULTS = {
    "language": "auto",  # "auto" = from LANG/LC_* env, or "en"/"de"/"fr"
    "settings_dir": None,  # None = platform-specific default, see default_settings_dir()
    "db_filename": "mixxxdb.sqlite",
    "source_db": None,
    "keep_backups": 5,
    "path_map": {},
    "dry_run": False,
    "reverse": False,
    "force": False,       # skip all safety checks (mtime, schema, files, mixxx running)
    "expected_schema_version": None,
}

MESSAGES = {
    "en": {
        "description": "Sync a Mixxx database from machine B path-corrected onto machine A.",
        "help_config": "TOML config file (default: search ./mixxx-migrator.toml, then the user config dir)",
        "help_lang": "Language for messages: en, de or fr (default: from LANG/LC_* env, else en)",
        "help_settings_dir": "Mixxx settings folder on this machine (default: ~/.mixxx on Linux, ~/Library/Application Support/Mixxx on macOS, %%LOCALAPPDATA%%\\Mixxx on Windows)",
        "help_db_filename": "Database file name in the settings folder (default: mixxxdb.sqlite)",
        "help_source_db": "Path to the database from machine B (required unless set in config)",
        "help_keep_backups": "Number of backups to keep (default: 5)",
        "help_dry_run": "Only show mapping and statistics, write nothing",
        "help_no_dry_run": "Reset dry-run from the config",
        "help_path_map": "Explicit prefix mapping ALT=NEW, repeatable. Overrides path_map from config.",
        "help_expected_schema_version": "If set: both DBs must match exactly this mixxx.schema.version",
        "help_force": "Skip all safety checks: mtime comparison, schema version mismatch, file existence and the running-mixxx check",
        "help_reverse": "Reverse mode: copy the local database (settings_dir) over the central database (--source-db), with backup. Paths are adjusted again at the next forward sync on the receiving machine",
        "help_no_reverse": "Reset reverse mode from the config",
        "help_verbose": "Debug output",
        "error_prefix": "ERROR: {msg}",
        "lock_failed": "Could not acquire lock {path}: {exc} - is another sync run active?",
        "path_separator_debug": "Detected path separator in target DB: {sep!r}",
        "config_not_found": "Config file not found: {path}",
        "config_loaded": "Config file: {path}",
        "path_map_syntax": "--path-map expects ALT=NEW, got: {item!r}",
        "no_source_db": "No source database given (--source-db or source_db in the config)",
        "keep_backups_range": "keep_backups must be >= 1, got {value}",
        "file_not_found": "File not found: {path}",
        "db_open_failed": "Cannot open database ({path}): {exc}",
        "settings_read_failed": "Cannot read settings table: {exc}",
        "schema_version_missing": "{label}: entry 'mixxx.schema.version' is missing in settings",
        "schema_version_not_numeric": "{label}: schema.version is not a number: {version!r}",
        "schema_expected_mismatch": "Schema version does not match the required {expected} (source = {src}, target = {dst})",
        "schema_mismatch": "Schema mismatch: source DB (B) has version {src}, target DB (A) has version {dst}. Aborting. Bring Mixxx on both machines to the same version, or use --force.",
        "directories_read_failed": "{label}: cannot read directories table: {exc}",
        "no_path_map_match": "No path_map entry matches source directory {src!r}. Please extend path_map.",
        "mapping_ambiguous": "Mapping not unique: {n_src} source directories {src_dirs} and {n_dst} target directories {dst_dirs}. Please configure an explicit path_map.",
        "warn_non_integer_ids": "WARNING: {table}.{col} contains {n} non-integer values (possibly path strings) - please check manually.",
        "integrity_failed": "integrity_check failed after rewrite: {check}",
        "rewrite_failed": "Error while rewriting paths: {exc}",
        "fk_regression": "foreign_key_check: {before} violations before the rewrite, {after} after. Aborting.",
        "source_db_not_found": "Source database not found: {path}",
        "target_db_not_found": "Target database not found: {target}. It is required to read the correct target paths (directories).",
        "local_db_not_found": "Local database not found: {path}. It is required as the source in reverse mode.",
        "central_db_not_found": "Central database not found: {path}. It is the target in reverse mode (--source-db).",
        "mixxx_running": "Mixxx is still running (PID {pids}). Mixxx overwrites the database on exit - please quit Mixxx first (or use --force to skip this check).",
        "mixxx_check_ok": "Mixxx is not running - check passed.",
        "schema_versions": "Schema version: source (B) = {src}, target (A) = {dst}",
        "schema_versions_reverse": "Schema version: local DB = {src}, central DB = {dst}",
        "source_dirs": "Source directories (B): {dirs}",
        "target_dirs": "Target directories (A): {dirs}",
        "mapping_line": "Mapping: {old}  ->  {new}",
        "dry_run_counts": "Dry-Run: {n} track_locations, {n_hashes} LibraryHashes entries under {old} would be moved to {new}.",
        "dry_run_nothing": "Dry-Run: nothing written, no backup created.",
        "dry_run_files_missing": "Dry-Run: {missing} of {total} mapped track files do not exist on this machine yet.",
        "files_checked": "Checked {total} track_locations against the filesystem: all exist.",
        "files_missing": "{n} of {total} track_locations do not exist on this machine (e.g. {first}). Aborting - finish the file sync first (or use --force to skip this check).",
        "mtime_check_failed": "{dst_label} ({dst}) is newer than {src_label} ({src}) (mtime {dst_mtime} > {src_mtime}) - the sync would overwrite newer data. Aborting; use --force to skip this check.",
        "mtime_check_ok": "mtime check passed: {src} -> {dst}",
        "rewritten": "Rewritten: {n_dirs} directories, {n_tracks} track_locations, {n_hashes} LibraryHashes: {old} -> {new}",
        "rewritten_other": "  also rewritten: {items}",
        "backup_deleted": "Old backup deleted: {name}",
        "backup_created": "Backup created: {path}",
        "deployed": "New database deployed: {target}",
        "deploy_retry": "File still locked, retry {attempt}/{attempts} ...",
        "deploy_failed": "Could not replace {target}: {exc}. On Windows this usually means the file is still open in another process (e.g. Mixxx, antivirus, search indexer) - close it and run again.",
        "reverse_mode": "Reverse mode: copying local database {src} over central database {dst}.",
        "reverse_dry_run": "Dry-Run (reverse): {src} ({src_bytes} bytes, {tracks} track_locations) would replace {dst} ({dst_bytes} bytes).",
        "reverse_deployed": "Central database updated (reverse sync): {target}",
        "label_source_db": "source DB (B)",
        "label_target_db": "target DB (A)",
        "label_local_db": "local DB (this machine)",
        "label_central_db": "central DB (sync folder)",
        "sidecar_removed": "Removed sidecar file: {name}",
        "debug_prefix": "DEBUG: {msg}",
    },
    "de": {
        "description": "Mixxx-Datenbank von Rechner B pfad-korrigiert auf Rechner A einspielen.",
        "help_config": "TOML-Config-Datei (Default: suche ./mixxx-migrator.toml, dann das Nutzer-Config-Verzeichnis)",
        "help_lang": "Sprache für Meldungen: en, de oder fr (Default: aus LANG/LC_*-Env, sonst en)",
        "help_settings_dir": "Mixxx-Settings-Ordner auf diesem Rechner (Default: ~/.mixxx unter Linux, ~/Library/Application Support/Mixxx unter macOS, %%LOCALAPPDATA%%\\Mixxx unter Windows)",
        "help_db_filename": "Dateiname der Datenbank im Settings-Ordner (Default: mixxxdb.sqlite)",
        "help_source_db": "Pfad zur Datenbank von Rechner B (Pflicht, falls nicht in der Config gesetzt)",
        "help_keep_backups": "Anzahl der Backups, die aufgehoben werden (Default: 5)",
        "help_dry_run": "Nur Mapping und Statistiken anzeigen, nichts schreiben",
        "help_no_dry_run": "Dry-Run aus der Config zurücksetzen",
        "help_path_map": "Explizites Prefix-Mapping ALT=NEU, wiederholbar. Überschreibt path_map aus der Config.",
        "help_expected_schema_version": "Wenn gesetzt: beide DBs müssen genau dieser mixxx.schema.version entsprechen",
        "help_force": "Alle Sicherheitsprüfungen überspringen: mtime-Vergleich, Schema-Versions-Mismatch, Datei-Existenz und die Mixxx-läuft-Prüfung",
        "help_reverse": "Reverse-Modus: die lokale Datenbank (settings_dir) wird mit Backup über die zentrale Datenbank (--source-db) kopiert. Die Pfade werden beim nächsten Vorwärts-Sync auf dem empfangenden Rechner wieder angepasst",
        "help_no_reverse": "Reverse-Modus aus der Config zurücksetzen",
        "help_verbose": "Debug-Ausgaben",
        "error_prefix": "FEHLER: {msg}",
        "lock_failed": "Sperre {path} nicht möglich: {exc} - läuft bereits ein anderer Sync?",
        "path_separator_debug": "Erkannter Pfad-Separator in der Ziel-DB: {sep!r}",
        "config_not_found": "Config-Datei nicht gefunden: {path}",
        "config_loaded": "Config-Datei: {path}",
        "path_map_syntax": "--path-map erwartet ALT=NEU, erhalten: {item!r}",
        "no_source_db": "Keine Quell-Datenbank angegeben (--source-db oder source_db in der Config)",
        "keep_backups_range": "keep_backups muss >= 1 sein, ist {value}",
        "file_not_found": "Datei nicht gefunden: {path}",
        "db_open_failed": "Kann Datenbank nicht öffnen ({path}): {exc}",
        "settings_read_failed": "Kann settings-Tabelle nicht lesen: {exc}",
        "schema_version_missing": "{label}: Eintrag 'mixxx.schema.version' fehlt in settings",
        "schema_version_not_numeric": "{label}: schema.version ist keine Zahl: {version!r}",
        "schema_expected_mismatch": "Schema-Version entspricht nicht dem Sollwert {expected} (Quelle = {src}, Ziel = {dst})",
        "schema_mismatch": "Schema-Mismatch: Quell-DB (B) hat Version {src}, Ziel-DB (A) hat Version {dst}. Abbruch. Bitte Mixxx auf beiden Rechnern auf dieselbe Version bringen, oder --force verwenden.",
        "directories_read_failed": "{label}: Kann directories-Tabelle nicht lesen: {exc}",
        "no_path_map_match": "Kein path_map-Eintrag matcht Quell-Directory {src!r}. Bitte path_map erweitern.",
        "mapping_ambiguous": "Mapping nicht eindeutig: {n_src} Quell-Directories {src_dirs} und {n_dst} Ziel-Directories {dst_dirs}. Bitte explizites path_map konfigurieren.",
        "warn_non_integer_ids": "WARNUNG: {table}.{col} enthält {n} Nicht-Integer-Werte (evtl. Pfad-Strings) - bitte manuell prüfen.",
        "integrity_failed": "integrity_check nach dem Umbau fehlgeschlagen: {check}",
        "rewrite_failed": "Fehler beim Umschreiben der Pfade: {exc}",
        "fk_regression": "foreign_key_check: vor dem Umbau {before} Verstöße, danach {after}. Abbruch.",
        "source_db_not_found": "Quell-Datenbank nicht gefunden: {path}",
        "target_db_not_found": "Ziel-Datenbank nicht gefunden: {target}. Sie wird benötigt, um die korrekten Ziel-Pfade (directories) zu lesen.",
        "local_db_not_found": "Lokale Datenbank nicht gefunden: {path}. Sie wird im Reverse-Modus als Quelle benötigt.",
        "central_db_not_found": "Zentrale Datenbank nicht gefunden: {path}. Sie ist im Reverse-Modus das Ziel (--source-db).",
        "mixxx_running": "Mixxx läuft noch (PID {pids}). Mixxx überschreibt die Datenbank beim Beenden - bitte Mixxx zuerst beenden (oder --force zum Überspringen).",
        "mixxx_check_ok": "Mixxx läuft nicht - Prüfung bestanden.",
        "schema_versions": "Schema-Version: Quelle (B) = {src}, Ziel (A) = {dst}",
        "schema_versions_reverse": "Schema-Version: lokale DB = {src}, zentrale DB = {dst}",
        "source_dirs": "Quell-Directories (B): {dirs}",
        "target_dirs": "Ziel-Directories (A): {dirs}",
        "mapping_line": "Mapping: {old}  ->  {new}",
        "dry_run_counts": "Dry-Run: {n} track_locations-, {n_hashes} LibraryHashes-Einträge unter {old} würden nach {new} verschoben.",
        "dry_run_nothing": "Dry-Run: nichts geschrieben, kein Backup angelegt.",
        "dry_run_files_missing": "Dry-Run: {missing} von {total} gemappten Track-Dateien existieren auf diesem Rechner noch nicht.",
        "files_checked": "{total} track_locations gegen das Dateisystem geprüft: alle existieren.",
        "files_missing": "{n} von {total} track_locations existieren nicht auf diesem Rechner (z. B. {first}). Abbruch - zuerst Datei-Sync abschließen (oder --force zum Überspringen).",
        "mtime_check_failed": "{dst_label} ({dst}) ist neuer als {src_label} ({src}) (mtime {dst_mtime} > {src_mtime}) - der Sync würde neuere Daten überschreiben. Abbruch; mit --force lässt sich diese Prüfung überspringen.",
        "mtime_check_ok": "mtime-Prüfung bestanden: {src} -> {dst}",
        "rewritten": "Umgeschrieben: {n_dirs} directories, {n_tracks} track_locations, {n_hashes} LibraryHashes: {old} -> {new}",
        "rewritten_other": "  ebenfalls umgeschrieben: {items}",
        "backup_deleted": "Altes Backup gelöscht: {name}",
        "backup_created": "Backup angelegt: {path}",
        "deployed": "Neue Datenbank eingespielt: {target}",
        "deploy_retry": "Datei noch gesperrt, Versuch {attempt}/{attempts} ...",
        "deploy_failed": "Konnte {target} nicht ersetzen: {exc}. Unter Windows ist die Datei meist noch in einem anderen Prozess geöffnet (z. B. Mixxx, Antivirus, Suchindexer) - beenden Sie diesen und starten Sie erneut.",
        "reverse_mode": "Reverse-Modus: lokale Datenbank {src} wird über die zentrale Datenbank {dst} kopiert.",
        "reverse_dry_run": "Dry-Run (Reverse): {src} ({src_bytes} Bytes, {tracks} track_locations) würde {dst} ({dst_bytes} Bytes) ersetzen.",
        "reverse_deployed": "Zentrale Datenbank aktualisiert (Reverse-Sync): {target}",
        "label_source_db": "Quell-DB (B)",
        "label_target_db": "Ziel-DB (A)",
        "label_local_db": "lokale DB (dieser Rechner)",
        "label_central_db": "zentrale DB (Sync-Ordner)",
        "sidecar_removed": "Sidecar-Datei entfernt: {name}",
        "debug_prefix": "DEBUG: {msg}",
    },
    "fr": {
        "description": "Synchroniser une base de données Mixxx de la machine B, avec correction des chemins, sur la machine A.",
        "help_config": "Fichier de config TOML (défaut : chercher ./mixxx-migrator.toml, puis le répertoire de config utilisateur)",
        "help_lang": "Langue des messages : en, de ou fr (défaut : depuis LANG/LC_* env, sinon en)",
        "help_settings_dir": "Dossier des réglages Mixxx sur cette machine (défaut : ~/.mixxx sous Linux, ~/Library/Application Support/Mixxx sous macOS, %%LOCALAPPDATA%%\\\\Mixxx sous Windows)",
        "help_db_filename": "Nom du fichier de la base de données dans le dossier des réglages (défaut : mixxxdb.sqlite)",
        "help_source_db": "Chemin vers la base de données de la machine B (obligatoire si non défini dans la config)",
        "help_keep_backups": "Nombre de sauvegardes à conserver (défaut : 5)",
        "help_dry_run": "Afficher uniquement le mapping et les statistiques, ne rien écrire",
        "help_no_dry_run": "Réinitialiser le dry-run depuis la config",
        "help_path_map": "Mapping de préfixe explicite ANCIEN=NOUVEAU, répétable. Écrase path_map de la config.",
        "help_expected_schema_version": "Si défini : les deux BD doivent correspondre exactement à cette mixxx.schema.version",
        "help_force": "Ignorer toutes les vérifications de sécurité : comparaison mtime, écart de version de schéma, existence des fichiers et vérification du processus mixxx en cours",
        "help_reverse": "Mode reverse : la base locale (settings_dir) est copiée (avec sauvegarde) par-dessus la base centrale (--source-db). Les chemins seront corrigés au prochain sync forward sur la machine réceptrice",
        "help_no_reverse": "Réinitialiser le mode reverse depuis la config",
        "help_verbose": "Sorties de debug",
        "error_prefix": "ERREUR : {msg}",
        "lock_failed": "Impossible d'obtenir le verrou {path} : {exc} - une autre synchronisation est-elle active ?",
        "path_separator_debug": "Séparateur de chemin détecté dans la BD cible : {sep!r}",
        "config_not_found": "Fichier de config introuvable : {path}",
        "config_loaded": "Fichier de config : {path}",
        "path_map_syntax": "--path-map attend ANCIEN=NOUVEAU, reçu : {item!r}",
        "no_source_db": "Aucune base de données source indiquée (--source-db ou source_db dans la config)",
        "keep_backups_range": "keep_backups doit être >= 1, valeur reçue : {value}",
        "file_not_found": "Fichier introuvable : {path}",
        "db_open_failed": "Impossible d'ouvrir la base de données ({path}) : {exc}",
        "settings_read_failed": "Impossible de lire la table settings : {exc}",
        "schema_version_missing": "{label} : l'entrée 'mixxx.schema.version' manque dans settings",
        "schema_version_not_numeric": "{label} : schema.version n'est pas un nombre : {version!r}",
        "schema_expected_mismatch": "La version de schéma ne correspond pas à la valeur exigée {expected} (source = {src}, cible = {dst})",
        "schema_mismatch": "Incompatibilité de schéma : la BD source (B) a la version {src}, la BD cible (A) la version {dst}. Abandon. Veuillez mettre Mixxx à la même version sur les deux machines, ou utiliser --force.",
        "directories_read_failed": "{label} : impossible de lire la table directories : {exc}",
        "no_path_map_match": "Aucune entrée path_map ne correspond au répertoire source {src!r}. Veuillez étendre path_map.",
        "mapping_ambiguous": "Mapping non unique : {n_src} répertoires source {src_dirs} et {n_dst} répertoires cible {dst_dirs}. Veuillez configurer un path_map explicite.",
        "warn_non_integer_ids": "AVERTISSEMENT : {table}.{col} contient {n} valeurs non entières (éventuellement des chemins) - veuillez vérifier manuellement.",
        "integrity_failed": "integrity_check a échoué après la réécriture : {check}",
        "rewrite_failed": "Erreur lors de la réécriture des chemins : {exc}",
        "fk_regression": "foreign_key_check : {before} violations avant la réécriture, {after} après. Abandon.",
        "source_db_not_found": "Base de données source introuvable : {path}",
        "target_db_not_found": "Base de données cible introuvable : {target}. Elle est nécessaire pour lire les bons chemins cibles (directories).",
        "local_db_not_found": "Base locale introuvable : {path}. Elle est requise comme source en mode reverse.",
        "central_db_not_found": "Base centrale introuvable : {path}. C'est la cible en mode reverse (--source-db).",
        "mixxx_running": "Mixxx est encore en cours d'exécution (PID {pids}). Mixxx écrase la base de données en quittant - veuillez d'abord quitter Mixxx (ou --force pour ignorer).",
        "mixxx_check_ok": "Mixxx n'est pas en cours d'exécution - vérification réussie.",
        "schema_versions": "Version de schéma : source (B) = {src}, cible (A) = {dst}",
        "schema_versions_reverse": "Version de schéma : BD locale = {src}, BD centrale = {dst}",
        "source_dirs": "Répertoires source (B) : {dirs}",
        "target_dirs": "Répertoires cible (A) : {dirs}",
        "mapping_line": "Mapping : {old}  ->  {new}",
        "dry_run_counts": "Dry-Run : {n} track_locations, {n_hashes} entrées LibraryHashes sous {old} seraient déplacées vers {new}.",
        "dry_run_nothing": "Dry-Run : rien d'écrit, aucune sauvegarde créée.",
        "dry_run_files_missing": "Dry-Run : {missing} fichiers de morceaux mappés sur {total} n'existent pas encore sur cette machine.",
        "files_checked": "{total} track_locations vérifiés par rapport au système de fichiers : tous existent.",
        "files_missing": "{n} track_locations sur {total} n'existent pas sur cette machine (p. ex. {first}). Abandon - terminez d'abord la synchro des fichiers (ou --force pour ignorer).",
        "mtime_check_failed": "{dst_label} ({dst}) est plus récent que {src_label} ({src}) (mtime {dst_mtime} > {src_mtime}) - le sync écraserait des données plus récentes. Abandon ; utilisez --force pour ignorer cette vérification.",
        "mtime_check_ok": "Vérification mtime réussie : {src} -> {dst}",
        "rewritten": "Réécrit : {n_dirs} directories, {n_tracks} track_locations, {n_hashes} LibraryHashes : {old} -> {new}",
        "rewritten_other": "  également réécrit : {items}",
        "backup_deleted": "Ancienne sauvegarde supprimée : {name}",
        "backup_created": "Sauvegarde créée : {path}",
        "deployed": "Nouvelle base de données déployée : {target}",
        "deploy_retry": "Fichier encore verrouillé, tentative {attempt}/{attempts} ...",
        "deploy_failed": "Impossible de remplacer {target} : {exc}. Sous Windows, le fichier est généralement encore ouvert dans un autre processus (p. ex. Mixxx, antivirus, indexeur de recherche) - fermez-le et réessayez.",
        "reverse_mode": "Mode reverse : copie de la base locale {src} par-dessus la base centrale {dst}.",
        "reverse_dry_run": "Dry-Run (reverse) : {src} ({src_bytes} octets, {tracks} track_locations) remplacerait {dst} ({dst_bytes} octets).",
        "reverse_deployed": "Base centrale mise à jour (sync reverse) : {target}",
        "label_source_db": "BD source (B)",
        "label_target_db": "BD cible (A)",
        "label_local_db": "BD locale (cette machine)",
        "label_central_db": "BD centrale (dossier de synchro)",
        "sidecar_removed": "Fichier sidecar supprimé : {name}",
        "debug_prefix": "DEBUG : {msg}",
    },
}

LANG = "en"
VERBOSE = False


class SyncError(Exception):
    def __init__(self, message, code):
        super().__init__(message)
        self.code = code


def t(key, **kwargs):
    catalog = MESSAGES.get(LANG) or MESSAGES["en"]
    msg = catalog.get(key) or MESSAGES["en"].get(key) or key
    return msg.format(**kwargs) if kwargs else msg


def log(msg):
    print(msg, flush=True)


def debug(msg):
    if VERBOSE:
        print(t("debug_prefix", msg=msg), file=sys.stderr, flush=True)


def default_settings_dir(os_name=None, platform=None):
    """Platform-specific default for the Mixxx settings folder.

    os_name/platform are injectable for tests (patching os.name breaks pathlib).
    """
    os_name = os_name or os.name
    platform = platform or sys.platform
    if os_name == "nt":
        local_appdata = os.environ.get("LOCALAPPDATA")
        base = Path(local_appdata) if local_appdata else Path.home() / "AppData" / "Local"
        return str(base / "Mixxx")
    if platform == "darwin":
        return "~/Library/Application Support/Mixxx"
    return "~/.mixxx"


def default_config_dir():
    """User config dir for the tool: XDG on POSIX, %APPDATA% on Windows."""
    if os.name == "nt":
        appdata = os.environ.get("APPDATA")
        base = Path(appdata) if appdata else Path.home() / "AppData" / "Roaming"
        return base / "mixxx-migrator"
    xdg = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg).expanduser() if xdg else Path.home() / ".config"
    return base / "mixxx-migrator"


CONFIG_FILENAME = "mixxx-migrator.toml"


def find_config_file(explicit):
    """Config search order: 1. explicit --config (must exist), 2. CWD, 3. user config dir."""
    if explicit is not None:
        if not explicit.exists():
            raise SyncError(t("config_not_found", path=explicit), EXIT_CONFIG)
        return explicit
    for candidate in (Path(CONFIG_FILENAME), default_config_dir() / CONFIG_FILENAME):
        if candidate.exists():
            return candidate
    return None


def acquire_lock(fh, lock_path):
    """Exclusive lock on the lock file: fcntl on POSIX, msvcrt on Windows."""
    if os.name == "posix":
        import fcntl

        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
    else:
        import msvcrt

        fh.seek(0)
        try:
            msvcrt.locking(fh.fileno(), msvcrt.LK_LOCK, 1)
        except OSError as exc:
            raise SyncError(t("lock_failed", path=lock_path, exc=exc), EXIT_CONFIG)


def env_language():
    """Language from LC_ALL / LC_MESSAGES / LANG, e.g. de_DE.UTF-8 -> de. Fallback: en."""
    for var in ("LC_ALL", "LC_MESSAGES", "LANG"):
        val = os.environ.get(var)
        if val:
            lang = val.split(".")[0].split("_")[0].lower()
            if lang in MESSAGES:
                return lang
            return "en"
    return "en"


def resolve_language(cfg_value, cli_value):
    val = cli_value or cfg_value or "auto"
    if val in MESSAGES:
        return val
    return env_language()


def load_config(path):
    """Loads a TOML config file. Missing file -> empty dict."""
    import tomllib

    if not path.exists():
        return {}
    with open(path, "rb") as fh:
        return tomllib.load(fh)


def parse_args(argv):
    p = argparse.ArgumentParser(prog="mixxx-migrator", description=t("description"))
    p.add_argument("--version", action="version", version=f"%(prog)s {VERSION}")
    p.add_argument("--config", type=Path, default=None, help=t("help_config"))
    p.add_argument("--lang", choices=sorted(MESSAGES), default=None, help=t("help_lang"))
    p.add_argument("--settings-dir", type=Path, default=None, help=t("help_settings_dir"))
    p.add_argument("--db-filename", default=None, help=t("help_db_filename"))
    p.add_argument("--source-db", type=Path, default=None, help=t("help_source_db"))
    p.add_argument("--keep-backups", type=int, default=None, help=t("help_keep_backups"))
    p.add_argument("--dry-run", dest="dry_run", action="store_true", default=None, help=t("help_dry_run"))
    p.add_argument("--no-dry-run", dest="dry_run", action="store_false", default=None, help=t("help_no_dry_run"))
    p.add_argument("--path-map", action="append", default=None, metavar="ALT=NEW", help=t("help_path_map"))
    p.add_argument("--expected-schema-version", type=int, default=None, help=t("help_expected_schema_version"))
    p.add_argument("--force", action="store_true", default=None, help=t("help_force"))
    p.add_argument("--reverse", dest="reverse", action="store_true", default=None,
                   help=t("help_reverse"))
    p.add_argument("--no-reverse", dest="reverse", action="store_false", default=None,
                   help=t("help_no_reverse"))
    p.add_argument("-v", "--verbose", action="store_true", help=t("help_verbose"))
    return p.parse_args(argv)


def merge_config(args):
    cfg = dict(DEFAULTS)
    conf_path = find_config_file(args.config)
    if conf_path:
        log(t("config_loaded", path=conf_path.resolve()))
        file_cfg = load_config(conf_path)
    else:
        file_cfg = {}
    cfg.update({k: v for k, v in file_cfg.items() if k in cfg})
    # CLI overrides config; None means "not set"
    for key in ("settings_dir", "db_filename", "source_db", "keep_backups", "dry_run",
                "reverse", "force", "expected_schema_version"):
        val = getattr(args, key)
        if val is not None:
            cfg[key] = val
    if args.lang:
        cfg["language"] = args.lang
    if args.path_map is not None:
        cfg["path_map"] = {}
        for item in args.path_map:
            if "=" not in item:
                raise SyncError(t("path_map_syntax", item=item), EXIT_CONFIG)
            old, new = item.split("=", 1)
            cfg["path_map"][old] = new
    if not cfg["source_db"]:
        raise SyncError(t("no_source_db"), EXIT_CONFIG)
    if int(cfg["keep_backups"]) < 1:
        raise SyncError(t("keep_backups_range", value=cfg["keep_backups"]), EXIT_CONFIG)
    if not cfg["settings_dir"]:
        cfg["settings_dir"] = default_settings_dir()
    cfg["settings_dir"] = Path(cfg["settings_dir"]).expanduser()
    cfg["source_db"] = Path(cfg["source_db"]).expanduser()
    return cfg


def connect_ro(path):
    """Opens a SQLite DB read-only (URI mode=ro); the file is never written."""
    if not path.exists():
        raise SyncError(t("file_not_found", path=path), EXIT_CONFIG)
    uri = path.resolve().as_uri() + "?mode=ro"
    try:
        return sqlite3.connect(uri, uri=True)
    except sqlite3.Error as exc:
        raise SyncError(t("db_open_failed", path=path, exc=exc), EXIT_DB)


def get_setting(conn, name):
    try:
        row = conn.execute("SELECT value FROM settings WHERE name = ?", (name,)).fetchone()
    except sqlite3.Error as exc:
        raise SyncError(t("settings_read_failed", exc=exc), EXIT_DB)
    return row[0] if row else None


def read_schema_version(conn, label):
    version = get_setting(conn, "mixxx.schema.version")
    if version is None:
        raise SyncError(t("schema_version_missing", label=label), EXIT_DB)
    try:
        return int(version)
    except (TypeError, ValueError):
        raise SyncError(t("schema_version_not_numeric", label=label, version=version), EXIT_DB)


def check_schema_version(src_conn, dst_conn, expected, allow_mismatch,
                         label_src=None, label_dst=None, reverse=False):
    label_src = label_src or t("label_source_db")
    label_dst = label_dst or t("label_target_db")
    v_src = read_schema_version(src_conn, label_src)
    v_dst = read_schema_version(dst_conn, label_dst)
    log(t("schema_versions_reverse" if reverse else "schema_versions", src=v_src, dst=v_dst))
    if expected is not None and (v_src != int(expected) or v_dst != int(expected)):
        raise SyncError(
            t("schema_expected_mismatch", expected=expected, src=v_src, dst=v_dst),
            EXIT_SCHEMA,
        )
    if v_src != v_dst and not allow_mismatch:
        raise SyncError(
            t("schema_mismatch", src=v_src, dst=v_dst),
            EXIT_SCHEMA,
        )


def get_directories(conn, label):
    try:
        rows = conn.execute("SELECT directory FROM directories").fetchall()
    except sqlite3.Error as exc:
        raise SyncError(t("directories_read_failed", label=label, exc=exc), EXIT_DB)
    return sorted(r[0] for r in rows)


def prefix_match(path, prefix):
    """Prefix match that treats '/' and '\\' as equivalent separators."""
    path = path.replace("\\", "/")
    prefix = prefix.replace("\\", "/").rstrip("/")
    return path == prefix or path.startswith(prefix + "/")


def detect_separator(conn):
    """Path separator used in the DB: '\\' if directories contain backslashes, else '/'."""
    for sql in (
        "SELECT directory FROM directories LIMIT 1",
        "SELECT directory FROM track_locations LIMIT 1",
    ):
        try:
            row = conn.execute(sql).fetchone()
        except sqlite3.Error:
            continue
        if row and row[0] and "\\" in row[0]:
            return "\\"
    return "/"


def build_mapping(src_dirs, dst_dirs, path_map):
    """Computes the mapping source path -> target path."""
    if path_map:
        mapping = {}
        keys = sorted(path_map, key=len, reverse=True)  # longest prefix wins
        for src in src_dirs:
            for key in keys:
                if prefix_match(src, key):
                    mapping[src] = path_map[key]
                    break
            else:
                raise SyncError(t("no_path_map_match", src=src), EXIT_MAPPING)
        return mapping
    if len(dst_dirs) == 1:
        return {src: dst_dirs[0] for src in src_dirs}
    if len(src_dirs) == 1:
        return {src_dirs[0]: dst_dirs[0]}
    raise SyncError(
        t("mapping_ambiguous", n_src=len(src_dirs), src_dirs=src_dirs,
          n_dst=len(dst_dirs), dst_dirs=dst_dirs),
        EXIT_MAPPING,
    )


def warn_on_path_like_ids(conn):
    """Warns if library.location / track_analysis.track_id contain paths instead of IDs."""
    for table, col in (("library", "location"), ("track_analysis", "track_id")):
        try:
            n = conn.execute(
                f"SELECT COUNT(*) FROM {table} WHERE typeof({col}) != 'integer'"
            ).fetchone()[0]
        except sqlite3.Error:
            continue
        if n:
            log(t("warn_non_integer_ids", table=table, col=col, n=n))


# Tables whose column holds exactly one directory path (like `directories`)
DIRECTORY_PATH_TABLES = [("LibraryHashes", "directory_path")]

# Tables from other DJ software whose path columns hold <directory><sep><rest>
LOCATION_PREFIX_TABLES = [
    ("itunes_library", "location"),
    ("traktor_library", "location"),
    ("rhythmbox_library", "location"),
    ("rekordbox_library", "location"),
    ("rekordbox_library", "analyze_path"),
    ("serato_library", "location"),
]


def table_exists(conn, name):
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)
    ).fetchone()
    return row is not None


def rewrite_db(conn, mapping, sep="/"):
    """Rewrites the paths in directories/track_locations/LibraryHashes and the
    location columns of the foreign-library tables. Returns stats per mapping.

    `sep` is the path separator used in the target DB ('/' or '\\' on Windows).
    """
    stats = {}
    try:
        with conn:  # one transaction; rollback on error
            for old, new in mapping.items():
                cur = conn.execute(
                    "UPDATE directories SET directory = ? WHERE directory = ?", (new, old)
                )
                n_dirs = cur.rowcount
                cur = conn.execute(
                    "UPDATE track_locations SET directory = ?, location = ? || ? || filename "
                    "WHERE directory = ?",
                    (new, new, sep, old),
                )
                n_tracks = cur.rowcount
                n_hashes = 0
                if table_exists(conn, "LibraryHashes"):
                    cur = conn.execute(
                        "UPDATE LibraryHashes SET directory_path = ? WHERE directory_path = ?",
                        (new, old),
                    )
                    n_hashes = cur.rowcount
                n_other = {}
                for table, col in LOCATION_PREFIX_TABLES:
                    if not table_exists(conn, table):
                        continue
                    cur = conn.execute(
                        f"UPDATE {table} SET {col} = ? || substr({col}, ?) "
                        f"WHERE {col} LIKE ?",
                        (new, len(old) + 1, old + sep + "%"),
                    )
                    if cur.rowcount:
                        n_other[f"{table}.{col}"] = cur.rowcount
                stats[old] = {"new": new, "directories": n_dirs, "tracks": n_tracks,
                              "hashes": n_hashes, "other": n_other}
            check = conn.execute("PRAGMA integrity_check").fetchone()[0]
            if check != "ok":
                raise SyncError(t("integrity_failed", check=check), EXIT_DB)
    except sqlite3.Error as exc:
        raise SyncError(t("rewrite_failed", exc=exc), EXIT_DB)
    return stats


def count_fk_violations(conn):
    try:
        return len(conn.execute("PRAGMA foreign_key_check").fetchall())
    except sqlite3.Error:
        return 0


def make_backup(target, backup_dir, keep):
    backup_dir.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
    dest = backup_dir / f"{target.name}.{ts}.bak"
    shutil.copy2(target, dest)
    rotate_backups(backup_dir, target.name, keep)
    return dest


def rotate_backups(backup_dir, db_filename, keep):
    """Deletes the oldest backups until only `keep` remain.

    Backups are named <db_filename>.<UTC timestamp>.bak; lexicographic order of
    the names equals chronological order.
    """
    backups = sorted(backup_dir.glob(f"{db_filename}.*.bak"))
    while len(backups) > keep:
        oldest = backups.pop(0)
        oldest.unlink()
        log(t("backup_deleted", name=oldest.name))


def _with_lock_retry(fn, attempts=5, delay=0.25):
    """Runs fn(), retrying on PermissionError.

    On Windows, replacing or deleting a file fails with WinError 5 (access
    denied) while any handle to it is still open: permanently if a SQLite
    connection is open (SQLite opens files without FILE_SHARE_DELETE), briefly
    also by antivirus or the search indexer.
    """
    for attempt in range(1, attempts + 1):
        try:
            return fn()
        except PermissionError:
            if attempt == attempts:
                raise
            debug(t("deploy_retry", attempt=attempt, attempts=attempts))
            time.sleep(delay)


def deploy(work_path, target):
    """Atomically replaces the target file; cleans up any -wal/-shm sidecars."""
    for suffix in ("-wal", "-shm"):
        side = Path(str(target) + suffix)
        if side.exists():
            _with_lock_retry(side.unlink)
            debug(t("sidecar_removed", name=side.name))
    try:
        _with_lock_retry(lambda: os.replace(work_path, target))
    except OSError as exc:
        raise SyncError(t("deploy_failed", target=target, exc=exc), EXIT_DEPLOY)
    if os.name == "posix":
        # fsync the directory so the rename is durable; not possible on Windows
        fd = os.open(target.parent, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def _find_mixxx_pids_proc():
    """Linux: scan /proc/*/comm for processes named 'mixxx'."""
    pids = []
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            comm = (entry / "comm").read_text().strip()
        except OSError:
            continue
        if comm == "mixxx":
            pids.append(int(entry.name))
    return pids


def _find_mixxx_pids_pgrep():
    """Fallback (e.g. macOS, no /proc): pgrep -x mixxx."""
    import subprocess

    try:
        out = subprocess.run(["pgrep", "-x", "mixxx"], capture_output=True, text=True)
    except OSError:
        return []
    return [int(line) for line in out.stdout.split() if line.strip().isdigit()]


def _find_mixxx_pids_windows():
    """Windows: enumerate processes via CreateToolhelp32Snapshot, match mixxx.exe."""
    import ctypes
    from ctypes import wintypes

    TH32CS_SNAPPROCESS = 0x2

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.c_size_t),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", wintypes.LONG),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", wintypes.WCHAR * 260),
        ]

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    snap = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if snap in (-1, 0xFFFFFFFF):
        return []
    pids = []
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        if not kernel32.Process32FirstW(snap, ctypes.byref(entry)):
            return []
        while True:
            if entry.szExeFile.lower() == "mixxx.exe":
                pids.append(entry.th32ProcessID)
            if not kernel32.Process32NextW(snap, ctypes.byref(entry)):
                break
    finally:
        kernel32.CloseHandle(snap)
    return pids


def find_mixxx_pids():
    """PIDs of all running processes whose executable name is 'mixxx' (platform-specific)."""
    if os.name == "nt":
        return _find_mixxx_pids_windows()
    if Path("/proc").is_dir():
        return _find_mixxx_pids_proc()
    return _find_mixxx_pids_pgrep()


def check_mixxx_not_running():
    pids = find_mixxx_pids()
    if pids:
        raise SyncError(t("mixxx_running", pids=", ".join(map(str, sorted(pids)))), EXIT_MIXXX_RUNNING)


def check_track_files(conn):
    """Checks that every track_locations.location exists on the local filesystem."""
    rows = conn.execute("SELECT location FROM track_locations").fetchall()
    total = len(rows)
    missing = [r[0] for r in rows if not Path(r[0]).exists()]
    if not missing:
        log(t("files_checked", total=total))
        return
    raise SyncError(
        t("files_missing", n=len(missing), total=total, first=missing[0]),
        EXIT_FILES_MISSING,
    )


def check_mtime(source, target, label_src, label_dst):
    """Aborts (exit 8) if the file to be overwritten is newer than the incoming
    file - it would then contain unsynced changes that the sync would destroy."""
    src_mtime = source.stat().st_mtime_ns
    dst_mtime = target.stat().st_mtime_ns
    if dst_mtime > src_mtime:
        raise SyncError(
            t("mtime_check_failed", src=source, dst=target, src_label=label_src,
              dst_label=label_dst, src_mtime=src_mtime, dst_mtime=dst_mtime),
            EXIT_MTIME,
        )
    debug(t("mtime_check_ok", src=source, dst=target))


def count_missing_after_mapping(conn, mapping):
    """Simulates the rewrite and counts mapped track files missing on this machine."""
    total = missing = 0
    for old, new in mapping.items():
        for (loc,) in conn.execute(
            "SELECT location FROM track_locations WHERE directory = ?", (old,)
        ):
            total += 1
            if not Path(new + loc[len(old):]).exists():
                missing += 1
    return total, missing


def run_reverse(cfg, src, source, target):
    """Reverse sync: copy the local DB over the central DB (with backup).

    No path rewrite and no file-existence check: the central file is only a
    transport file between machines; its paths are adjusted by the next
    forward sync on the receiving machine.
    """
    log(t("reverse_mode", src=source, dst=target))
    n_tracks = 0
    if table_exists(src, "track_locations"):
        n_tracks = src.execute("SELECT COUNT(*) FROM track_locations").fetchone()[0]
    src_bytes = source.stat().st_size
    dst_bytes = target.stat().st_size
    if cfg["dry_run"]:
        log(t("reverse_dry_run", src=source, dst=target, src_bytes=src_bytes,
            dst_bytes=dst_bytes, tracks=n_tracks))
        log(t("dry_run_nothing"))
        return EXIT_OK

    # Working copy next to the target, so os.replace stays on one filesystem
    work_path = target.parent / f".{target.name}.work.{os.getpid()}"
    if work_path.exists():
        work_path.unlink()
    work = sqlite3.connect(work_path)
    try:
        src.backup(work)  # consistent copy, folds in any -wal content
        work.commit()
        check = work.execute("PRAGMA integrity_check").fetchone()[0]
        if check != "ok":
            raise SyncError(t("integrity_failed", check=check), EXIT_DB)
    finally:
        work.close()

    backup_dir = target.parent / "backups"
    backup = make_backup(target, backup_dir, int(cfg["keep_backups"]))
    log(t("backup_created", path=backup))

    deploy(work_path, target)
    log(t("reverse_deployed", target=target))
    return EXIT_OK


def main(argv=None):
    global VERBOSE, LANG
    # Pre-parse --lang so that even --help output is localized
    pre = argparse.ArgumentParser(add_help=False)
    pre.add_argument("--lang", choices=sorted(MESSAGES), default=None)
    known, _ = pre.parse_known_args(argv)
    LANG = known.lang or env_language()
    args = parse_args(argv)
    VERBOSE = args.verbose
    try:
        cfg = merge_config(args)
    except SyncError as exc:
        LANG = env_language()  # config not merged yet; env language for the error
        if args.lang:
            LANG = args.lang
        print(t("error_prefix", msg=exc), file=sys.stderr)
        return exc.code
    LANG = resolve_language(cfg["language"], args.lang)

    settings_dir = cfg["settings_dir"]
    db_filename = cfg["db_filename"]
    local_db = settings_dir / db_filename
    remote_db = cfg["source_db"]
    reverse = bool(cfg["reverse"])
    if reverse:
        source, target = local_db, remote_db
    else:
        source, target = remote_db, local_db

    try:
        if not source.exists():
            msg = (t("local_db_not_found", path=source) if reverse
                   else t("source_db_not_found", path=source))
            raise SyncError(msg, EXIT_CONFIG)
        settings_dir.mkdir(parents=True, exist_ok=True)
        if not target.exists():
            msg = (t("central_db_not_found", path=target) if reverse
                   else t("target_db_not_found", target=target))
            raise SyncError(msg, EXIT_CONFIG)

        # Lock against parallel runs: always the settings dir; in reverse
        # mode additionally next to the central database file
        lock_paths = [settings_dir / ".mixxx-migrator.lock"]
        if reverse:
            lock_paths.append(Path(str(target) + ".mixxx-migrator.lock"))
        lock_fhs = []
        try:
            for lock_path in lock_paths:
                fh = open(lock_path, "a+")
                acquire_lock(fh, lock_path)
                lock_fhs.append(fh)
            return run(cfg, source, target)
        finally:
            for fh in lock_fhs:
                fh.close()
    except SyncError as exc:
        print(t("error_prefix", msg=exc), file=sys.stderr)
        return exc.code


def run(cfg, source, target):
    reverse = bool(cfg["reverse"])
    settings_dir = cfg["settings_dir"]
    db_filename = cfg["db_filename"]
    if reverse:
        label_src, label_dst = t("label_local_db"), t("label_central_db")
    else:
        label_src, label_dst = t("label_source_db"), t("label_target_db")

    if not cfg["force"]:
        check_mixxx_not_running()
        debug(t("mixxx_check_ok"))

    src = connect_ro(source)
    dst = connect_ro(target)
    try:
        if not cfg["force"]:
            check_mtime(source, target, label_src, label_dst)
        check_schema_version(src, dst, cfg["expected_schema_version"],
                             cfg["force"], label_src, label_dst, reverse)
        if reverse:
            # Release the handle on the central file before run_reverse()
            # replaces it (on Windows os.replace fails while a handle is open)
            dst.close()
            return run_reverse(cfg, src, source, target)

        src_dirs = get_directories(src, label_src)
        dst_dirs = get_directories(dst, label_dst)
        log(t("source_dirs", dirs=src_dirs))
        log(t("target_dirs", dirs=dst_dirs))

        mapping = build_mapping(src_dirs, dst_dirs, cfg["path_map"])
        for old, new in mapping.items():
            log(t("mapping_line", old=old, new=new))

        sep = detect_separator(dst)  # the target DB (A) defines the separator of new locations
        debug(t("path_separator_debug", sep=sep))

        warn_on_path_like_ids(src)
        fk_before = count_fk_violations(src)

        if cfg["dry_run"]:
            for old in mapping:
                n = src.execute(
                    "SELECT COUNT(*) FROM track_locations WHERE directory = ?", (old,)
                ).fetchone()[0]
                n_hashes = 0
                if table_exists(src, "LibraryHashes"):
                    n_hashes = src.execute(
                        "SELECT COUNT(*) FROM LibraryHashes WHERE directory_path = ?", (old,)
                    ).fetchone()[0]
                log(t("dry_run_counts", n=n, n_hashes=n_hashes, old=old, new=mapping[old]))
            if not cfg["force"]:
                total, missing = count_missing_after_mapping(src, mapping)
                if missing:
                    log(t("dry_run_files_missing", missing=missing, total=total))
            log(t("dry_run_nothing"))
            return EXIT_OK

        # Working copy of the source DB (consistent copy via sqlite backup API)
        work_path = settings_dir / f".{db_filename}.work.{os.getpid()}"
        if work_path.exists():
            work_path.unlink()
        work = sqlite3.connect(work_path)
        try:
            src.backup(work)
            stats = rewrite_db(work, mapping, sep)
            fk_after = count_fk_violations(work)
            if fk_after > fk_before:
                raise SyncError(t("fk_regression", before=fk_before, after=fk_after), EXIT_DB)
            if not cfg["force"]:
                check_track_files(work)
            work.commit()
        finally:
            work.close()

        # Close the read-only connections before deploy(): on Windows,
        # os.replace() on the target fails with WinError 5 while any handle
        # to it is still open (SQLite opens files without FILE_SHARE_DELETE).
        src.close()
        dst.close()

        for old, s in stats.items():
            log(t("rewritten", n_dirs=s["directories"], n_tracks=s["tracks"],
                  n_hashes=s["hashes"], old=old, new=s["new"]))
            if s["other"]:
                log(t("rewritten_other", items=", ".join(f"{k} ({v})" for k, v in s["other"].items())))

        backup_dir = settings_dir / "backups"
        backup = make_backup(target, backup_dir, int(cfg["keep_backups"]))
        log(t("backup_created", path=backup))

        deploy(work_path, target)
        log(t("deployed", target=target))
        return EXIT_OK
    finally:
        src.close()
        dst.close()


if __name__ == "__main__":
    sys.exit(main())
