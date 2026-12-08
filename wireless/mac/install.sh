#!/bin/bash
# Instala el Wireless Monitor como servicio del Mac (arranca solo al encender).
#   bash mac/install.sh
set -e
SRC="$(cd "$(dirname "$0")/.." && pwd)"
DEST=/usr/local/wireless-monitor
PLIST=/Library/LaunchDaemons/es.audio-art.wireless-monitor.plist
PY=$(command -v python3 || true)
if [ -z "$PY" ]; then
  echo "Falta python3. Ejecuta: xcode-select --install"; exit 1
fi
if [ ! -f "$SRC/config.json" ]; then
  cp "$SRC/config.example.json" "$SRC/config.json"
  echo "Creado config.json en modo automático (busca los equipos solo)."
fi
echo "Instalando en $DEST (pedirá tu contraseña)..."
sudo mkdir -p "$DEST"
sudo rsync -a --delete --exclude '.git' "$SRC/" "$DEST/"
sudo tee "$PLIST" >/dev/null <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>es.audio-art.wireless-monitor</string>
  <key>ProgramArguments</key><array>
    <string>$PY</string><string>$DEST/exporter/wireless_exporter.py</string>
    <string>-c</string><string>$DEST/config.json</string></array>
  <key>WorkingDirectory</key><string>$DEST</string>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>StandardOutPath</key><string>/var/log/wireless-monitor.log</string>
  <key>StandardErrorPath</key><string>/var/log/wireless-monitor.log</string>
</dict></plist>
EOF
sudo launchctl unload "$PLIST" 2>/dev/null || true
sudo launchctl load -w "$PLIST"
sleep 2
echo "Listo.  Estado: http://localhost:9878/   Métricas: http://localhost:9878/metrics"
echo "Registro: tail -f /var/log/wireless-monitor.log"
echo "Si cambias config.json, vuelve a ejecutar este script."
