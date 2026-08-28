#!/bin/sh
set -eu

if [ "$#" -ne 2 ]; then
    echo "usage: $0 BUNDLE_DIR EXPECTED_ARCH" >&2
    exit 2
fi

BUNDLE_DIR=$1
EXPECTED_ARCH=$2
EXECUTABLE="$BUNDLE_DIR/robot-thermal-monitoring"

test -x "$EXECUTABLE"
FILE_OUTPUT=$(file "$EXECUTABLE")
printf '%s\n' "$FILE_OUTPUT"
case "$EXPECTED_ARCH:$FILE_OUTPUT" in
    amd64:*x86-64*) ;;
    arm64:*aarch64*) ;;
    *)
        echo "ELF architecture does not match $EXPECTED_ARCH" >&2
        exit 1
        ;;
esac

SMOKE_ROOT=$(mktemp -d)
trap 'rm -rf "$SMOKE_ROOT"' EXIT HUP INT TERM
cp -a "$BUNDLE_DIR" "$SMOKE_ROOT/robot-thermal-monitoring"

set +e
xvfb-run -a timeout --signal=TERM 15s \
    "$SMOKE_ROOT/robot-thermal-monitoring/robot-thermal-monitoring"
STATUS=$?
set -e

if [ "$STATUS" -ne 124 ]; then
    echo "Dashboard exited unexpectedly during the GUI smoke test (status=$STATUS)" >&2
    if [ -f "$SMOKE_ROOT/robot-thermal-monitoring/logs/startup-error.log" ]; then
        cat "$SMOKE_ROOT/robot-thermal-monitoring/logs/startup-error.log" >&2
    fi
    exit 1
fi

test -s "$SMOKE_ROOT/robot-thermal-monitoring/config.json"

if find "$BUNDLE_DIR" -type f \( \
    -name '*.env' -o \
    -name 'config.json' -o \
    -name '*.key' -o \
    -name '*.p12' \
\) -print -quit | grep -q .; then
    echo "Runtime configuration or credential material was bundled" >&2
    exit 1
fi

# Public CA bundles commonly use .pem. Reject private-key content without
# treating certifi's public trust store as a credential leak.
if grep -IRIlE --include='*.pem' \
    'BEGIN ([A-Z0-9]+ )?PRIVATE KEY' "$BUNDLE_DIR" | grep -q .; then
    echo "Private key material was bundled" >&2
    exit 1
fi

echo "GUI smoke test passed for $EXPECTED_ARCH"
