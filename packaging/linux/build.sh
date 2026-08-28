#!/bin/sh
set -eu

PROJECT_ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
VERSION=${1:-0.1.0}

case "$VERSION" in
    *[!0-9A-Za-z.+~-]*|'')
        echo "Invalid Debian package version: $VERSION" >&2
        exit 2
        ;;
esac

ARCH=$(dpkg --print-architecture)
case "$ARCH" in
    amd64|arm64) ;;
    *)
        echo "Unsupported package architecture: $ARCH" >&2
        exit 2
        ;;
esac

BUILD_ROOT="$PROJECT_ROOT/.packaging-build/$ARCH"
DIST_ROOT="$PROJECT_ROOT/dist-packaging"
PYINSTALLER_DIST="$BUILD_ROOT/dist"
PYINSTALLER_WORK="$BUILD_ROOT/pyinstaller"
SPEC="$PROJECT_ROOT/packaging/linux/ThermoGuard-linux.spec"

mkdir -p "$BUILD_ROOT" "$DIST_ROOT"
rm -rf "$PYINSTALLER_DIST" "$PYINSTALLER_WORK" "$BUILD_ROOT/deb-root"

cd "$PROJECT_ROOT"
python -m PyInstaller \
    --noconfirm \
    --clean \
    --distpath "$PYINSTALLER_DIST" \
    --workpath "$PYINSTALLER_WORK" \
    "$SPEC"

BUNDLE="$PYINSTALLER_DIST/ThermoGuard"
EXECUTABLE="$BUNDLE/thermoguard-dashboard"
test -x "$EXECUTABLE"

COMMIT=$(git rev-parse HEAD 2>/dev/null || printf 'unknown')
PYTHON_VERSION=$(python -c 'import platform; print(platform.python_version())')
cat > "$BUNDLE/BUILD-MANIFEST.txt" <<EOF
product=ThermoGuard
version=$VERSION
architecture=$ARCH
os=Ubuntu 22.04 compatible GNU/Linux
python=$PYTHON_VERSION
git_commit=$COMMIT
configuration=external-not-bundled
credentials=external-not-bundled
hardware_validation=required
EOF

cp "$PROJECT_ROOT/packaging/linux/README.md" "$BUNDLE/README-LINUX.md"

TAR_NAME="ThermoGuard-linux-$ARCH-$VERSION.tar.gz"
tar -C "$PYINSTALLER_DIST" -czf "$DIST_ROOT/$TAR_NAME" ThermoGuard

DEB_ROOT="$BUILD_ROOT/deb-root"
PACKAGE_NAME=thermoguard-dashboard
DEB_NAME="${PACKAGE_NAME}_${VERSION}_${ARCH}.deb"
mkdir -p \
    "$DEB_ROOT/DEBIAN" \
    "$DEB_ROOT/opt/thermoguard/portable" \
    "$DEB_ROOT/usr/bin" \
    "$DEB_ROOT/usr/share/doc/$PACKAGE_NAME"
cp -a "$BUNDLE" "$DEB_ROOT/opt/thermoguard/portable/ThermoGuard"
install -m 0755 \
    "$PROJECT_ROOT/packaging/linux/thermoguard-dashboard" \
    "$DEB_ROOT/usr/bin/thermoguard-dashboard"
install -m 0644 \
    "$PROJECT_ROOT/packaging/linux/README.md" \
    "$DEB_ROOT/usr/share/doc/$PACKAGE_NAME/README.md"

cat > "$DEB_ROOT/DEBIAN/control" <<EOF
Package: $PACKAGE_NAME
Version: $VERSION
Section: utils
Priority: optional
Architecture: $ARCH
Maintainer: ThermoGuard Project
Depends: libgl1, libglib2.0-0, libx11-6, libxext6, libxrender1, libsm6, libice6, libimage-exiftool-perl
Description: ThermoGuard thermal monitoring dashboard
 Portable Ubuntu 22.04 dashboard build for amd64 and JetPack 6 arm64.
 Site configuration, credentials, captured data, and database services are
 intentionally not included in this package.
EOF

dpkg-deb --root-owner-group --build "$DEB_ROOT" "$DIST_ROOT/$DEB_NAME"

sha256sum \
    "$DIST_ROOT/$TAR_NAME" \
    "$DIST_ROOT/$DEB_NAME" \
    > "$DIST_ROOT/SHA256SUMS-$ARCH"

printf '%s\n' \
    "$DIST_ROOT/$TAR_NAME" \
    "$DIST_ROOT/$DEB_NAME" \
    "$DIST_ROOT/SHA256SUMS-$ARCH"
