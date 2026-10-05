#!/usr/bin/env bash
# Install (or remove) the launchd job that keeps the site's watchdog running on this Mac, so the site
# returns after a reboot once the user is logged in.
#   scripts/install-keepalive.sh install <watch dir> <data dir>
#   scripts/install-keepalive.sh remove | status
# Installing while the site is up changes nothing that is running: the job waits for the current
# watchdog to exit before it starts one. AbandonProcessGroup keeps launchd from stopping the server and
# the tunnel (which the watchdog starts through serve.sh) when the watchdog exits or the job is removed
# or installed again: only the watchdog itself belongs to the job.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
LABEL="com.stemma.keepalive"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
DOMAIN="gui/$(id -u)"

case "${1:-}" in
  install)
    WATCH_DIR="$(cd "${2:?the folder that holds watch.sh}" && pwd)"
    DATA_DIR="$(cd "${3:?the platform data directory}" && pwd)"
    [ -x "$WATCH_DIR/watch.sh" ] || { echo "no executable watch.sh in $WATCH_DIR"; exit 1; }
    [ -f "$DATA_DIR/platform.db" ] || { echo "no platform.db in $DATA_DIR"; exit 1; }
    case "$WATCH_DIR$DATA_DIR$ROOT" in *[\&\<\>]*) echo "paths with &, < or > cannot be written into the job file"; exit 1 ;; esac
    mkdir -p "$(dirname "$PLIST")"
    cat >"$PLIST" <<P
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key><array><string>/bin/sh</string><string>$ROOT/scripts/keepalive.sh</string></array>
  <key>EnvironmentVariables</key><dict>
    <key>WATCH_DIR</key><string>$WATCH_DIR</string>
    <key>RH_DATA_DIR</key><string>$DATA_DIR</string>
    <key>HARNESS</key><string>$ROOT</string>
  </dict>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>AbandonProcessGroup</key><true/>
  <key>ThrottleInterval</key><integer>60</integer>
  <key>ProcessType</key><string>Background</string>
  <key>StandardOutPath</key><string>$WATCH_DIR/keepalive.log</string>
  <key>StandardErrorPath</key><string>$WATCH_DIR/keepalive.log</string>
</dict></plist>
P
    plutil -lint "$PLIST" >/dev/null
    launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
    launchctl bootstrap "$DOMAIN" "$PLIST"
    echo "installed $LABEL (watchdog: $WATCH_DIR, data: $DATA_DIR)"
    ;;
  remove)
    launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
    rm -f "$PLIST"
    echo "removed $LABEL"
    ;;
  status)
    launchctl print "$DOMAIN/$LABEL" 2>/dev/null | grep -E 'state =|pid =|last exit' || echo "$LABEL is not installed"
    ;;
  *) echo "usage: $0 install <watch dir> <data dir> | remove | status"; exit 1 ;;
esac
