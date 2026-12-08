#!/bin/bash
PLIST=/Library/LaunchDaemons/es.audio-art.dante-monitor.plist
sudo launchctl unload "$PLIST" 2>/dev/null || true
sudo rm -f "$PLIST"
echo "Servicio Dante desinstalado (los ficheros siguen en esta carpeta; puedes usar ./start_exporter.sh)."
