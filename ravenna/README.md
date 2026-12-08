# Monitor RAVENNA / AES67

Monitor pasivo para redes RAVENNA / AES67 (Lawo, DirectOut, Merging, EVS…). Exportador para Prometheus en el puerto **9877**.
Solo usa Python 3 del sistema, sin dependencias.

| Qué | Cómo |
|---|---|
| Grandmaster PTPv2, dominio, prioridades, cambios de líder | Announce en UDP 320 (224.0.1.129) + BMCA |
| Equipos RAVENNA | mDNS `_ravenna._sub._http._tcp` |
| Sesiones RAVENNA y su SDP | mDNS `_ravenna_session._sub._rtsp._tcp` + RTSP DESCRIBE |
| Streams AES67 | SAP (239.255.255.255 y 224.2.127.254, UDP 9875) |
| Coherencia de reloj | Compara el `a=ts-refclk` del SDP de cada stream con el grandmaster real |

Solo escucha y consulta; no suscribe audio ni cambia nada en los equipos.

## En el Mac

`ravenna-launcher.sh` lo arranca en **todos** los adaptadores cableados con IP (no Wi-Fi) y lo reinicia si cambian.
Ajustes en `config`: `IFACE="auto"` (o `"en7,en8"`) y `SUBNET=""` (o `"10.17.197."`).

Instalado como servicio `es.ravenna-monitor` en `/usr/local/ravenna-monitor`, registro en `/var/log/ravenna-monitor.log`.
El instalador (`mac/install.sh`), el simulador y el dashboard se añaden a esta carpeta desde la copia del Mac.

Variables del exportador: `BIND_IPS`, `METRICS_PORT`, `MDNS_INTERVAL`, `RTSP_INTERVAL`, `DEVICE_TIMEOUT`,
`STREAM_TIMEOUT`, `PTP_TIMEOUT`, `LOG_LEVEL=DEBUG`.
