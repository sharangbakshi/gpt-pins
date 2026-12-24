#!/bin/sh
set -eu
cd "$(dirname "$0")"
dest="${1:?Specify an empty build folder}/Pin Codex Message.service"
test ! -e "$dest"
mkdir -p "$dest/Contents/MacOS"
cp Info.plist "$dest/Contents/Info.plist"
/usr/bin/plutil -insert GPTPinsCodexHome -string "${CODEX_HOME:?Missing Codex home}" "$dest/Contents/Info.plist"
/usr/bin/xcrun swiftc -target arm64-apple-macosx14.0 -O -swift-version 5 \
  -module-cache-path "$HOME/Library/Caches/gpt-pins/Modules" main.swift \
  -o "$dest/Contents/MacOS/Pin Codex Message"
/usr/bin/codesign --sign - --force "$dest"
/usr/bin/codesign -v --strict "$dest"
