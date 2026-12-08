#!/bin/bash
# Uso: ./start_exporter.sh              -> todos los adaptadores cableados con IP (recomendado)
#      ./start_exporter.sh en5          -> solo ese adaptador
#      ./start_exporter.sh 10.1.2.3     -> solo esa IP
# Para dejarlo funcionando siempre (y con PTP): bash install-service.sh
set -e
cd "$(dirname "$0")"
if [ ! -d .venv ]; then
  python3 -m venv .venv && ./.venv/bin/pip install -q --upgrade pip && ./.venv/bin/pip install -q -r requirements.txt
fi
ARG="${1:-auto}"; [ $# -gt 0 ] && shift
if [[ "$ARG" =~ ^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
  IPS="$ARG"
elif [ "$ARG" = "auto" ]; then
  wifi=" $(networksetup -listallhardwareports 2>/dev/null | awk '/^Hardware Port: (Wi-Fi|AirPort)/{getline; print $2}' | tr '\n' ' ') "
  IPS=""
  for i in $(ifconfig -l); do
    case "$i" in lo*|utun*|bridge*|awdl*|llw*|gif*|stf*|ap[0-9]*|anpi*|vmnet*|ipsec*|ppp*) continue ;; esac
    [[ "$wifi" == *" $i "* ]] && continue
    ip=$(ipconfig getifaddr "$i" 2>/dev/null) || true
    [ -n "$ip" ] && IPS="${IPS:+$IPS,}$ip"
  done
else
  IPS=$(ipconfig getifaddr "$ARG" 2>/dev/null || true)
fi
if [ -n "$IPS" ]; then
  echo "Redes de audio: $IPS"
  exec ./.venv/bin/python dante_exporter.py --interface-ip "$IPS" "$@"
else
  echo "Ningún adaptador cableado con IP -> escuchando en todas las interfaces"
  exec ./.venv/bin/python dante_exporter.py "$@"
fi
