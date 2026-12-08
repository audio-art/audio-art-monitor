# Wireless Monitor · Audio Art

Monitor de micrófonos inalámbricos e IEM para Prometheus + Grafana, junto al monitor de Dante y el de RAVENNA/AES67.
Solo **lee** de los equipos: nunca cambia frecuencias, ganancias ni mutes.

| Marca | Equipos | Protocolo | Qué activar en el equipo |
|---|---|---|---|
| **Shure** | AD4D/AD4Q, ULXD4/4D/4Q, QLXD4, SLXD4/4D, **P10T** (PSM1000), **ADTD/ADTQ** (Axient Digital PSM) | Command strings, TCP 2202 | Nada (red de control con IP) |
| **Sennheiser** | EW-DX EM 2 / EM 4 (firmware < 4), **Digital 6000** (EM 6000) | SSC v1, UDP 45 | *3rd party access* (Control Cockpit / WSM) |
| **Sennheiser** | EW-DX firmware ≥ 4 (EWDX…S) | SSC v2, HTTPS | *3rd party access → Secure*, con contraseña |
| **Sennheiser** | EM 300-500 G4, **SR IEM G4** | Media control, UDP 53212 | Red configurada |
| **Wisycom** | MRK980, **MTK952 / MTK982** (IEM) | Ember+, TCP 9000 | Ember+ en Wisycom Manager *y* en cada equipo |

## Qué mide (iguales nombres para todas las marcas)

`wireless_rf_level_dbm{antenna}` · `wireless_link_quality_ratio` (0-1) · `wireless_antenna_active` ·
`wireless_audio_level_dbfs` / `_percent` · `wireless_tx_present` · `wireless_tx_battery_percent` / `_minutes` / `_bars` ·
`wireless_tx_muted` · `wireless_audio_muted` · `wireless_rf_muted` (IEM) · `wireless_frequency_hz` ·
`wireless_interference` · `wireless_encryption_error` · `wireless_warning{warning}` · `wireless_up`

Etiquetas: `vendor, device, model, channel, name, kind (rx|iem), key (equipo/canal)`.
Los niveles en dBµV (G4, Wisycom) se pasan a dBm con `dBm = dBµV − 107` (50 Ω).

## Instalación en el Mac

```bash
./run-mac.sh                 # prueba en primer plano  ->  http://localhost:9878
bash mac/install.sh          # instalarlo como servicio (arranca solo)
```
Solo necesita el `python3` del sistema (si falta: `xcode-select --install`). Sin dependencias.

### Descubrimiento automático (por defecto)

Igual que Wireless Workbench, WSM o Wisycom Manager, **el monitor encuentra los equipos solo**:
no hace falta escribir IPs. Busca en todas las redes cableadas del Mac (la Wi-Fi no), así que vale
para cualquier evento y cualquier subred:

* al arrancar, cada vez que cambian las redes del Mac (otro evento, otra IP, otro adaptador) y cada 2 min;
* Shure por su anuncio multicast y el puerto 2202 · Sennheiser por Bonjour (`_ssc._udp`, `_ssc-https._tcp`)
  y sus puertos 45 / 6970 / 53212 · Wisycom por Ember+ (9000);
* los equipos de eventos anteriores que llevan 10 min sin responder se retiran solos;
* un Ember+ que no parezca Wisycom (p.ej. un Lawo) no se añade.

`config.json` solo hace falta para ajustes (copia `config.example.json`):
`ssc2_password` (EW-DX con firmware ≥ 4), `discovery_subnets` (limitar la búsqueda),
`discovery_include_wifi`, o equipos fijos en `devices`.

Para ver qué encuentra sin arrancar el monitor: `python3 tools/descubrir.py`

**Prometheus:** añade el job de `prometheus-scrape.yml` a tu `prometheus.yml` y reinicia.

**Grafana:**
1. Instala el plugin del gráfico circular: **Business Charts** (`volkovlabs-echarts-panel`).
   En Docker añade a tu Grafana: `GF_PLUGINS_PREINSTALL=volkovlabs-echarts-panel` (Grafana 12) o
   `GF_INSTALL_PLUGINS=volkovlabs-echarts-panel` (Grafana 10/11) y reinicia.
   Sin el plugin todo lo demás funciona; solo esos paneles salen vacíos.
2. *Dashboards → New → Import* → `grafana/wireless-monitor-dashboard.json` → elige tu Prometheus.

**Logo Audio Art en Grafana (opcional):** el dashboard ya lleva tu banner. Para cambiar también el icono del menú
y de la pestaña del navegador, monta en tu contenedor de Grafana los ficheros de `grafana/brand/`
(mira las líneas `volumes` de `docker-compose.yml`). El título "Grafana" de la ventana no se puede cambiar
en la versión gratuita.

## Dashboard

* Cabecera con tu banner, contadores (equipos, canales con TX, alarmas, batería mínima, peor RF).
* **Alarmas activas**: equipo sin conexión, batería < 30 min o < 20 %, RF < −85 dBm, calidad < 40 %,
  interferencia, error de cifrado y los avisos propios de cada equipo.
* **Tabla de receptores** con RF, calidad, audio, batería y transmisor por canal. **Tabla de IEM.**
* **RF circular por canal**: una vuelta = el rango de tiempo elegido (5 min, 1 h…); radio = RF
  (centro −100 dBm, borde −20 dBm), una línea por antena y un anillo exterior con la calidad.
  Vista previa: `grafana/preview-rf-circular.png`.
* **Detalle por canal** (fila repetida): RF por antena en el tiempo, calidad/audio, batería, frecuencia.

Filtros arriba: marca, equipo, canal.

## Herramientas

| | |
|---|---|
| `tools/descubrir.py [--subnet 10.17.197.0/24] [--merge config.json]` | Busca los equipos y genera/actualiza `config.json`. |
| `tools/aplicar_marca.py --file X.json` · `--grafana http://localhost:3000 --title RAVENNA` | Pone la cabecera, colores y enlace Audio Art a otros dashboards (Dante, RAVENNA...). Hace copia antes. |
| `tools/ember_dump.py IP [9000] -o arbol.txt` | Vuelca el árbol Ember+ de un Wisycom (o Lawo). **Mándamelo** para afinar el mapeo. |
| `tools/ssc2_probe.py IP CONTRASEÑA` | Comprueba qué rutas SSC v2 responde un EW-DX con firmware ≥ 4. |
| `tools/sim_*.py` | Simuladores de cada marca para probar sin equipos. **No los lances en la red de producción.** |
| `tools/build_dashboard.py` | Regenera el dashboard (colores, umbrales, imágenes de `grafana/brand/`). |

## Lo que queda por confirmar con equipos reales

* **Wisycom**: el árbol Ember+ del MRK980/MTK no está publicado. El driver exporta *todos* los valores
  (`wireless_emberplus_value{path=…}`) y reconoce nombres típicos (RF, battery, name, frequency, audio,
  mute, pilot). Con el volcado de `ember_dump.py` se añaden reglas exactas en `config.json`:
  `{"match": "Receiver (?P<ch>\\d)/RF Level (?P<ant>[AB])$", "metric": "rf_dbuv"}`.
* **EW-DX firmware ≥ 4**: rutas tomadas del simulador que trae WSM 4.9; confírmalas con `ssc2_probe.py`.
  Se pueden cambiar en `config.json` → `"paths"`.
* **ADTQ/ADTD y P10T**: Shure no publica sus command strings en detalle; lo reconocido se mapea
  y el resto sale en `wireless_raw{key=…}` para ajustarlo.
* **Digital 6000**: el orden de los 9 valores de `/mm` se ha deducido del ejemplo de la documentación.
* Límite de conexiones: el EW-DX/EM 6000 admite 8 suscriptores SSC v1; por SSC v1 este monitor **no se
  suscribe** (pregunta periódicamente), así que no ocupa ninguno. Por SSC v2 usa una sesión SSE.
* Shure: falta comprobar que WWB y el monitor pueden estar conectados a la vez al mismo receptor.
