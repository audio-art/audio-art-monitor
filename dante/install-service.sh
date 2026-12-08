#!/bin/bash
# Instala el monitor Dante como servicio del Mac: arranca solo, escucha en todos los
# adaptadores cableados y se adapta cuando enchufas/cambias uno.
#   bash install-service.sh
set -e
DIR="$(cd "$(dirname "$0")" && pwd)"
PLIST=/Library/LaunchDaemons/es.audio-art.dante-monitor.plist
cd "$DIR"
if [ ! -x .venv/bin/python ]; then
  echo "Creando entorno de Python (necesita internet una vez)..."
  python3 -m venv .venv && ./.venv/bin/pip install -q --upgrade pip && ./.venv/bin/pip install -q -r requirements.txt
fi
NA=$(command -v netaudio 2>/dev/null || true)
[ -z "$NA" ] && [ -x "$HOME/.local/bin/netaudio" ] && NA="$HOME/.local/bin/netaudio"
if [ ! -f dante-monitor.conf ]; then
  printf 'IFACE="auto"\nSUBNET=""\nNETAUDIO_CMD="%s"\n' "$NA" > dante-monitor.conf
fi
echo "netaudio: ${NA:-no encontrado (solo mDNS + ping + PTP)}"
chmod +x dante-launcher.sh
echo "Parando el exportador Dante si estaba abierto a mano (pedirá tu contraseña)..."
sudo pkill -f dante_exporter.py 2>/dev/null || true
sudo tee "$PLIST" >/dev/null <<PL
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>es.audio-art.dante-monitor</string>
  <key>ProgramArguments</key><array><string>/bin/bash</string><string>$DIR/dante-launcher.sh</string></array>
  <key>WorkingDirectory</key><string>$DIR</string>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>StandardOutPath</key><string>/var/log/dante-monitor.log</string>
  <key>StandardErrorPath</key><string>/var/log/dante-monitor.log</string>
</dict></plist>
PL
sudo launchctl unload "$PLIST" 2>/dev/null || true
sudo launchctl load -w "$PLIST"
echo "Listo. Monitor Dante instalado como servicio (puerto 9101)."
echo "Registro: tail -f /var/log/dante-monitor.log"
