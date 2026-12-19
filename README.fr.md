# mixxx-migrator

[English: README.md](README.md) · [Deutsch: README.de.md](README.de.md)

Synchronise la base de données Mixxx (`mixxxdb.sqlite`) de la machine B vers la
machine A. L'outil s'exécute sur **A**, prend un fichier de base de données de
**B** déjà synchronisé (p. ex. via Syncthing), réécrit les chemins dans les tables
`directories` et `track_locations` avec les chemins corrects sur A, et copie le
résultat dans le dossier des réglages de A. Avec `--reverse`, la direction est
inversée : la base locale est copiée sur un fichier de base central dans un
dossier synchronisé (p. ex. Dropbox/Syncthing), afin de renvoyer les modifications
après une session (voir ci-dessous).

Bibliothèque standard uniquement (Python >= 3.11, `tomllib`). Fonctionne sur
**Linux, macOS et Windows** (verrou via `fcntl`/`msvcrt`, vérification de processus
via `/proc` / `pgrep` / snapshot Toolhelp Windows).

Localisé en **anglais, allemand et français** : via `--lang en|de|fr`, la clé de
config `language`, ou la variable d'environnement `LANG`/`LC_MESSAGES`/`LC_ALL`.

Le `settings_dir` par défaut dépend de la plateforme : `~/.mixxx` sous Linux,
`~/Library/Application Support/Mixxx` sous macOS, `%APPDATA%\\Mixxx` sous Windows.

## Exemple

Appel minimal — seul `--source-db` est obligatoire (le dossier des réglages prend
la valeur par défaut de la plateforme, voir ci-dessus) :

```bash
python3 mixxx-migrator.py --source-db /chemin/vers/syncthing/mixxxdb.sqlite
```

Pour tout le reste (dossier des réglages personnalisé, nombre de sauvegardes,
mapping de chemins, vérifications, ...), voir Configuration ci-dessous, ou copie
`mixxx-migrator.example.toml` vers l'un des chemins de recherche de la config.

## Prérequis

**Mixxx ne doit pas être en cours d'exécution pendant que cet outil tourne** —
Mixxx écrase la base de données en quittant et annulerait le résultat de la
synchronisation. Par défaut, l'outil vérifie si un processus nommé `mixxx` est en
cours d'exécution et s'interrompt avec le code de sortie 6
(`check_mixxx_running = false` ou `--no-check-mixxx-running` désactive la
vérification).

## Déroulement

1. Vérification qu'un processus `mixxx` est en cours (par défaut oui, code de
   sortie 6 si oui).
2. La BD cible `<settings_dir>/<db_filename>` sur A est ouverte en lecture seule ;
   les chemins cibles corrects (`SELECT directory FROM directories`) et la version
   de schéma y sont lus.
3. La BD source (B) est ouverte en lecture seule ; la version de schéma et les
   répertoires source sont lus. **Si les versions de schéma
   (`mixxx.schema.version`) ne correspondent pas, l'outil s'interrompt (code de
   sortie 5).**
4. Le mapping de chemins source -> cible est calculé (auto-détection ou `path_map`
   explicite).
5. Une copie de travail cohérente de la BD source est créée ; dans une seule
   transaction, les éléments suivants sont réécrits :
   - `directories.directory`
   - `track_locations.directory` et `track_locations.location`
     (`location = directory || <sep> || filename`)
   - `LibraryHashes.directory_path`
   - les colonnes `location`/`analyze_path` des tables de bibliothèques externes
     (`itunes_library`, `traktor_library`, `rhythmbox_library`,
     `rekordbox_library`, `serato_library`), si ces tables existent et sont
     remplies (`<ancien répertoire><sep><reste>` -> `<nouveau répertoire><sep><reste>`)
   Ensuite `PRAGMA integrity_check` (doit renvoyer `ok`) et comparaison de
   `PRAGMA foreign_key_check` avant/après la réécriture (ne doit pas introduire de
   nouvelles violations).
6. **Vérification de l'existence des fichiers** (par défaut oui, code de sortie 7 si
   des fichiers manquent) : chaque `track_locations.location` réécrit est vérifié
   par rapport au système de fichiers local — la musique doit déjà être
   synchronisée à ce moment (p. ex. via Syncthing). `--allow-missing-files`
   rétrograde cela en avertissement ; `--no-check-files-exist` désactive la
   vérification.
7. Une sauvegarde de la BD cible existante est écrite vers
   `<settings_dir>/backups/<db_filename>.<horodatage UTC>.bak` ; les sauvegardes
   les plus anciennes sont supprimées jusqu'à ce qu'il n'en reste que `keep_backups`.
8. La copie de travail est déplacée de façon atomique (`os.replace`) à
   l'emplacement de la BD cible.

La synchronisation des fichiers de la musique et de la BD de B vers A (p. ex.
Syncthing) ne fait **pas** partie de cet outil.

## Sync reverse : base centrale dans un dossier synchronisé

Si le fichier de la base de données se trouve dans un dossier synchronisé entre
machines (Dropbox, Syncthing, ...), vous pouvez renvoyer vos modifications
locales après une session :

```bash
python3 mixxx-migrator.py --reverse --source-db /chemin/vers/syncthing/mixxxdb.sqlite
```

`--reverse` inverse la source et la cible de la copie : la base locale
(`<settings_dir>/<db_filename>`) est copiée par-dessus le fichier central. Une
sauvegarde est écrite dans `backups/` à côté du fichier central et seules les
`keep_backups` dernières sont conservées. Aucun chemin n'est réécrit et aucune
vérification d'existence de fichiers n'est effectuée — le fichier central n'est
qu'un fichier de transport entre machines. Sur la machine suivante, un sync
forward normal réajuste les chemins pour cette machine :

```
machine A : sync forward -> session Mixxx -> --reverse
machine B : sync forward -> session Mixxx -> --reverse
...
```

Remarque : après un sync reverse, le fichier central contient les chemins de la
machine qui a synchronisé en dernier. Un sync forward sur une autre machine doit
donc pouvoir mapper ces chemins : avec exactement un répertoire de chaque côté,
le mapping automatique 1:1 s'applique, sinon ajoutez sur la machine réceptrice une
entrée `path_map` pour les chemins source. N'ouvrez jamais le fichier central
directement avec Mixxx.

## Configuration

Toutes les options peuvent être définies dans un fichier TOML et écrasées via la
CLI :

```bash
python3 mixxx-migrator.py --config mixxx-migrator.toml
# ou directement :
python3 mixxx-migrator.py --source-db /chemin/vers/B/mixxxdb.sqlite --settings-dir ~/.mixxx
```

**Ordre de recherche de la config** : 1. `--config CHEMIN` (doit exister, sinon
code de sortie 2), 2. `./mixxx-migrator.toml` dans le répertoire de travail
courant, 3. répertoire de config utilisateur :
`$XDG_CONFIG_HOME/mixxx-migrator/mixxx-migrator.toml` ou
`~/.config/mixxx-migrator/mixxx-migrator.toml` (POSIX),
`%APPDATA%\\mixxx-migrator\\mixxx-migrator.toml` (Windows).
Si aucun fichier de config n'est trouvé, les valeurs par défaut + les arguments
CLI sont utilisés. Le fichier chargé est affiché comme `Fichier de config : ...`.

Voir `mixxx-migrator.example.toml` pour toutes les options :

| Option | Défaut | Signification |
|---|---|---|
| `language` | `auto` | langue des messages : `en`, `de`, `fr` ou `auto` (depuis `LANG` env) |
| `settings_dir` | dépend de la plateforme (voir ci-dessus) | dossier des réglages Mixxx sur A |
| `db_filename` | `mixxxdb.sqlite` | nom du fichier de la BD dans le dossier des réglages |
| `source_db` | – (obligatoire) | base de données de la machine B |
| `keep_backups` | `5` | nombre de sauvegardes à conserver |
| `dry_run` | `false` | afficher uniquement, ne rien écrire |
| `reverse` | `false` | copier la BD locale (avec sauvegarde) par-dessus le fichier central `--source-db` (les chemins sont réajustés au prochain sync forward) |
| `expected_schema_version` | – | version de schéma requise des deux BD |
| `allow_schema_mismatch` | `false` | continuer malgré un écart de schéma |
| `check_mixxx_running` | `true` | interrompre si un processus `mixxx` est en cours |
| `check_files_exist` | `true` | interrompre si les fichiers de morceaux réécrits n'existent pas localement |
| `allow_missing_files` | `false` | n'avertir que si des fichiers de morceaux manquent |
| `path_map` | `{}` | mappings de préfixes explicites `"<ancien>" = "<nouveau>"`, le préfixe le plus long gagne |

### Mapping automatique

Sans `path_map`, le mapping est automatique : exactement 1 répertoire de chaque
côté -> 1:1 ; exactement 1 sur A -> tous les répertoires de B y sont mappés ;
exactement 1 sur B -> mapping vers le premier répertoire de A (trié par ordre
alphabétique). Avec plusieurs répertoires des deux côtés et sans `path_map`,
l'outil s'interrompt avec le code de sortie 3.

## Codes de sortie

| Code | Signification |
|---|---|
| 0 | succès |
| 2 | erreur de config/chemin (fichiers manquants, options invalides) |
| 3 | mapping de chemins non unique (`path_map` nécessaire) |
| 4 | erreur de base de données (settings/directories manquant, integrity_check, régression FK) |
| 5 | écart de version de schéma |
| 6 | Mixxx est encore en cours d'exécution (vérification active) |
| 7 | fichiers de morceaux manquants localement (vérification d'existence active) |

## Tests

```bash
python3 -m pytest tests/ -v
```

Les tests utilisent `example-data/mixxxdb.sqlite` comme base de données de B et
construisent des BD cibles dans des répertoires temporaires.

## Licence

Copyright (C) 2026 Jakob Steltner.

Ce programme est un logiciel libre : vous pouvez le redistribuer et/ou le
modifier selon les termes de la Licence Publique Générale GNU telle que publiée
par la Free Software Foundation — soit la version 3 de la licence, soit (à votre
gré) toute version ultérieure. Le texte complet se trouve dans
[LICENSE](LICENSE).

Ce programme est distribué dans l'espoir qu'il soit utile, mais SANS AUCUNE
GARANTIE ; sans même la garantie implicite de COMMERCIALISATION ou d'ADÉQUATION
À UN USAGE PARTICULIER. Voir la Licence Publique Générale GNU pour plus de
détails.
