# Prometheus + Grafana en Docker Desktop (instalación actual)

Es la configuración que se usa hoy en el Mac: los tres exportadores corren en macOS (fuera de Docker, para ver
el multicast de las redes de audio) y Prometheus + Grafana corren en Docker Desktop.

```bash
cd stack-docker
docker compose up -d
```

- Grafana: http://localhost:3000 (usuario `admin`, contraseña `admin`; **cámbiala** si la red no es solo tuya).
- Prometheus: http://localhost:9090
- Lee los exportadores en `host.docker.internal`: Dante 9101, RAVENNA 9877, Wireless 9878 (`prometheus/prometheus.yml`).
- Carga los dashboards de [`../dashboards`](../dashboards) y pone el icono de Audio Art en Grafana.
- Instala el plugin `volkovlabs-echarts-panel` (gráfico polar de RF del monitor Wireless).

La futura app **Audio Art Monitor** sustituye a todo esto (sin Docker).
