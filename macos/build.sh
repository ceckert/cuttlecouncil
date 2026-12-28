#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
app="build/CuttleCouncil.app"
mkdir -p "$app/Contents/MacOS" "$app/Contents/Resources"
cp LICENSE THIRD_PARTY_NOTICES.md "$app/Contents/Resources/"
cp docs/quill.png "$app/Contents/Resources/quill.png"
cat > "$app/Contents/Info.plist" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<plist version="1.0"><dict>
<key>CFBundleIdentifier</key><string>io.github.ceckert.cuttlecouncil</string>
<key>CFBundleExecutable</key><string>CuttleCouncil</string>
<key>CFBundleName</key><string>CuttleCouncil</string>
<key>CFBundlePackageType</key><string>APPL</string>
<key>CFBundleShortVersionString</key><string>0.3.1</string>
<key>CFBundleVersion</key><string>8</string>
<key>LSMinimumSystemVersion</key><string>14.0</string>
<key>LSUIElement</key><true/>
</dict></plist>
PLIST
MACOSX_DEPLOYMENT_TARGET=14.0 swiftc -parse-as-library -O macos/CuttleCouncil.swift macos/LoginItem.swift -o "$app/Contents/MacOS/CuttleCouncil"
codesign --force --sign - "$app"
codesign --verify --strict "$app"
echo "open $app"
