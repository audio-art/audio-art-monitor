#!/bin/bash
PLIST=/Library/LaunchDaemons/es.audio-art.wireless-monitor.plist
sudo launchctl unload "$PLIST" 2>/dev/null || true
sudo rm -f "$PLIST"
sudo rm -rf /usr/local/wireless-monitor
echo "Wireless Monitor desinstalado."
