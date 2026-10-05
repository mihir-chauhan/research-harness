#!/bin/sh
# Started by launchd (scripts/install-keepalive.sh) at login and whenever it exits, so the site comes
# back by itself after a reboot, and the watchdog is itself watched.
#   WATCH_DIR  the folder that holds the watchdog (watch.sh, watch.pid, watch.log, STOP)
#   RH_DATA_DIR  the platform data directory
# While a watchdog is already running this only waits: it never starts a second one and never touches
# the server. When none is running it becomes the watchdog, which starts the server and the tunnel
# through scripts/serve.sh once the site has failed its checks.
: "${WATCH_DIR:?set WATCH_DIR to the folder that holds watch.sh}"
: "${RH_DATA_DIR:?set RH_DATA_DIR to the platform data directory}"
export RH_DATA_DIR
export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:$PATH"

watching() {
  [ -s "$WATCH_DIR/watch.pid" ] || return 1
  pid="$(cat "$WATCH_DIR/watch.pid")"
  kill -0 "$pid" 2>/dev/null || return 1
  case "$(ps -o command= -p "$pid" 2>/dev/null)" in *watch.sh*) return 0 ;; *) return 1 ;; esac
}

while watching; do /bin/sleep 30; done
# the site was taken down on purpose (see the watchdog's README): look again later, start nothing
if [ -e "$WATCH_DIR/STOP" ]; then /bin/sleep 300; exit 0; fi
echo "$(date '+%m-%d %T') keepalive: no watchdog running; starting it" >> "$WATCH_DIR/watch.log"
exec "$WATCH_DIR/watch.sh" >> "$WATCH_DIR/watch.log" 2>&1
