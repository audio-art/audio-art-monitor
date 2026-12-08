#!/bin/bash
# Lanzador del exportador RAVENNA/AES67 (lo ejecuta launchd como root).
# Cada 5 s mira TODOS los adaptadores de red cableados (USB/Thunderbolt-Ethernet...)
# que tengan IP. El exportador escucha en todos a la vez; si enchufas, quitas o
# cambias un adaptador (o cambia su IP), se reinicia solo con la lista nueva.
DEST=/usr/local/ravenna-monitor
IFACE=auto      # "auto" = todos los adaptadores cableados; o lista fija "en7,en8"
SUBNET=""       # opcional: solo IPs que empiecen así, p.ej. "10.17.197." (varias separadas por comas)
[ -f "$DEST/config" ] && . "$DEST/config"
PY=/usr/bin/python3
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

# Imprime "dispositivo ip" de cada adaptador cableado con IP (sin Wi-Fi, VPN, puentes...)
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

log "iniciado (IFACE=$IFACE SUBNET=${SUBNET:-cualquiera})"
while true; do
  found=$(wired_ips)
  ips=$(echo "$found" | awk 'NF{print $2}' | sort | paste -sd, -)
  if [ "$ips" != "$CUR" ]; then
    stop_child
    if [ -n "$ips" ]; then
      log "adaptadores: $(echo "$found" | paste -sd, - | sed 's/,/, /g') -> arrancando exportador"
      BIND_IPS="$ips" "$PY" "$DEST/ravenna_exporter.py" &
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
