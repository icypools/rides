#!/bin/bash
# Builds ~/Applications/Rides.app: its own window and Dock icon. Opening it starts the
# local server and syncs from Garmin; closing the window (or Cmd-Q) stops everything.
# Needs Xcode's command line tools (swiftc). Log: ~/Library/Logs/Rides.log
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
APP="$HOME/Applications/Rides.app"
rm -rf "$APP"

# Before it was called Rides the app's id was local.ridelog.rides: carry its saved settings
# (window size, zoom, and the web page's own settings) over to the new id, once.
OLD=local.ridelog.rides NEW=local.rides.app
for d in "$HOME/Library/WebKit" "$HOME/Library/Caches"; do
  if [ -d "$d/$OLD" ] && [ ! -e "$d/$NEW" ]; then mv "$d/$OLD" "$d/$NEW"; fi
done
if defaults read "$OLD" >/dev/null 2>&1 && ! defaults read "$NEW" >/dev/null 2>&1; then
  defaults export "$OLD" - | defaults import "$NEW" - && defaults delete "$OLD"
fi
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"

swiftc -O -o "$APP/Contents/MacOS/Rides" "$HERE/mac/Rides.swift" -framework Cocoa -framework WebKit

cat > "$APP/Contents/Info.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>CFBundleName</key><string>Rides</string>
  <key>CFBundleDisplayName</key><string>Rides</string>
  <key>CFBundleIdentifier</key><string>local.rides.app</string>
  <key>CFBundleExecutable</key><string>Rides</string>
  <key>CFBundleIconFile</key><string>Rides</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleVersion</key><string>2</string>
  <key>LSMinimumSystemVersion</key><string>13.0</string>
  <key>NSHighResolutionCapable</key><true/>
  <key>NSAppTransportSecurity</key><dict><key>NSAllowsLocalNetworking</key><true/></dict>
  <key>RidesProjectDir</key><string>$HERE</string>
</dict></plist>
EOF

ICONSET="$(mktemp -d)/Rides.iconset"; mkdir -p "$ICONSET"
for s in 16 32 128 256 512; do
  sips -z $s $s "$HERE/web/icon.png" --out "$ICONSET/icon_${s}x${s}.png" >/dev/null
  sips -z $((s*2)) $((s*2)) "$HERE/web/icon.png" --out "$ICONSET/icon_${s}x${s}@2x.png" >/dev/null
done
iconutil -c icns "$ICONSET" -o "$APP/Contents/Resources/Rides.icns"
rm -rf "$(dirname "$ICONSET")"
codesign --force --sign - "$APP" >/dev/null 2>&1 || true
touch "$APP"
echo "Built $APP"
