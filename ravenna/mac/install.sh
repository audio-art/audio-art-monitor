#!/bin/bash
# Instala el monitor RAVENNA/AES67 como servicio del Mac (arranca solo al encender).
#   bash mac/install.sh                    -> detecta el adaptador Ethernet automáticamente
#   bash mac/install.sh en7                -> usa siempre la interfaz en7
#   bash mac/install.sh auto 10.17.197.    -> automático, pero solo si la IP es de esa red
set -e
DIR="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$DIR/.." && pwd)"
DEST=/usr/local/ravenna-monitor
PLIST=/Library/LaunchDaemons/es.ravenna-monitor.plist
IFACE="${1:-auto}"
SUBNET="${2:-}"

if [ ! -x /usr/bin/python3 ] || ! /usr/bin/python3 -c "import sys" 2>/dev/null; then
  echo "Falta Python 3. Ejecuta: xcode-select --install   y vuelve a lanzar este script."
  exit 1
fi
if lsof -nP -iTCP:9877 -sTCP:LISTEN >/dev/null 2>&1 && ! sudo launchctl list es.ravenna-monitor >/dev/null 2>&1; then
  echo "El puerto 9877 está ocupado: para el exportador manual (Ctrl+C en su pestaña) y repite."
  exit 1
fi

echo "Instalando en $DEST (pedirá tu contraseña)..."
sudo launchctl unload "$PLIST" 2>/dev/null || true
sudo mkdir -p "$DEST"
sudo cp "$ROOT/exporter/ravenna_exporter.py" "$ROOT/exporter/lawo_ember.py" \
  "$ROOT/../wireless/exporter/drivers/emberplus.py" "$DIR/ravenna-launcher.sh" "$DEST/"
printf 'IFACE="%s"\nSUBNET="%s"\n' "$IFACE" "$SUBNET" | sudo tee "$DEST/config" >/dev/null
sudo chmod 755 "$DEST/ravenna-launcher.sh"
sudo cp "$DIR/es.ravenna-monitor.plist" "$PLIST"
sudo chown root:wheel "$PLIST"
sudo chmod 644 "$PLIST"
sudo launchctl load -w "$PLIST"
sleep 2
echo
echo "Instalado. Interfaz: $IFACE  ${SUBNET:+(red $SUBNET)}"
echo "Ver el registro:   tail -f /var/log/ravenna-monitor.log"
echo "Métricas:          http://localhost:9877/metrics"
echo
tail -5 /var/log/ravenna-monitor.log 2>/dev/null || true
