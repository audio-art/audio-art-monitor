"""
Núcleo común del monitor de inalámbricos.

Cada driver (Shure, Sennheiser, Wisycom...) traduce su protocolo a un modelo
común y lo publica en el Store. El Store genera el texto de /metrics para
Prometheus.

Compatible con Python 3.8+ (el Python del sistema en macOS Monterey).
"""
import logging
import threading
import time

log = logging.getLogger("wireless")

# --------------------------------------------------------------------------
# Métricas comunes. Todas llevan las etiquetas vendor, device, model, channel,
# name y kind (rx = receptor de micro, iem = transmisor de in-ear).
# --------------------------------------------------------------------------
METRIC_HELP = {
    "wireless_up": "1 si el exportador está conectado al equipo",
    "wireless_device_info": "Información del equipo (siempre 1)",
    "wireless_channel_info": "Información del canal (siempre 1)",
    "wireless_rf_level_dbm": "Nivel de RF por antena en dBm (dBµV se convierte: dBm = dBµV - 107)",
    "wireless_link_quality_ratio": "Calidad del enlace normalizada 0..1 (Shure 0-5, Sennheiser RSQI %, LQI 0-255)",
    "wireless_antenna_active": "1 si esa antena es la que está en uso (diversity)",
    "wireless_audio_level_dbfs": "Nivel de audio en dBFS (type=peak|rms)",
    "wireless_audio_level_percent": "Nivel de audio en % (equipos que no dan dBFS: G4, desviación FM)",
    "wireless_tx_present": "1 si hay un transmisor (petaca/mano) enlazado y emitiendo",
    "wireless_tx_battery_percent": "Carga de la batería del transmisor en %",
    "wireless_tx_battery_minutes": "Autonomía restante del transmisor en minutos",
    "wireless_tx_battery_bars": "Barras de batería del transmisor (0-5)",
    "wireless_tx_battery_info": "Tipo de batería del transmisor (etiqueta type: ALKA, NIMH, LITH, LION…)",
    "wireless_tx_battery_health_percent": "Salud de la batería en %",
    "wireless_tx_battery_temperature_celsius": "Temperatura de la batería",
    "wireless_tx_muted": "1 si el transmisor está en mute",
    "wireless_tx_rf_power_mw": "Potencia RF del transmisor en mW",
    "wireless_audio_muted": "1 si la salida de audio del canal está en mute",
    "wireless_rf_muted": "1 si la portadora RF está apagada (transmisores IEM)",
    "wireless_frequency_hz": "Frecuencia del canal en Hz",
    "wireless_interference": "1 si el equipo detecta interferencia",
    "wireless_encryption_error": "1 si hay error/discordancia de cifrado",
    "wireless_warning": "Avisos activos del canal (1 por aviso)",
    "wireless_squelch_open": "1 si el squelch/pilot está abierto",
    "wireless_last_update_timestamp_seconds": "Última vez que llegó un dato del canal (epoch)",
    "wireless_raw": "Valores numéricos sin mapear (para diagnóstico)",
    "wireless_channel_key": "Un canal por serie: key=equipo/canal y label legible (para variables de Grafana)",
}

INFO_METRICS = ("wireless_up", "wireless_device_info")


def _esc(v):
    return str(v).replace("\\", "\\\\").replace("\n", " ").replace('"', '\\"')


class Store(object):
    """Almacén thread-safe de series. Cada serie caduca si no se refresca."""

    def __init__(self, stale_seconds=15.0):
        self.stale = stale_seconds
        self._lock = threading.Lock()
        self._series = {}       # (metric, frozenset(labels)) -> (value, ts)

    def set(self, metric, labels, value, ts=None):
        if value is None:
            return
        try:
            value = float(value)
        except (TypeError, ValueError):
            return
        key = (metric, tuple(sorted((k, str(v)) for k, v in labels.items() if v is not None)))
        with self._lock:
            self._series[key] = (value, ts or time.time())

    def clear(self, metric=None, match=None):
        """Borra series. match = dict de etiquetas que deben coincidir."""
        with self._lock:
            for key in list(self._series):
                m, lab = key
                if metric and m != metric:
                    continue
                if match:
                    d = dict(lab)
                    if any(d.get(k) != str(v) for k, v in match.items()):
                        continue
                del self._series[key]

    def render(self):
        now = time.time()
        out = {}
        with self._lock:
            for (metric, labels), (value, ts) in list(self._series.items()):
                if metric not in INFO_METRICS and now - ts > self.stale:
                    del self._series[(metric, labels)]
                    continue
                out.setdefault(metric, []).append((labels, value))
        lines = []
        for metric in sorted(out):
            lines.append("# HELP %s %s" % (metric, METRIC_HELP.get(metric, metric)))
            lines.append("# TYPE %s gauge" % metric)
            for labels, value in sorted(out[metric]):
                lab = ",".join('%s="%s"' % (k, _esc(v)) for k, v in labels)
                if value != value:          # NaN
                    sval = "NaN"
                elif value == int(value) and abs(value) < 1e15:
                    sval = str(int(value))
                else:
                    sval = repr(round(value, 3))
                lines.append("%s{%s} %s" % (metric, lab, sval))
        return "\n".join(lines) + "\n"

    def snapshot(self):
        with self._lock:
            return [
                {"metric": m, "labels": dict(l), "value": v, "age": round(time.time() - ts, 1)}
                for (m, l), (v, ts) in self._series.items()
            ]


class Channel(object):
    """Ayudante para publicar métricas de un canal con sus etiquetas."""

    def __init__(self, device, number, kind="rx"):
        self.device = device
        self.number = number
        self.kind = kind
        self.name = ""

    def labels(self, **extra):
        d = {
            "vendor": self.device.vendor,
            "device": self.device.name,
            "model": self.device.model or "",
            "channel": str(self.number),
            "name": (self.name or "").strip(),
            "kind": self.kind,
            "key": "%s/%s" % (self.device.name, self.number),
        }
        d.update(extra)
        return d

    def set(self, metric, value, **extra):
        store = self.device.store
        store.set(metric, self.labels(**extra), value)
        now = time.time()
        store.set("wireless_last_update_timestamp_seconds", self.labels(), now)
        nm = (self.name or "").strip()
        store.set("wireless_channel_key", {
            "vendor": self.device.vendor, "device": self.device.name, "kind": self.kind,
            "channel": str(self.number), "key": "%s/%s" % (self.device.name, self.number),
            "label": "%s  (%s/%s)" % (nm, self.device.name, self.number) if nm
                     else "%s/%s" % (self.device.name, self.number)}, 1, now)

    def set_name(self, name):
        name = (name or "").strip()
        if name != self.name:
            # El nombre es una etiqueta: al cambiar, borramos las series antiguas.
            self.device.store.clear(match={"device": self.device.name, "channel": str(self.number)})
            self.name = name

    def warnings(self, active):
        """Publica la lista de avisos activos (lista de strings)."""
        self.device.store.clear("wireless_warning", {"device": self.device.name, "channel": str(self.number)})
        for w in active or []:
            w = str(w).strip()
            if w and w.upper() not in ("OK", "NONE", ""):
                self.set("wireless_warning", 1, warning=w)


class Device(object):
    """Base de todos los drivers. Cada equipo corre en su propio hilo."""

    vendor = "generic"
    protocol = ""
    default_port = 0

    def __init__(self, cfg, store):
        self.cfg = cfg
        self.store = store
        self.name = cfg.get("name") or cfg["host"]
        self.host = cfg["host"]
        self.port = int(cfg.get("port") or self.default_port)
        self.model = cfg.get("model", "")
        self.channels = {}
        self.connected = False
        self.discovered = bool(cfg.get("_discovered"))
        self.last_seen = time.time()
        self.stop_event = threading.Event()
        self.log = logging.getLogger("%s.%s" % (self.vendor, self.name))
        self.thread = None

    # -- utilidades -------------------------------------------------------
    def channel(self, n, kind=None):
        n = int(n)
        ch = self.channels.get(n)
        if ch is None:
            ch = self.channels[n] = Channel(self, n, kind or self.cfg.get("kind", "rx"))
        elif kind:
            ch.kind = kind
        return ch

    def set_up(self, up):
        self.connected = bool(up)
        if up:
            self.last_seen = time.time()
        self.store.set("wireless_up", {"vendor": self.vendor, "device": self.name,
                                       "host": self.host, "model": self.model or ""}, 1 if up else 0)

    def set_model(self, model):
        model = (model or "").strip()
        if model and model != self.model:
            self.store.clear(match={"device": self.name})
            self.model = model
        self.set_up(self.connected)

    def device_info(self, **info):
        labels = {"vendor": self.vendor, "device": self.name, "host": self.host, "model": self.model or ""}
        labels.update({k: str(v).strip() for k, v in info.items() if v is not None})
        self.store.clear("wireless_device_info", {"device": self.name})
        self.store.set("wireless_device_info", labels, 1)

    def raw(self, key, value, channel=None):
        try:
            v = float(value)
        except (TypeError, ValueError):
            return
        labels = {"vendor": self.vendor, "device": self.name, "key": key}
        if channel is not None:
            labels["channel"] = str(channel)
        self.store.set("wireless_raw", labels, v)

    # -- ciclo de vida ----------------------------------------------------
    def start(self):
        self.thread = threading.Thread(target=self._loop, name=self.name, daemon=True)
        self.thread.start()

    def stop(self):
        self.stop_event.set()

    def _loop(self):
        self.set_up(False)
        delay = 2
        while not self.stop_event.is_set():
            try:
                self.run()            # vuelve cuando se pierde la conexión
                delay = 2
            except Exception as e:    # noqa
                self.log.warning("conexión perdida: %s", e)
                self.log.debug("detalle", exc_info=True)
            self.set_up(False)
            self.stop_event.wait(delay)
            delay = min(delay * 2, 30)

    def run(self):
        raise NotImplementedError


def to_float(v, default=None):
    try:
        return float(v)
    except (TypeError, ValueError):
        return default


def dbuv_to_dbm(dbuv):
    """dBµV sobre 50 ohm -> dBm."""
    return None if dbuv is None else dbuv - 107.0
