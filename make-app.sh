#!/bin/bash
# Builds ~/Applications/Rides.app: click it to sync from Garmin and open your rides.
# It runs only while the app is open in your browser. Log: ~/Library/Logs/Rides.log
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
APP="$HOME/Applications/Rides.app"
rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"

cat > "$APP/Contents/MacOS/Rides" <<EOF
#!/bin/bash
cd "$HERE"
exec ./.venv/bin/python -u ride.py open >> "\$HOME/Library/Logs/Rides.log" 2>&1
EOF
chmod +x "$APP/Contents/MacOS/Rides"

cat > "$APP/Contents/Info.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>CFBundleName</key><string>Rides</string>
  <key>CFBundleDisplayName</key><string>Rides</string>
  <key>CFBundleIdentifier</key><string>local.ridelog.rides</string>
  <key>CFBundleExecutable</key><string>Rides</string>
  <key>CFBundleIconFile</key><string>Rides</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleVersion</key><string>1</string>
  <key>LSUIElement</key><true/>
</dict></plist>
EOF

if [ -f "$HERE/web/icon.png" ]; then
  ICONSET="$(mktemp -d)/Rides.iconset"; mkdir -p "$ICONSET"
  for s in 16 32 128 256 512; do
    sips -z $s $s "$HERE/web/icon.png" --out "$ICONSET/icon_${s}x${s}.png" >/dev/null
    sips -z $((s*2)) $((s*2)) "$HERE/web/icon.png" --out "$ICONSET/icon_${s}x${s}@2x.png" >/dev/null
  done
  iconutil -c icns "$ICONSET" -o "$APP/Contents/Resources/Rides.icns"
  rm -rf "$(dirname "$ICONSET")"
fi
touch "$APP"
echo "Built $APP"
