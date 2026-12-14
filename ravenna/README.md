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


## Captura directa (Macs con tarjeta virtual RAVENNA, boundary clocks…)

El monitor lee PTP, SAP y mDNS **directamente de la tarjeta de red** (BPF en macOS, AF_PACKET en Linux),
igual que tcpdump/Wireshark. Hace falta porque a veces el sistema no entrega esos paquetes a las apps:
p.ej. el **Merging RAVENNA/AES67 Virtual Audio Device** se queda con el PTP en el Mac, y entonces un
socket UDP normal no recibe nada aunque `tcpdump` sí lo vea (caso real: Lawo uhd-core de grandmaster
detrás de un Cisco 9300 boundary clock).

* **macOS:** la primera vez, en la página de estado de la app (o en el menú) pulsa **Dar permiso de captura**
  y pon tu contraseña. Instala `es.audio-art.bpf-access`, que da lectura de `/dev/bpf*` al grupo *admin*
  (como ChmodBPF de Wireshark). Quitar: `sudo launchctl bootout system/es.audio-art.bpf-access` y borrar
  `/Library/LaunchDaemons/es.audio-art.bpf-access.plist`.
* Sin permiso sigue funcionando con sockets UDP y reintenta la captura cada 30 s (sin reiniciar).
* Métrica `ravenna_capture_info{iface,mode}`: 1 = captura directa activa. `CAPTURE=off` la desactiva.


## Equipos Lawo por Ember+ (A__UHD Core, PowerCore…)

Muchos cores Lawo no anuncian sus streams por SAP ni mDNS. El monitor los busca él mismo:

* Cada 5 min revisa la red de cada adaptador (máx. /22; si es mayor, la /24 del adaptador) buscando
  Ember+ en TCP **9000/9001**, se queda con los equipos cuya identidad es Lawo y une las varias IPs
  de un mismo core (p.ej. ra0…ra7 de un A__UHD).
* Lee solo las ramas útiles (no las matrices): identidad, PTP (modo, grandmaster, desviación, estado
  por puerto), enlaces con su vecino LLDP (switch/puerto/VLAN), alarmas (`system/alarm`) y la lista de
  streams RAVENNA del PowerCore con su SDP (aparecen en la tabla de streams con su reloj).
* **Solo lectura**: no cambia nada en los equipos.
* Métricas `lawo_device_info`, `lawo_ptp_sync`, `lawo_ptp_offset_seconds`, `lawo_ptp_port_state`,
  `lawo_link_up`, `lawo_alarm`, `lawo_alarms_active`. Sección "Equipos Lawo (Ember+)" en el dashboard.
* Variables: `LAWO_SCAN=off` (no buscar), `LAWO_HOSTS="10.17.197.181,10.17.197.186:9001"` (IPs fijas),
  `LAWO_SCAN_INTERVAL` (segundos).
* Probar sin equipos: vuelca un árbol con `wireless/tools/ember_dump.py IP PUERTO -o arbol.txt` y sírvelo
  con `ravenna/tools/sim_lawo_ember.py arbol.txt --bind 127.0.0.181 --port 9000`.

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
