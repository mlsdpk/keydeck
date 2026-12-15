#!/bin/bash
# Builds TeXKey.app with swiftc and installs it.
#
#   build.sh [--prefix DIR] [--skip-sign]
#
# --prefix DIR   install DIR/TeXKey.app (default ~/Applications)
# --skip-sign    do not ad-hoc sign the bundle
#
# SwiftPM is not used because it fails with some Command Line Tools releases.
set -euo pipefail

usage() { echo "usage: $(basename "$0") [--prefix DIR] [--skip-sign]"; }
die() { echo "build.sh: $*" >&2; exit 1; }

PREFIX="$HOME/Applications"
SIGN=1
while [ $# -gt 0 ]; do
    case "$1" in
        --prefix) [ $# -ge 2 ] || die "--prefix needs a directory"; PREFIX="$2"; shift 2 ;;
        --prefix=*) PREFIX="${1#--prefix=}"; shift ;;
        --skip-sign) SIGN=0; shift ;;
        -h|--help) usage; exit 0 ;;
        *) usage >&2; exit 2 ;;
    esac
done

APP_SRC="$(cd "$(dirname "$0")/.." && pwd)"
BUILD="$APP_SRC/build"
APP="$PREFIX/TeXKey.app"
BUNDLE_ID="io.github.mlsdpk.texkey"
VERSION="$(tr -d '[:space:]' < "$APP_SRC/VERSION")"

[ "$(uname -s)" = "Darwin" ] || die "TeXKey builds only on macOS"
command -v xcrun >/dev/null 2>&1 || die "xcrun not found. Install the Command Line Tools with: xcode-select --install"
SWIFTC="$(xcrun --find swiftc 2>/dev/null)" || die "swiftc not found. Install the Command Line Tools with: xcode-select --install"
SDK="$(xcrun --sdk macosx --show-sdk-path 2>/dev/null)" || die "macOS SDK not found. Install the Command Line Tools with: xcode-select --install"
[ -d "$SDK" ] || die "macOS SDK not found at $SDK"

mkdir -p "$BUILD"
cat > "$BUILD/Version.swift" <<EOF
enum AppInfo {
    static let version = "$VERSION"
}
EOF

# Keynote 16 requires macOS 26. Both architectures compile in parallel, then lipo joins them.
echo "==> compiling TeXKey $VERSION (arm64, x86_64)"
PIDS=()
for ARCH in arm64 x86_64; do
    "$SWIFTC" -O -swift-version 5 \
        -target "$ARCH-apple-macos26.0" -sdk "$SDK" \
        -framework AppKit -framework PDFKit -framework Carbon -framework CoreServices \
        -module-name TeXKey -o "$BUILD/TeXKey-$ARCH" \
        "$APP_SRC"/Sources/*.swift "$BUILD/Version.swift" &
    PIDS+=($!)
done
for PID in "${PIDS[@]}"; do wait "$PID" || die "swiftc failed"; done
lipo -create -output "$BUILD/TeXKey" "$BUILD/TeXKey-arm64" "$BUILD/TeXKey-x86_64"

WAS_RUNNING=0
if pgrep -x TeXKey >/dev/null 2>&1; then
    WAS_RUNNING=1
    echo "==> quitting the running TeXKey"
    pkill -x TeXKey || true
    for _ in $(seq 1 50); do pgrep -x TeXKey >/dev/null 2>&1 || break; sleep 0.1; done
fi

echo "==> installing $APP"
mkdir -p "$PREFIX"
STAGE="$(mktemp -d "$PREFIX/.TeXKey.XXXXXX")"
trap 'rm -rf "$STAGE"' EXIT
mkdir -p "$STAGE/TeXKey.app/Contents/MacOS" "$STAGE/TeXKey.app/Contents/Resources"
cp "$BUILD/TeXKey" "$STAGE/TeXKey.app/Contents/MacOS/TeXKey"
cat > "$STAGE/TeXKey.app/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>CFBundleIdentifier</key><string>$BUNDLE_ID</string>
    <key>CFBundleName</key><string>TeXKey</string>
    <key>CFBundleDisplayName</key><string>TeXKey</string>
    <key>CFBundleExecutable</key><string>TeXKey</string>
    <key>CFBundlePackageType</key><string>APPL</string>
    <key>CFBundleShortVersionString</key><string>$VERSION</string>
    <key>CFBundleVersion</key><string>$VERSION</string>
    <key>CFBundleInfoDictionaryVersion</key><string>6.0</string>
    <key>LSMinimumSystemVersion</key><string>26.0</string>
    <key>LSUIElement</key><true/>
    <key>NSHighResolutionCapable</key><true/>
    <key>NSHumanReadableCopyright</key><string>MIT License</string>
    <key>NSAppleEventsUsageDescription</key><string>TeXKey runs keydeck, which uses AppleScript to read and edit equations in Keynote.</string>
</dict>
</plist>
PLIST
plutil -lint "$STAGE/TeXKey.app/Contents/Info.plist" >/dev/null

if [ "$SIGN" = 1 ]; then
    codesign -s - --force --deep "$STAGE/TeXKey.app"
    codesign --verify "$STAGE/TeXKey.app"
fi
rm -rf "$APP"
mv "$STAGE/TeXKey.app" "$APP"
echo "Installed $APP"

if [ "$SIGN" = 1 ]; then
    echo "Note: ad-hoc signing changes the app's identity on every build, so macOS may ask"
    echo "again for permission to control Keynote. If keydeck reports error -1743, run"
    echo "  tccutil reset AppleEvents $BUNDLE_ID"
fi

if [ "$WAS_RUNNING" = 1 ]; then
    echo "==> relaunching TeXKey"
    open "$APP"
fi
