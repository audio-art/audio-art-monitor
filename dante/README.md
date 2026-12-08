# Monitor Dante

Exportador para Prometheus (puerto **9101**) que vigila una red Dante sin tocar los equipos:

- Equipos Dante descubiertos por mDNS (`_netaudio-*`), con su IP y si responden (ping).
- Reloj: líder PTPv1 y cambios de líder (escucha en UDP 319/320).
- Detalles por equipo con [`netaudio`](https://github.com/chris-ritsen/network-audio-controller) si está instalado (opcional).

## Instalación en el Mac (servicio)

```bash
bash install-service.sh
```

- Crea un entorno de Python en `.venv` (necesita internet la primera vez) e instala `zeroconf` y `prometheus_client`.
- Lo deja como servicio de macOS `es.audio-art.dante-monitor`: arranca solo, escucha en **todos** los adaptadores
  cableados con IP (no Wi-Fi) y se reinicia cuando enchufas, quitas o cambias uno.
- Registro: `tail -f /var/log/dante-monitor.log`
- Ajustes en `dante-monitor.conf`: `IFACE="auto"` (o `"en7,en8"`), `SUBNET=""` (o `"10.17.197."`), `NETAUDIO_CMD`.
- Desinstalar: `bash uninstall-service.sh`

## A mano (para probar)

```bash
./start_exporter.sh          # todos los adaptadores cableados
./start_exporter.sh en7      # solo ese adaptador
```

Sin `sudo` no escuchará PTP en macOS anteriores a Mojave; con el servicio sí.

Prometheus (en Docker Desktop) lo lee en `host.docker.internal:9101`.
