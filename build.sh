#!/bin/bash
# Build Zwiesprache.app and install it into /Applications (or ~/Applications).
#   ./build.sh            build + install
#   ./build.sh --no-install
set -euo pipefail
cd "$(dirname "$0")"
export PATH="/opt/homebrew/bin:/usr/local/bin:$HOME/.local/bin:$PATH"

[ "$(sysctl -n hw.optional.arm64 2>/dev/null)" = 1 ] || { echo "Zwiesprache needs a Mac with Apple silicon (M1 or later)."; exit 1; }
xcrun --find swiftc >/dev/null 2>&1 || { echo "Apple's command line tools are missing. Install them with: xcode-select --install"; exit 1; }
command -v uv >/dev/null || { echo "uv is missing. Install it with: brew install uv   (or see https://docs.astral.sh/uv/)"; exit 1; }

APP_NAME="Zwiesprache"
SUPPORT="$HOME/Library/Application Support/$APP_NAME"
BUILD="build"
APP="$BUILD/$APP_NAME.app"

echo "▸ Python engine environment"
mkdir -p "$SUPPORT"
if [ ! -x "$SUPPORT/venv/bin/python" ]; then
  uv venv --python 3.12 "$SUPPORT/venv"
fi
VIRTUAL_ENV="$SUPPORT/venv" uv pip install --quiet --python "$SUPPORT/venv/bin/python" -r requirements.txt

echo "▸ Compiling"
rm -rf "$BUILD"; mkdir -p "$BUILD"
swiftc -O -target arm64-apple-macos13 -o "$BUILD/$APP_NAME" mac/main.swift
swiftc -O -target arm64-apple-macos13 -o "$BUILD/zw-ocr" mac/ocr.swift
mkdir -p bin && cp "$BUILD/zw-ocr" bin/zw-ocr          # for running the engine from source

echo "▸ Icon"
swift mac/make_icon.swift web/fonts/Cinzel.ttf "$BUILD/AppIcon.iconset" 2>"$BUILD/icon.log" || { cat "$BUILD/icon.log"; exit 1; }
iconutil -c icns "$BUILD/AppIcon.iconset" -o "$BUILD/AppIcon.icns"

echo "▸ Bundle"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources/app/bin"
cp "$BUILD/$APP_NAME" "$APP/Contents/MacOS/"
cp mac/Info.plist "$APP/Contents/"
cp "$BUILD/AppIcon.icns" "$APP/Contents/Resources/"
rsync -a --exclude "__pycache__" backend web data run_backend.py "$APP/Contents/Resources/app/"
cp "$BUILD/zw-ocr" "$APP/Contents/Resources/app/bin/"
codesign --force --deep --sign - "$APP" >/dev/null 2>&1

if [ "${1:-}" != "--no-install" ]; then
  DEST="/Applications"; [ -w "$DEST" ] || DEST="$HOME/Applications"
  mkdir -p "$DEST"
  echo "▸ Installing to $DEST"
  osascript -e 'tell application id "local.zwiesprache.reader" to quit' >/dev/null 2>&1 || true   # let it save and quit
  for _ in $(seq 1 50); do pgrep -x "$APP_NAME" >/dev/null || break; sleep 0.2; done
  pkill -x "$APP_NAME" 2>/dev/null || true
  rm -rf "$DEST/$APP_NAME.app"
  cp -R "$APP" "$DEST/"
  /System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister -f "$DEST/$APP_NAME.app" >/dev/null 2>&1 || true
  echo "✓ $DEST/$APP_NAME.app"
fi
