#!/bin/sh
set -eu

PROJECT_ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/../.." && pwd)
VERSION=${1:-2.0.0}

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
SPEC="$PROJECT_ROOT/packaging/linux/robot-thermal-monitoring-linux.spec"

mkdir -p "$BUILD_ROOT" "$DIST_ROOT"
rm -rf "$PYINSTALLER_DIST" "$PYINSTALLER_WORK" "$BUILD_ROOT/deb-root"

cd "$PROJECT_ROOT"
python -m PyInstaller \
    --noconfirm \
    --clean \
    --distpath "$PYINSTALLER_DIST" \
    --workpath "$PYINSTALLER_WORK" \
    "$SPEC"

BUNDLE_NAME=robot-thermal-monitoring
BUNDLE="$PYINSTALLER_DIST/$BUNDLE_NAME"
EXECUTABLE="$BUNDLE/robot-thermal-monitoring"
test -x "$EXECUTABLE"

COMMIT=$(git rev-parse HEAD 2>/dev/null || printf 'unknown')
PYTHON_VERSION=$(python -c 'import platform; print(platform.python_version())')
cat > "$BUNDLE/BUILD-MANIFEST.txt" <<EOF
product=로봇 열화상 모니터링
product_slug=robot-thermal-monitoring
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

TAR_NAME="robot-thermal-monitoring-linux-$ARCH-$VERSION.tar.gz"
tar -C "$PYINSTALLER_DIST" -czf "$DIST_ROOT/$TAR_NAME" "$BUNDLE_NAME"

DEB_ROOT="$BUILD_ROOT/deb-root"
PACKAGE_NAME=robot-thermal-monitoring
DEB_NAME="${PACKAGE_NAME}_${VERSION}_${ARCH}.deb"
mkdir -p \
    "$DEB_ROOT/DEBIAN" \
    "$DEB_ROOT/opt/robot-thermal-monitoring/portable" \
    "$DEB_ROOT/usr/bin" \
    "$DEB_ROOT/usr/share/doc/$PACKAGE_NAME"
cp -a "$BUNDLE" "$DEB_ROOT/opt/robot-thermal-monitoring/portable/$BUNDLE_NAME"
install -m 0755 \
    "$PROJECT_ROOT/packaging/linux/robot-thermal-monitoring" \
    "$DEB_ROOT/usr/bin/robot-thermal-monitoring"
ln -s robot-thermal-monitoring "$DEB_ROOT/usr/bin/thermoguard-dashboard"
install -m 0644 \
    "$PROJECT_ROOT/packaging/linux/README.md" \
    "$DEB_ROOT/usr/share/doc/$PACKAGE_NAME/README.md"

cat > "$DEB_ROOT/DEBIAN/control" <<EOF
Package: $PACKAGE_NAME
Version: $VERSION
Section: utils
Priority: optional
Architecture: $ARCH
Maintainer: 로봇 열화상 모니터링 Project
Depends: libgl1, libglib2.0-0, libx11-6, libxext6, libxrender1, libxft2, libfontconfig1, libsm6, libice6, libimage-exiftool-perl, fonts-noto-cjk
Conflicts: thermoguard-dashboard
Replaces: thermoguard-dashboard
Provides: thermoguard-dashboard
Description: 로봇 열화상 모니터링 dashboard
 Portable Ubuntu 22.04 dashboard build for amd64 and JetPack 6 arm64.
 Site configuration, credentials, captured data, and database services are
 intentionally not included in this package.
EOF

dpkg-deb --root-owner-group --build "$DEB_ROOT" "$DIST_ROOT/$DEB_NAME"

(cd "$DIST_ROOT" && sha256sum \
    "$TAR_NAME" \
    "$DEB_NAME" \
    > "SHA256SUMS-$ARCH")

printf '%s\n' \
    "$DIST_ROOT/$TAR_NAME" \
    "$DIST_ROOT/$DEB_NAME" \
    "$DIST_ROOT/SHA256SUMS-$ARCH"
