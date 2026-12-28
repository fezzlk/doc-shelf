#!/bin/sh
# Run the two collectors every 15 minutes with launchd (macOS). Safe to repeat.
set -eu
HERE=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
GCLOUD=$(command -v gcloud) || { echo "gcloud がありません" >&2; exit 1; }
PYTHON=$(command -v python3)
mkdir -p "$HOME/Library/LaunchAgents" "$HOME/Library/Logs/doc-shelf"

install() {
  LABEL="com.doc-shelf.$1"
  PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
  cat > "$PLIST" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key>
  <array><string>$PYTHON</string><string>$HERE/$2</string></array>
  <key>EnvironmentVariables</key>
  <dict><key>PATH</key><string>$(dirname "$GCLOUD"):/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin</string></dict>
  <key>StartInterval</key><integer>900</integer>
  <key>RunAtLoad</key><true/>
  <key>ProcessType</key><string>Background</string>
  <key>StandardOutPath</key><string>/dev/null</string>
  <key>StandardErrorPath</key><string>$HOME/Library/Logs/doc-shelf/$1.log</string>
</dict>
</plist>
PLIST
  plutil -lint "$PLIST"
  launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
  launchctl bootstrap "gui/$(id -u)" "$PLIST"
}

install update-deployments update_deployments.py
install update-operations update_operations.py
