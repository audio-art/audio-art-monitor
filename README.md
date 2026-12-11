# Audio Art Monitor

Monitorización de redes de audio y sistemas inalámbricos para directo y broadcast, con Prometheus y Grafana.
Hecho por **[Audio Art](https://www.audio-art.es)**.

| Monitor | Qué vigila | Carpeta | Puerto de métricas |
|---|---|---|---|
| **Dante** | Equipos Dante (mDNS), reloj PTPv1, estado por `netaudio` | [`dante/`](dante/) | 9101 |
| **RAVENNA / AES67** | Grandmaster PTPv2, equipos y sesiones RAVENNA, streams SAP, coherencia de reloj | [`ravenna/`](ravenna/) | 9877 |
| **Wireless** | Receptores e IEM Shure, Sennheiser y Wisycom: RF, calidad, audio, batería, alarmas | [`wireless/`](wireless/) | 9878 |

Los tres funcionan en modo automático: escuchan en todos los adaptadores de red cableados (USB-Ethernet incluidos),
detectan los equipos solos y se adaptan cuando cambias de adaptador o de subred. Ver [`docs/multiadaptador.md`](docs/multiadaptador.md).

## Estado

- **Instalación actual (Mac):** cada monitor como servicio de macOS + Prometheus y Grafana en Docker Desktop
  ([`stack-docker/`](stack-docker/)). Instrucciones en el README de cada carpeta.
- **En preparación:** app **Audio Art Monitor** para Mac (y más adelante Windows) que lo incluye todo,
  sin Docker ni Terminal: se abre, monitoriza y al cerrarla se para todo. Ver [`docs/plan-app.md`](docs/plan-app.md).

## Dashboards

En [`dashboards/`](dashboards/), todos con la marca Audio Art:

- `dante.json` — Dante · Red de audio
- `ravenna.json` — RAVENNA / AES67
- `wireless.json` — Wireless Monitor (incluye gráfico polar de RF por canal; necesita el plugin `volkovlabs-echarts-panel`)

- `wireless/tools/aplicar_marca.py` aplica el banner, los colores y el enlace de Audio Art a cualquier dashboard.

## Aviso

Los monitores de Dante y RAVENNA se han usado en redes reales; el modo multi-adaptador está probado con simulación
y pendiente de su primer evento. El monitor Wireless está probado con simuladores; pendiente de probar con equipos reales,
sobre todo Wisycom (Ember+), Sennheiser EW-DX con firmware ≥ 4 (SSC v2), Sennheiser D6000 e IEM Shure ADTQ / P10T.
Detalles en [`docs/estudio-micros-inalambricos.md`](docs/estudio-micros-inalambricos.md).

Grafana y Prometheus son proyectos de Grafana Labs y de la CNCF con sus propias licencias (AGPL-3.0 y Apache-2.0).

## App Audio Art Monitor (en pruebas)

Una app para **Mac** y **Windows** que lo incluye todo (Prometheus, Grafana y los tres monitores), sin Docker ni Terminal:
se abre, monitoriza y al cerrarla se para todo. Icono en la barra de menús (Mac) o junto al reloj (Windows),
dashboards en http://localhost:3300 y panel de estado en http://localhost:9399.

- [`app/`](app/): la app. Para probarla sin empaquetar: `python3 app/audioart_monitor.py`.
- [`packaging/`](packaging/): construcción del `.dmg` (`packaging/macos/build.sh`) y del instalador de Windows
  (`packaging/windows/build.ps1` + Inno Setup).
- **Actions → App para Mac / App para Windows → Run workflow** construye, instala y prueba la app en GitHub y la deja
  para descargar en la ejecución. Al crear una etiqueta `v0.1.0` se publican ambas en las Releases del repo público
  [audio-art/public](https://github.com/audio-art/public/releases) (solo instaladores; necesita el secreto `RELEASES_TOKEN`).

### Edición solo Wireless: "Audio Art Wireless Monitor"

La misma app con solo Prometheus, Grafana y el monitor Wireless (sin Dante ni RAVENNA). Tiene su propio nombre,
carpeta de datos y puertos (dashboard en http://localhost:3310, estado en http://localhost:9398), así que puede
instalarse y abrirse a la vez que la app completa.

- Construir: `bash packaging/macos/build.sh x86_64 wireless` · `build.ps1 -Edition wireless`, o en Actions con *edicion = wireless*.
- Publicar: etiqueta `wireless-vX.Y.Z` → release `wireless-monitor-vX.Y.Z` ("Wireless-Monitor-audio-art") en audio-art/public.
- Para probarla sin empaquetar: `AAM_EDITION=wireless python3 app/audioart_monitor.py`.
