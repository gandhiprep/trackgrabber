#!/bin/bash
# TrackGrabber setup: double-click this once (and again any time to update everything).
set -euo pipefail
cd "$(dirname "$0")"
# Clear macOS's "downloaded from the internet" flag so start.command opens with a double-click later.
xattr -dr com.apple.quarantine . 2>/dev/null || true
DATA="$HOME/Library/Application Support/TrackGrabber"
mkdir -p "$DATA/slskd/bin"

echo "==> 1/4  Python tools (uv)"
export PATH="$HOME/.local/bin:$PATH"
if ! command -v uv >/dev/null 2>&1; then
  curl -LsSf https://astral.sh/uv/install.sh | sh
  export PATH="$HOME/.local/bin:$PATH"
fi

echo "==> 2/4  App libraries"
[ -x .venv/bin/python ] || uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python --upgrade -r requirements.txt

echo "==> 3/4  Browser for download gates"
.venv/bin/python -m playwright install chromium

echo "==> 4/4  Soulseek client (slskd)"
case "$(uname -m)" in
  arm64) RT="osx-arm64" ;;
  *)     RT="osx-x64" ;;
esac
URL=$(curl -fsSL https://api.github.com/repos/slskd/slskd/releases/latest | .venv/bin/python -c "
import json, sys
rel = json.load(sys.stdin)
print(next(a['browser_download_url'] for a in rel['assets'] if a['name'].endswith('-$RT.zip')))")
echo "    $URL"
TMPZIP="$(mktemp -d)/slskd.zip"
curl -fsSL -o "$TMPZIP" "$URL"
rm -rf "$DATA/slskd/bin" && mkdir -p "$DATA/slskd/bin"
unzip -q -o "$TMPZIP" -d "$DATA/slskd/bin"
chmod +x "$DATA/slskd/bin/slskd"
xattr -dr com.apple.quarantine "$DATA/slskd/bin" 2>/dev/null || true
# Apple Silicon only runs signed programs: give slskd a local (ad-hoc) signature if it lacks one
codesign --force --sign - "$DATA/slskd/bin/slskd" 2>/dev/null || true
rm -f "$TMPZIP"

chmod +x start.command

# A small TrackGrabber app in ~/Applications. It's built on this Mac, so macOS opens it with a
# normal double-click (unlike downloaded scripts). It opens start.command in Terminal.
# (A plain app bundle, not an AppleScript applet: applets rewrite themselves, which macOS blocks.)
APP="$HOME/Applications/TrackGrabber.app"
mkdir -p "$HOME/Applications"
rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS"
cat > "$APP/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>CFBundleName</key><string>TrackGrabber</string>
  <key>CFBundleIdentifier</key><string>local.trackgrabber.launcher</string>
  <key>CFBundleExecutable</key><string>TrackGrabber</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleVersion</key><string>1</string>
</dict></plist>
PLIST
printf '#!/bin/bash\nopen -a Terminal %q\n' "$(pwd)/start.command" > "$APP/Contents/MacOS/TrackGrabber"
chmod +x "$APP/Contents/MacOS/TrackGrabber"
codesign --force --sign - "$APP" 2>/dev/null || true
echo
echo "All set. Open TrackGrabber from Spotlight (Cmd+Space, type TrackGrabber)"
echo "or from the Applications folder in your home folder. Drag it to the Dock to keep it handy."
[ -d "$APP" ] && open -R "$APP" || true
