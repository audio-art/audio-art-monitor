#!/bin/bash
# Arranca el exportador en el Mac (fuera de Docker, para que reciba el multicast).
# Uso:  ./run-mac.sh en7        (en7 = interfaz de la red AES67; mira "ifconfig")
#  o:   ./run-mac.sh 10.17.197.50
set -e
ARG="${1:-}"
if [ -z "$ARG" ]; then
  echo "Indica la interfaz o la IP de la red AES67. Interfaces con IPv4:"
  ifconfig | awk '/^[a-z]/{i=$1} /inet /{print "  " i " " $2}'
  exit 1
fi
if [[ "$ARG" =~ ^[0-9.]+$ ]]; then IP="$ARG"; else IP=$(ipconfig getifaddr "$ARG"); fi
[ -z "$IP" ] && { echo "La interfaz $ARG no tiene IPv4"; exit 1; }
echo "Exportador RAVENNA/AES67 en $IP  ->  http://localhost:9877/metrics"
# sudo hace falta para escuchar PTP en el puerto 320
sudo BIND_IP="$IP" python3 "$(dirname "$0")/exporter/ravenna_exporter.py"
