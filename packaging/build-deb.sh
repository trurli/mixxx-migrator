#!/usr/bin/env bash
# Builds the deb package packaging/mixxx-migrator_<VERSION>_all.deb.
#
# Usage:    packaging/build-deb.sh [VERSION]
# Default:  VERSION is read from mixxx-migrator.py (--version).
# Needs:    dpkg-deb (Debian/Ubuntu); lintian is run too if installed.
set -euo pipefail
cd "$(dirname "$0")/.."

VERSION="${1:-$(python3 mixxx-migrator.py --version | awk '{print $2}')}"
PKGROOT="packaging/build/mixxx-migrator-$VERSION"
DEB="packaging/mixxx-migrator_${VERSION}_all.deb"

rm -rf packaging/build
mkdir -p "$PKGROOT/DEBIAN" "$PKGROOT/usr/bin" "$PKGROOT/usr/share/doc/mixxx-migrator"

install -m 755 mixxx-migrator.py "$PKGROOT/usr/bin/mixxx-migrator"
install -m 644 LICENSE "$PKGROOT/usr/share/doc/mixxx-migrator/copyright"
# Docs per Debian convention: everything packed (.gz), only copyright stays readable
for f in README.md README.de.md README.fr.md mixxx-migrator.example.toml; do
    gzip -9 -c "$f" > "$PKGROOT/usr/share/doc/mixxx-migrator/$f.gz"
    chmod 644 "$PKGROOT/usr/share/doc/mixxx-migrator/$f.gz"
done

cat > "$PKGROOT/DEBIAN/control" <<EOF
Package: mixxx-migrator
Version: $VERSION
Section: utils
Priority: optional
Architecture: all
Depends: python3 (>= 3.11)
Maintainer: Jakob Steltner
Homepage: https://github.com/trurli/mixxx-migrator
Description: Sync a Mixxx database between machines, with path correction
 Copies a Mixxx database (mixxxdb.sqlite) from one machine onto another,
 rewrites the stored paths to the local ones and can push changes back to a
 central database file in a synced folder (--reverse).
EOF

dpkg-deb --root-owner-group --build "$PKGROOT" "$DEB"
if command -v lintian >/dev/null; then lintian "$DEB" || true; fi
echo "built: $DEB"
