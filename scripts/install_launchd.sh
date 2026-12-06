#!/bin/bash
# Installa (o reinstalla) il servizio di macOS che aggiorna il Trascrittore in autonomia.
#   scripts/install_launchd.sh            installa e avvia
#   scripts/install_launchd.sh --remove   disinstalla
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
LABEL="it.cittadinodelmondo.trascrittore"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
DOMAIN="gui/$(id -u)"

launchctl bootout "$DOMAIN/$LABEL" 2>/dev/null || true
if [ "${1:-}" = "--remove" ]; then
  rm -f "$PLIST"
  echo "✔ Servizio rimosso"
  exit 0
fi

mkdir -p "$ROOT/data/logs" "$HOME/Library/LaunchAgents"
chmod 700 "$ROOT/data"
xml() { printf '%s' "$1" | sed -e 's/&/\&amp;/g' -e 's/</\&lt;/g' -e 's/>/\&gt;/g'; }
cat > "$PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>$LABEL</string>
  <key>ProgramArguments</key>
  <array>
    <string>/bin/bash</string>
    <string>$(xml "$ROOT/scripts/run_daily.sh")</string>
  </array>
  <key>WorkingDirectory</key>
  <string>$(xml "$ROOT")</string>
  <!-- ogni ora (e all'accensione): il programma aggiorna da Telegram una volta al giorno -->
  <key>StartInterval</key>
  <integer>3600</integer>
  <key>RunAtLoad</key>
  <true/>
  <key>ProcessType</key>
  <string>Standard</string>
  <key>Nice</key>
  <integer>5</integer>
  <key>StandardOutPath</key>
  <string>$(xml "$ROOT/data/logs/launchd.log")</string>
  <key>StandardErrorPath</key>
  <string>$(xml "$ROOT/data/logs/launchd.log")</string>
</dict>
</plist>
EOF
plutil -lint "$PLIST" >/dev/null
launchctl bootstrap "$DOMAIN" "$PLIST"
echo "✔ Servizio installato: $PLIST"
echo "  parte subito, poi ogni ora (aggiornamento da Telegram una volta al giorno)"
echo "  log: $ROOT/data/logs/trascrittore.log"
