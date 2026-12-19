# mixxx-migrator

[English: README.md](README.md) · [Français: README.fr.md](README.fr.md)

Synchronisiert die Mixxx-Datenbank (`mixxxdb.sqlite`) von Rechner B auf Rechner A.
Das Tool läuft auf **A**, nimmt eine bereits von **B** synchronisierte
Datenbank-Datei (z. B. per Syncthing), schreibt die Pfade in den Tabellen
`directories` und `track_locations` auf die korrekten Pfade von A um und kopiert
das Ergebnis in den Settings-Ordner von A. Mit `--reverse` wird die Richtung
vertauscht: Die lokale Datenbank wird auf eine zentrale Datenbankdatei in einem
synchronisierten Ordner (z. B. Dropbox/Syncthing) kopiert, damit Änderungen nach
einer Session zurückgespielt werden können (siehe unten).

Nur Python-Standardbibliothek (Python >= 3.11, `tomllib`). Läuft auf **Linux,
macOS und Windows** (Lock via `fcntl`/`msvcrt`, Prozessprüfung via `/proc` /
`pgrep` / Windows-Toolhelp-Snapshot).

Lokalisiert auf **Englisch, Deutsch und Französisch**: per `--lang en|de|fr`,
Config-Schlüssel `language` oder die Umgebungsvariable `LANG`/`LC_MESSAGES`/`LC_ALL`.

Der Default für `settings_dir` ist plattformabhängig: `~/.mixxx` unter Linux,
`~/Library/Application Support/Mixxx` unter macOS, `%APPDATA%\Mixxx` unter Windows.

## Beispiel

Minimaler Aufruf — nur `--source-db` ist Pflicht (der Settings-Ordner fällt auf
den plattformabhängigen Mixxx-Default zurück, siehe oben):

```bash
python3 mixxx-migrator.py --source-db /pfad/zu/syncthing/mixxxdb.sqlite
```

Für alles Weitere (eigener Settings-Ordner, Backup-Anzahl, Path-Mapping,
Prüfungen, ...) siehe Konfiguration unten, oder kopiere
`mixxx-migrator.example.toml` an einen der Config-Suchpfade.

## Voraussetzung

**Mixxx darf während des Laufs nicht laufen** — Mixxx überschreibt die Datenbank
beim Beenden und würde das Ergebnis des Syncs zunichtemachen. Defaultmäßig prüft
das Tool, ob ein Prozess namens `mixxx` läuft, und bricht mit Exit-Code 6 ab
(`check_mixxx_running = false` bzw. `--no-check-mixxx-running` deaktiviert die Prüfung).

## Ablauf

1. Prüfung, ob ein `mixxx`-Prozess läuft (default an, Exit-Code 6 falls ja).
2. Ziel-DB `<settings_dir>/<db_filename>` auf A wird read-only geöffnet; daraus
   werden die korrekten Ziel-Pfade (`SELECT directory FROM directories`) und die
   Schema-Version gelesen.
3. Quell-DB (B) wird read-only geöffnet; Schema-Version und Quell-Directories werden
   gelesen. ** Stimmen die Schema-Versionen (`mixxx.schema.version`) nicht überein,
   bricht das Tool ab (Exit-Code 5).**
4. Pfad-Mapping Quelle -> Ziel wird berechnet (Auto-Detect oder explizites `path_map`).
5. Von der Quell-DB wird eine konsistente Arbeitskopie erstellt; darin werden in
   einer Transaktion umgeschrieben:
   - `directories.directory`
   - `track_locations.directory` und `track_locations.location` (`location = directory || <sep> || filename`)
   - `LibraryHashes.directory_path`
   - die Spalten `location`/`analyze_path` der Fremdformat-Tabellen
     (`itunes_library`, `traktor_library`, `rhythmbox_library`,
     `rekordbox_library`, `serato_library`), falls diese Tabellen existieren und
     befüllt sind (`<altes Directory><sep><Rest>` -> `<neues Directory><sep><Rest>`)
   Danach `PRAGMA integrity_check` (muss `ok` sein) und Vergleich von
   `PRAGMA foreign_key_check` vor/nach dem Umbau (darf keine neuen Verstöße erzeugen).
6. **Datei-Existenz-Prüfung** (default an, Exit-Code 7 bei fehlenden Dateien): jeder
   umgeschriebene `track_locations.location` wird gegen das lokale Dateisystem geprüft —
   die Musik muss zu diesem Zeitpunkt bereits synchronisiert sein (z. B. per Syncthing).
   `--allow-missing-files` stuft das auf eine Warnung herab; `--no-check-files-exist`
   deaktiviert die Prüfung.
7. Von der bestehenden Ziel-DB wird ein Backup nach
   `<settings_dir>/backups/<db_filename>.<UTC-Zeitstempel>.bak` gelegt; die ältesten
   Backups werden gelöscht, bis nur noch `keep_backups` übrig sind.
8. Die Arbeitskopie wird atomar per `os.replace` an die Stelle der Ziel-DB verschoben.

Der Datei-Sync der Musik und der DB von B nach A (z. B. Syncthing) ist **nicht**
Teil dieses Tools.

## Reverse-Sync: zentrale Datenbank in einem synchronisierten Ordner

Liegt die Datenbankdatei selbst in einem zwischen Rechnern synchronisierten
Ordner (Dropbox, Syncthing, ...), kann man nach einer Session die lokalen
Änderungen zurückspielen:

```bash
python3 mixxx-migrator.py --reverse --source-db /pfad/zu/syncthing/mixxxdb.sqlite
```

`--reverse` vertauscht Quelle und Ziel des Kopiervorgangs: Die lokale Datenbank
(`<settings_dir>/<db_filename>`) wird über die zentrale Datei kopiert. Ein Backup
wird nach `backups/` neben die zentrale Datei gelegt, es werden nur die letzten
`keep_backups` aufgehoben. Es werden keine Pfade umgeschrieben und keine
Datei-Existenz geprüft — die zentrale Datei ist nur ein Transportfile zwischen
den Rechnern. Auf dem nächsten Rechner passt ein normaler Vorwärts-Sync die
Pfade wieder für diesen Rechner an:

```
Rechner A: Vorwärts-Sync -> Mixxx-Session -> --reverse
Rechner B: Vorwärts-Sync -> Mixxx-Session -> --reverse
...
```

Hinweis: Nach einem Reverse-Sync enthält die zentrale Datei die Pfade des
zuletzt synchronisierenden Rechners. Ein Vorwärts-Sync auf einem anderen Rechner
muss diese Pfade also mappen können: Bei je genau einem Directory auf beiden
Seiten greift das automatische 1:1-Mapping, sonst ergänzt man auf dem empfangenden
Rechner einen `path_map`-Eintrag für die Quell-Pfade. Die zentrale Datei darf nie
direkt mit Mixxx geöffnet werden.

## Konfiguration

Alle Optionen können in einer TOML-Datei gesetzt und per CLI überschrieben werden:

```bash
python3 mixxx-migrator.py --config mixxx-migrator.toml
# oder direkt:
python3 mixxx-migrator.py --source-db /pfad/zu/B/mixxxdb.sqlite --settings-dir ~/.mixxx
```

**Suchreihenfolge der Config**: 1. `--config PFAD` (muss existieren, sonst Exit-Code 2),
2. `./mixxx-migrator.toml` im aktuellen Arbeitsverzeichnis,
3. Nutzer-Config-Verzeichnis: `$XDG_CONFIG_HOME/mixxx-migrator/mixxx-migrator.toml` bzw.
   `~/.config/mixxx-migrator/mixxx-migrator.toml` (POSIX),
   `%APPDATA%\mixxx-migrator\mixxx-migrator.toml` (Windows).
Wird keine Config gefunden, gelten Defaults + CLI-Argumente. Die geladene Datei
wird als `Config-Datei: ...` ausgegeben.

Siehe `mixxx-migrator.example.toml` für alle Optionen:

| Option | Default | Bedeutung |
|---|---|---|
| `language` | `auto` | Sprache der Meldungen: `en`, `de`, `fr` oder `auto` (aus `LANG`-Env) |
| `settings_dir` | plattformabhängig (s. oben) | Mixxx-Settings-Ordner auf A |
| `db_filename` | `mixxxdb.sqlite` | Dateiname der DB im Settings-Ordner |
| `source_db` | – (Pflicht) | Datenbank von Rechner B |
| `keep_backups` | `5` | Anzahl aufgehobener Backups |
| `dry_run` | `false` | nur anzeigen, nichts schreiben |
| `reverse` | `false` | lokale DB mit Backup über die zentrale `--source-db`-Datei kopieren (Pfade werden beim nächsten Vorwärts-Sync angepasst) |
| `expected_schema_version` | – | Soll-Schema-Version beider DBs |
| `allow_schema_mismatch` | `false` | trotz Schema-Mismatch fortfahren |
| `check_mixxx_running` | `true` | abbrechen, wenn ein `mixxx`-Prozess läuft |
| `check_files_exist` | `true` | abbrechen, wenn umgeschriebene Track-Dateien lokal nicht existieren |
| `allow_missing_files` | `false` | bei fehlenden Track-Dateien nur warnen |
| `path_map` | `{}` | explizite Prefix-Mappings `"<alt>" = "<neu>"`, längstes Präfix gewinnt |

### Automatisches Mapping

Ohne `path_map` wird automatisch gemappt: je genau 1 Directory auf beiden Seiten -> 1:1;
auf A genau 1 -> alle B-Directories dorthin; auf B genau 1 -> auf das erste (alphabetisch
sortierte) A-Directory. Bei mehreren Directories auf beiden Seiten ohne `path_map`
bricht das Tool mit Exit-Code 3 ab.

## Exit-Codes

| Code | Bedeutung |
|---|---|
| 0 | Erfolg |
| 2 | Config-/Pfadfehler (fehlende Dateien, ungültige Optionen) |
| 3 | Pfad-Mapping nicht eindeutig (path_map nötig) |
| 4 | Datenbankfehler (settings/directories fehlt, integrity_check, FK-Regression) |
| 5 | Schema-Versions-Mismatch |
| 6 | Mixxx läuft noch (Prüfung aktiv) |
| 7 | Track-Dateien fehlen lokal (Existenz-Prüfung aktiv) |

## Tests

```bash
python3 -m pytest tests/ -v
```

Die Tests verwenden `example-data/mixxxdb.sqlite` als Datenbank von B und bauen
Ziel-DBs in temporären Verzeichnissen auf.

## Lizenz

Copyright (C) 2026 Jakob Steltner.

Dieses Programm ist freie Software: Sie können es unter den Bedingungen der GNU
General Public License, wie von der Free Software Foundation veröffentlicht,
weiterverbreiten und/oder modifizieren — entweder gemäß Version 3 der Lizenz oder
(nach Ihrer Wahl) jeder späteren Version. Den vollständigen Text finden Sie in
[LICENSE](LICENSE).

Dieses Programm wird in der Hoffnung verbreitet, dass es nützlich ist, aber OHNE
JEDE GEWÄHRLEISTUNG; sogar ohne die implizite Gewährleistung der MARKTGÄNGIGKEIT
oder EIGNUNG FÜR EINEN BESTIMMTEN ZWECK. Details siehe GNU General Public License.
