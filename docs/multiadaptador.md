# Dante y RAVENNA en modo automático multi-adaptador (dic 2026)

Objetivo: que los monitores Dante, RAVENNA/AES67 y Wireless funcionen en cualquier evento sin configurar nada:
adaptadores USB-Ethernet que cambian, subredes distintas en cada evento, Dante y RAVENNA en adaptadores separados.

## Cómo funciona
- Los tres escuchan en **todos los adaptadores cableados con IP** a la vez (sin Wi-Fi, VPN ni puente Thunderbolt).
- Cada red se reconoce por su contenido (Dante: mDNS `_netaudio-*` + PTPv1; RAVENNA: mDNS `_ravenna`, SAP, PTPv2),
  así cada monitor encuentra sus equipos en el adaptador donde estén.
- Los lanzadores miran los adaptadores cada 5 s y reinician el exportador si cambian (enchufar/quitar/cambio de IP).
- Requisito de red: cada adaptador en una subred distinta.

## Piezas
- `dante/dante_exporter.py`: `--interface-ip` acepta varias IPs separadas por comas (Zeroconf + PTP en todas).
- `dante/dante-launcher.sh` + `install-service.sh`: servicio launchd `es.audio-art.dante-monitor`,
  log `/var/log/dante-monitor.log`, config `dante-monitor.conf` (IFACE, SUBNET, NETAUDIO_CMD).
- `ravenna/ravenna_exporter.py`: `BIND_IPS` (lista); multicast (PTP, SAP, mDNS) y consultas mDNS en todas las interfaces.
- `ravenna/ravenna-launcher.sh`: usa todos los adaptadores cableados.
- Opcional en ambos: `IFACE="en7,en8"` (lista fija) y `SUBNET="10.17.197.,192.168.10."`.
