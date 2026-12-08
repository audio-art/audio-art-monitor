#!/bin/bash
# Lanzador del exportador Dante (lo ejecuta launchd como root, así puede escuchar PTP).
# Cada 5 s mira TODOS los adaptadores de red cableados con IP y reinicia el
# exportador si cambian: da igual qué adaptador USB-Ethernet uses o qué subred tenga el evento.
DIR="$(cd "$(dirname "$0")" && pwd)"
IFACE=auto          # "auto" = todos los adaptadores cableados; o lista fija "en7,en8"
SUBNET=""           # opcional: solo IPs que empiecen así ("10.17.197.", varias con comas)
NETAUDIO_CMD=""     # ruta a netaudio (la pone el instalador)
[ -f "$DIR/dante-monitor.conf" ] && . "$DIR/dante-monitor.conf"
PY="$DIR/.venv/bin/python"
CHILD=""
CUR="-"

log() { echo "$(date '+%Y-%m-%d %H:%M:%S') launcher: $*"; }
stop_child() {
  if [ -n "$CHILD" ] && kill -0 "$CHILD" 2>/dev/null; then
    kill "$CHILD"; wait "$CHILD" 2>/dev/null
  fi
  CHILD=""
}
trap 'stop_child; exit 0' TERM INT

wired_ips() {
  local wifi i ip
  wifi=" $(networksetup -listallhardwareports 2>/dev/null | awk '/^Hardware Port: (Wi-Fi|AirPort)/{getline; print $2}' | tr '\n' ' ') "
  if [ "$IFACE" != "auto" ]; then list=$(echo "$IFACE" | tr ',' ' '); else list=$(ifconfig -l); fi
  for i in $list; do
    case "$i" in lo*|utun*|bridge*|awdl*|llw*|gif*|stf*|ap[0-9]*|anpi*|vmnet*|ipsec*|ppp*) continue ;; esac
    [[ "$wifi" == *" $i "* ]] && [ "$IFACE" == "auto" ] && continue
    ip=$(ipconfig getifaddr "$i" 2>/dev/null)
    [ -z "$ip" ] && continue
    if [ -n "$SUBNET" ]; then
      ok=""; for pre in $(echo "$SUBNET" | tr ',' ' '); do [[ "$ip" == "$pre"* ]] && ok=1; done
      [ -z "$ok" ] && continue
    fi
    echo "$i $ip"
  done
}

log "iniciado (IFACE=$IFACE SUBNET=${SUBNET:-cualquiera} netaudio=${NETAUDIO_CMD:-no})"
cd "$DIR"
while true; do
  found=$(wired_ips)
  ips=$(echo "$found" | awk 'NF{print $2}' | sort | paste -sd, -)
  if [ "$ips" != "$CUR" ]; then
    stop_child
    if [ -n "$ips" ]; then
      log "adaptadores: $(echo "$found" | paste -sd, - | sed 's/,/, /g') -> arrancando exportador Dante"
      if [ -n "$NETAUDIO_CMD" ]; then
        "$PY" "$DIR/dante_exporter.py" --interface-ip "$ips" --netaudio-cmd "$NETAUDIO_CMD" &
      else
        "$PY" "$DIR/dante_exporter.py" --interface-ip "$ips" &
      fi
      CHILD=$!
    else
      log "no hay adaptadores de red cableados con IP; esperando..."
    fi
    CUR="$ips"
  elif [ -n "$CHILD" ] && ! kill -0 "$CHILD" 2>/dev/null; then
    log "el exportador se ha parado; reiniciando en 5 s"
    CHILD=""; CUR="-"
  fi
  sleep 5
done
