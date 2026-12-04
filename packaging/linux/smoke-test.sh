#!/bin/sh
set -eu

if [ "$#" -ne 2 ]; then
    echo "usage: $0 BUNDLE_DIR_OR_TAR_GZ EXPECTED_ARCH" >&2
    exit 2
fi

EXPECTED_ARCH=$2
SMOKE_ROOT=$(mktemp -d)
trap 'rm -rf "$SMOKE_ROOT"' EXIT
trap 'exit 1' HUP INT TERM
BUNDLE_DIR="$SMOKE_ROOT/robot-thermal-monitoring"
if [ -d "$1" ]; then
    cp -a "$1" "$BUNDLE_DIR"
else
    tar -xzf "$1" -C "$SMOKE_ROOT"
fi
EXECUTABLE="$BUNDLE_DIR/robot-thermal-monitoring"

if [ ! -x "$EXECUTABLE" ]; then
    echo "Missing executable: robot-thermal-monitoring/robot-thermal-monitoring" >&2
    exit 1
fi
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

FORBIDDEN=$(find "$SMOKE_ROOT" \( \
    -name '*.env' -o \
    \( -name '.env.*' ! -name '.env.example' \) -o \
    -name 'config.json' -o \
    -name 'thermal_to_rgb.npy' -o \
    -name 'thermal_dataset' -o \
    -name 'logs' -o \
    -name '*.log' -o \
    -name '*.key' -o \
    -name '*.p12' \
\) -print -quit)
if [ -n "$FORBIDDEN" ]; then
    printf 'Runtime state or credentials in package: %s\n' "${FORBIDDEN#"$SMOKE_ROOT"/}" >&2
    exit 1
fi

# Public CA bundles commonly use .pem. Reject private-key content without
# treating certifi's public trust store as a credential leak.
if grep -rIqE --include='*.pem' 'BEGIN ([A-Z0-9]+ )?PRIVATE KEY' "$SMOKE_ROOT"; then
    echo "Private key material was bundled" >&2
    exit 1
elif [ "$?" -ne 1 ]; then
    echo "Could not inspect bundled PEM files" >&2
    exit 1
fi

# Start with a temporary home and route the dashboard's HTTP probes to loopback.
STATUS=0
env -i HOME="$SMOKE_ROOT" PATH="$PATH" LANG=C.UTF-8 ALL_PROXY=http://127.0.0.1:9 \
    xvfb-run -a timeout --kill-after=5s 15s "$EXECUTABLE" || STATUS=$?

if [ "$STATUS" -ne 124 ]; then
    echo "Dashboard exited unexpectedly during the GUI smoke test (status=$STATUS)" >&2
    if [ -f "$BUNDLE_DIR/logs/startup-error.log" ]; then
        cat "$BUNDLE_DIR/logs/startup-error.log" >&2
    fi
    exit 1
fi
if [ ! -s "$BUNDLE_DIR/config.json" ]; then
    echo "Dashboard did not create config.json" >&2
    exit 1
fi

echo "GUI smoke test passed for $EXPECTED_ARCH"
