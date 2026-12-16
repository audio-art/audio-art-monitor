"""
Driver Wisycom (y cualquier equipo Ember+) - MRK980, MTK952, MTK982, MCR54...

Activa Ember+ en el equipo (o en Wisycom Manager: Tools > Options > EMBER+
PROVIDER, puerto 9000 por defecto) y en cada equipo (Settings > EMBER+).

El árbol Ember+ de Wisycom no está documentado, así que:
  1) Todos los parámetros numéricos se exportan tal cual como
     wireless_emberplus_value{path="MRK980/Receiver 1/RF Level A"}.
  2) Unas reglas heurísticas reconocen nombres típicos (RF, battery, name,
     frequency, audio, mute, pilot...) y los pasan a las métricas comunes.
  3) Puedes añadir reglas exactas en config.json ("rules") cuando tengamos
     el volcado real (tools/ember_dump.py).

Árbol real de un MRK980 (volcado del 16-dic-2026, ver tools/ember_dump.py):
    root (MRK980) / RX1 (Receiver #1) / name, freq_hz, battery, rssi_a, rssi_b, lq_a, lq_b,
                                        squelch_on, audio_routing
  rssi_* en dBµV (-10..80), lq_* calidad 0-100 por antena, battery=0 -> sin transmisor
  (no es una batería vacía); squelch_on no es fiable para saber si hay TX y se exporta tal cual. No hay nivel de audio.
Esos nombres se reconocen directamente (wisycom_param); las reglas de config.json mandan.

Regla: {"match": "Receiver (?P<ch>\\d)/RF Level (?P<ant>[AB])$", "metric": "rf_dbuv"}
Métricas de regla: rf_dbuv, rf_dbm, rf_auto, quality_percent, audio_percent,
audio_dbfs, battery_percent, battery_minutes, frequency, name, audio_mute,
rf_mute, tx_mute, pilot, tx_present, warning, ignore.
Opcionales: "channel", "antenna", "kind" (rx|iem), "scale", "offset".
"""
import re
import time

from core import Device, to_float, dbuv_to_dbm, METRIC_HELP
from .emberplus import EmberConsumer

METRIC_HELP["wireless_squelch_on"] = "Wisycom: parámetro squelch_on del receptor (tal cual)"
METRIC_HELP["wireless_emberplus_value"] = "Valor numérico de cualquier parámetro Ember+ (ruta completa)"

CH_RE = re.compile(r"(?:receiver|rx|channel|chan|ch|transmitter|tx|input|output)\s*[_ #.-]?\s*(\d+)", re.I)
IEM_MODEL_RE = re.compile(r"MTK|MTP|IEM", re.I)
IEM_NODE_RE = re.compile(r"^(transmitter|iem)", re.I)
# Nombres de parámetro del árbol Ember+ de Wisycom (MRK980)
WISY_AB_RE = re.compile(r"^(rssi|lq)_([ab])$", re.I)
WISY_NAMES = {"name", "freq_hz", "battery", "squelch_on", "audio_routing"}


def heuristic(last, full):
    """Clasifica un parámetro por su nombre. Devuelve (métrica, antena) o (None, None)."""
    l = last.lower()
    ant = None
    m = re.search(r"(?:^|[\s_.-])(a|b|1|2)$", l) or re.search(r"\bant(?:enna)?\s*([ab12])\b", l)
    if m:
        ant = {"1": "A", "2": "B"}.get(m.group(1), m.group(1).upper())
    if re.search(r"rf|rssi|signal|field", l) and not re.search(r"mute|power|squelch|gain|band|mode|out", l):
        return "rf_auto", ant
    if re.search(r"quality|\blq\b|lqi", l):
        return "quality_percent", None
    if re.search(r"batt|accu", l):
        if re.search(r"time|min|runtime|remain", l):
            return "battery_minutes", None
        if not re.search(r"type|alarm|warn|mode", l):
            return "battery_percent", None
    if re.search(r"^name$|label|^user ?name", l):
        return "name", None
    if re.search(r"freq", l) and not re.search(r"step|bank|group|min|max", l):
        return "frequency", None
    if re.search(r"\baf\b|audio|deviation|modulation|\bdev\b|level", l) and not re.search(r"gain|out|mute|trim", l):
        return "audio_auto", None
    if "mute" in l:
        return ("rf_mute" if "rf" in l else "audio_mute"), None
    if re.search(r"pilot|tone ?sq|tsq", l):
        return "pilot", None
    return None, None


class EmberDevice(Device):
    vendor = "wisycom"
    protocol = "emberplus"
    default_port = 9000

    def __init__(self, cfg, store):
        Device.__init__(self, cfg, store)
        self.vendor = cfg.get("vendor", "wisycom").lower()
        if self.vendor in ("emberplus", "ember+"):
            self.vendor = "emberplus"
        self.rules = []
        for r in cfg.get("rules") or []:
            try:
                self.rules.append((re.compile(r["match"], re.I), r))
            except (re.error, KeyError) as e:
                self.log.error("regla inválida %s: %s", r, e)
        self.use_heuristics = cfg.get("heuristics", True)
        self.export_all = cfg.get("export_all", True)
        self.max_series = int(cfg.get("max_series", 3000))
        self.cons = None
        self.cache = {}
        self.exported = set()

    def run(self):
        self.cons = EmberConsumer(self.host, self.port, on_param=self.on_param,
                                  on_tree=self.on_tree, log=self.log)
        self.cons.connect()
        self.set_up(True)
        self.log.info("Ember+ conectado a %s:%d", self.host, self.port)
        last_ka = last_refresh = time.time()
        try:
            while not self.stop_event.is_set():
                if not self.cons.poll():
                    raise ConnectionError("el equipo cerró la conexión Ember+")
                now = time.time()
                if now - last_ka > 5:
                    self.cons.keepalive()
                    last_ka = now
                if now - last_refresh > 5:
                    # Los parámetros que no cambian (nombre, frecuencia...) no vuelven
                    # a llegar: los republicamos para que no caduquen.
                    last_refresh = now
                    for el in list(self.cons.elements.values()):
                        if el.kind == "param" and "value" in el.f:
                            self.on_param(el)
                if now - self.cons.last_rx > 20:
                    raise ConnectionError("sin datos Ember+ desde hace 20 s")
        finally:
            self.cons.close()

    def on_tree(self):
        n = sum(1 for e in self.cons.elements.values() if e.kind == "param")
        self.log.info("árbol Ember+ recorrido: %d elementos, %d parámetros",
                      len(self.cons.elements), n)
        self.device_info(elements=len(self.cons.elements), family="emberplus")
        # Modelo: la descripción del nodo raíz (Wisycom pone ahí "MRK980")
        if not self.cfg.get("model"):
            for p, e in sorted(self.cons.elements.items()):
                if len(p) == 1 and e.kind == "node" and e.f.get("description"):
                    self.set_model(str(e.f["description"]).strip())
                    break

    # ------------------------------------------------------------------
    def on_param(self, el):
        path = self.cons.id_path(el.path)
        value, label = self.cons.display_value(el)
        last = path.rsplit("/", 1)[-1]

        if isinstance(value, str) and re.search(r"model|product|device ?type", last, re.I):
            if not self.cfg.get("model"):
                self.set_model(value)

        if self.export_all and isinstance(value, (int, float)):
            if path in self.exported or len(self.exported) < self.max_series:
                self.exported.add(path)
                self.store.set("wireless_emberplus_value",
                               {"vendor": self.vendor, "device": self.name, "path": path},
                               1 if value is True else value)

        rule = None
        for rx, r in self.rules:
            m = rx.search(path)
            if m:
                rule = (r, m.groupdict())
                break
        if rule:
            r, g = rule
            metric = r.get("metric")
            if metric == "ignore":
                return
            ch = int(r.get("channel") or g.get("ch") or self.guess_ch(path))
            ant = r.get("antenna") or (g.get("ant") or "").upper() or None
            kind = r.get("kind") or self.kind_of(path)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                value = value * float(r.get("scale", 1)) + float(r.get("offset", 0))
            self.apply(metric, ch, ant, kind, value, label, last)
            return
        lw = last.lower()
        if lw in WISY_NAMES or WISY_AB_RE.match(lw):
            self.wisycom_param(lw, path, value, label)
            return
        if not self.use_heuristics:
            return
        metric, ant = heuristic(last, path)
        if metric:
            kind = self.kind_of(path)
            self.apply(metric, self.guess_ch(path), ant, kind, value, label, last)

    def wisycom_param(self, lw, path, value, label):
        n, kind = self.guess_ch(path), self.kind_of(path)
        m = WISY_AB_RE.match(lw)
        if m:
            what, ant = m.group(1).lower(), m.group(2).upper()
            if what == "rssi":
                self.apply("rf_dbuv", n, ant, kind, value, label, lw)
            else:
                # calidad por antena: el receptor usa la mejor de las dos
                self.cache[(n, "lq", ant)] = to_float(value)
                q = [v for (c, k, _), v in self.cache.items() if c == n and k == "lq" and v is not None]
                if q:
                    self.apply("quality_percent", n, None, kind, max(q), label, lw)
            return
        if lw == "squelch_on":
            # Se exporta tal cual: en el MRK980 real no indica de forma fiable si hay transmisor
            self.channel(n, kind).set("wireless_squelch_on", 1 if to_float(value) else 0)
            return
        if lw == "battery":
            # El MRK980 da battery=0 cuando no recibe ningún transmisor: eso es "sin TX",
            # no una batería vacía. Con batería > 0 hay transmisor enlazado.
            v = to_float(value)
            if v is None:
                return
            self.channel(n, kind).set("wireless_tx_present", 1 if v > 0 else 0)
            if v > 0:
                self.apply("battery_percent", n, None, kind, v, label, lw)
            return
        if lw == "name":
            if isinstance(value, str) and value.strip():
                self.apply("name", n, None, kind, value.strip(), label, lw)
            return
        if lw == "freq_hz":
            self.apply("frequency", n, None, kind, value, label, lw)
            return
        # audio_routing: es una configuración, no un nivel de audio

    def kind_of(self, path):
        """iem si el equipo es un transmisor (MTK/MTP) o la ruta cuelga de un nodo 'Transmitter'."""
        if self.cfg.get("kind"):
            return self.cfg["kind"]
        if IEM_MODEL_RE.search(self.model or ""):
            return "iem"
        nodes = path.split("/")[:-1]
        return "iem" if any(IEM_NODE_RE.search(n.strip()) for n in nodes) else "rx"

    @staticmethod
    def guess_ch(path):
        m = None
        for m in CH_RE.finditer(path):
            pass
        return int(m.group(1)) if m else 1

    def apply(self, metric, n, ant, kind, v, label, last):
        ch = self.channel(n, kind)
        num = None if isinstance(v, (str, bytes)) else to_float(v)
        if metric == "name":
            if isinstance(v, str):
                ch.set_name(v)
            return
        if metric == "warning":
            active = bool(v) if not isinstance(v, str) else v.lower() not in ("", "ok", "none", "off")
            ch.set("wireless_warning", 1 if active else 0, warning=last)
            return
        if num is None:
            return
        if metric in ("rf_auto", "rf_dbuv", "rf_dbm"):
            if metric == "rf_dbuv" or (metric == "rf_auto" and num > -5):
                num = dbuv_to_dbm(num)
            ch.set("wireless_rf_level_dbm", num, antenna=ant or "in_use")
        elif metric == "quality_percent":
            ch.set("wireless_link_quality_ratio", max(0.0, min(1.0, num / 100.0)))
        elif metric in ("audio_percent", "audio_auto", "audio_dbfs"):
            if metric == "audio_dbfs" or (metric == "audio_auto" and num < 0):
                ch.set("wireless_audio_level_dbfs", num, type="peak")
            else:
                ch.set("wireless_audio_level_percent", num, type="peak")
        elif metric == "battery_percent":
            if 0 <= num <= 100:
                ch.set("wireless_tx_battery_percent", num)
        elif metric == "battery_minutes":
            if num >= 0:
                ch.set("wireless_tx_battery_minutes", num)
        elif metric == "frequency":
            hz = num * 1e6 if num < 1e4 else (num * 1e3 if num < 1e7 else num)
            ch.set("wireless_frequency_hz", hz)
        elif metric == "audio_mute":
            ch.set("wireless_audio_muted", 1 if num else 0)
        elif metric == "rf_mute":
            ch.set("wireless_rf_muted", 1 if num else 0)
        elif metric == "tx_mute":
            ch.set("wireless_tx_muted", 1 if num else 0)
        elif metric == "pilot":
            ch.set("wireless_squelch_open", 1 if num else 0)
        elif metric == "tx_present":
            ch.set("wireless_tx_present", 1 if num else 0)
