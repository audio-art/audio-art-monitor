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

## Instalación en el Mac (servicio)

```bash
bash mac/install.sh                    # todos los adaptadores cableados (recomendado)
bash mac/install.sh en7                # solo esa interfaz (o "en7,en8")
bash mac/install.sh auto 10.17.197.    # automático, pero solo IPs de esa red
```

Queda como servicio `es.ravenna-monitor` en `/usr/local/ravenna-monitor`: arranca al encender el Mac, escucha en
**todos** los adaptadores cableados con IP (no Wi-Fi) y se reinicia solo si enchufas, quitas o cambias uno.

* Registro: `sudo tail -f /var/log/ravenna-monitor.log`
* Ajustes: `/usr/local/ravenna-monitor/config` (`IFACE`, `SUBNET`)
* Desinstalar: `bash mac/uninstall.sh`

Prometheus (en Docker Desktop) lo lee en `host.docker.internal:9877` → job de `prometheus-scrape.yml`.

## A mano

```bash
./run-mac.sh en7            # o la IP; pide la contraseña (PTP usa el puerto 320)
```

## Servidor Ubuntu

```bash
# edita BIND_IP en docker-compose.ubuntu.yml
docker compose -f docker-compose.ubuntu.yml up -d --build
```

## Dashboard

`grafana/ravenna-aes67-dashboard.json` (con la marca Audio Art). Grafana → Dashboards → New → Import.

## Probar sin equipos

```bash
BIND_IP=<tu ip> python3 tools/simulator.py
```
Simula dos grandmasters (uno desaparece a los 40 s), dos streams SAP y un equipo Lawo con una sesión RAVENNA.
**No lo ejecutes en la red de producción**: emite PTP de verdad.

## Notas

* Si un equipo no aparece por mDNS pero sí sus streams, revisa que tenga activado el anuncio SAP o RAVENNA/mDNS.
* Dante con modo AES67 aparece por SAP; el PTPv1 propio de Dante solo se cuenta (`version="v1"`).
* Variables: `BIND_IPS` (lista separada por comas; `BIND_IP` sigue valiendo), `METRICS_PORT`, `MDNS_INTERVAL`,
  `RTSP_INTERVAL`, `DEVICE_TIMEOUT`, `STREAM_TIMEOUT`, `PTP_TIMEOUT`, `LOG_LEVEL=DEBUG`.
