#!/bin/bash
# Quita el servicio del monitor RAVENNA/AES67
PLIST=/Library/LaunchDaemons/es.ravenna-monitor.plist
sudo launchctl unload -w "$PLIST" 2>/dev/null || true
sudo rm -f "$PLIST"
sudo rm -rf /usr/local/ravenna-monitor
echo "Servicio eliminado. (El registro sigue en /var/log/ravenna-monitor.log)"
