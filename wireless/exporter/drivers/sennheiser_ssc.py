"""
Driver Sennheiser - Sound Control Protocol v1 (SSC: JSON sobre UDP).

  EW-DX EM 2 / EM 2 Dante / EM 4 Dante (firmware < 4)
      medidores: /m/rxN/rssi (dBm), rsqi (%), divi (0/1/2), af (dBFS)
      transmisor: /mates/txN/battery/{gauge,lifetime,type}, type, name, mute, warnings
  Digital 6000 (EM 6000)
      medidores: /mm  -> por canal [RF1, RF1pk, RF2, RF2pk, DIV1, DIV2, LQI, AF, AFpk]
                 RF dBm = (v-255)/2 · AF dBFS = (v+1)/2-128 · LQI 0..255
      transmisor: /rxN/skx/{name,type,battery}

Hay que activar el acceso de terceros ("3rd party access") en el receptor
(Control Cockpit / WSM). Este driver pregunta (GET) periódicamente en vez de
suscribirse, para no gastar ninguna de las 8 suscripciones que admite el equipo.
"""
import json
import re
import socket
import time

from core import Device, to_float

D6000_ROW = ("rf1", "rf1_peak", "rf2", "rf2_peak", "div1", "div2", "lqi", "af", "af_peak")


class SSCv1Device(Device):
    vendor = "sennheiser"
    protocol = "ssc1"
    default_port = 45

    def __init__(self, cfg, store):
        Device.__init__(self, cfg, store)
        self.meter_s = max(0.1, float(cfg.get("meter_ms", 250)) / 1000.0)
        self.poll_s = float(cfg.get("poll_seconds", 3))
        # Si no se indica puerto, probamos 45 y 6970 (Digital 6000 en algunos equipos)
        self.ports = [self.port] if cfg.get("port") else [45, 6970]
        self.port_idx = 0
        self.family = ""
        self.rx = []          # canales existentes, p.ej. [1, 2]
        self.mates = {}       # canal -> "txN"
        self.sock = None
        self.last_rx = 0

    # ---------------------------------------------------------------- red
    def send(self, obj):
        self.sock.send(json.dumps(obj, separators=(",", ":")).encode())

    def pump(self, timeout):
        """Lee y procesa respuestas durante 'timeout' segundos."""
        end = time.time() + timeout
        while True:
            left = end - time.time()
            if left <= 0:
                return
            self.sock.settimeout(left)
            try:
                data = self.sock.recv(65535)
            except socket.timeout:
                return
            except ConnectionRefusedError:
                raise ConnectionError("puerto UDP %d cerrado (¿3rd party access desactivado?)" % self.port)
            try:
                msg = json.loads(data.decode("utf-8", "replace"))
            except ValueError:
                continue
            self.last_rx = time.time()
            if not self.connected:
                self.set_up(True)
            try:
                self.on_message(msg)
            except Exception as e:      # un mensaje raro no debe tirar la conexión
                self.log.debug("mensaje no procesado %s: %s", msg, e)

    def run(self):
        self.port = self.ports[self.port_idx % len(self.ports)]
        self.port_idx += 1
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.connect((self.host, self.port))
        self.last_rx = 0
        try:
            self._session()
        finally:
            self.sock.close()

    def _session(self):
        self.send({"device": {"identity": {"product": None, "version": None, "serial": None},
                              "name": None}})
        self.pump(2.0)
        if not self.last_rx:
            raise ConnectionError("sin respuesta SSC en %s:%d" % (self.host, self.port))
        self.log.info("SSC v1 en %s:%d · %s", self.host, self.port, self.model or "?")
        self.port_idx -= 1        # este puerto funciona: lo mantenemos al reconectar

        # Descubrir canales (cada uno por separado: un canal inexistente da error)
        if not self.rx:
            for n in range(1, 5):
                key = "rx%d" % n
                self.send({key: {"name": None}})
            self.pump(1.0)
        if not self.rx:
            self.rx = [1, 2]
        for n in self.rx:
            self.channel(n, "rx")

        next_meter = next_poll = 0
        while not self.stop_event.is_set():
            now = time.time()
            if now >= next_poll:
                next_poll = now + self.poll_s
                self.poll_config()
            if now >= next_meter:
                next_meter = now + self.meter_s
                self.poll_meters()
            self.pump(min(next_meter, next_poll) - time.time())
            if time.time() - self.last_rx > 15:
                raise ConnectionError("sin respuesta desde hace 15 s")

    # ------------------------------------------------------------- peticiones
    def poll_meters(self):
        if self.family == "d6000":
            self.send({"mm": None})
        else:
            self.send({"m": {"rx%d" % n: {"rssi": None, "rsqi": None, "divi": None, "af": None}
                             for n in self.rx}})

    def poll_config(self):
        if self.family == "d6000":
            for n in self.rx:
                self.send({"rx%d" % n: {"name": None, "carrier": None, "active_warnings": None,
                                        "audio_mute": None}})
                self.send({"rx%d" % n: {"skx": {"name": None, "type": None, "battery": None}}})
        else:
            for n in self.rx:
                self.send({"rx%d" % n: {"name": None, "frequency": None, "mute": None,
                                        "warnings": None, "mates": None}})
                tx = self.mates.get(n, "tx%d" % n)
                self.send({"mates": {tx: {"battery": {"gauge": None, "lifetime": None, "type": None},
                                          "type": None, "name": None, "mute": None, "warnings": None}}})
        self.send({"device": {"name": None, "encryption": None}})

    # ------------------------------------------------------------- respuestas
    def on_message(self, msg):
        if "osc" in msg:
            self.on_error(msg["osc"])
        dev = msg.get("device")
        if isinstance(dev, dict):
            ident = dev.get("identity") or {}
            if ident.get("product"):
                prod = str(ident["product"])
                self.family = "d6000" if "6000" in prod else ("ewdx" if "EW" in prod.upper() else "ssc")
                self.set_model(self.cfg.get("model") or prod)
                self.device_info(firmware=ident.get("version"), serial=ident.get("serial"),
                                 family=self.family)
            if isinstance(dev.get("encryption"), bool):
                self.raw("encryption_enabled", 1 if dev["encryption"] else 0)
        for key, val in msg.items():
            m = re.match(r"^rx(\d)$", key)
            if m and isinstance(val, dict):
                n = int(m.group(1))
                if n not in self.rx:
                    self.rx.append(n)
                    self.rx.sort()
                self.on_rx(n, val)
        if isinstance(msg.get("m"), dict):
            for key, val in msg["m"].items():
                m = re.match(r"^rx(\d)$", key)
                if m and isinstance(val, dict):
                    self.on_meter_ewdx(int(m.group(1)), val)
        if isinstance(msg.get("mm"), list):
            self.on_meter_d6000(msg["mm"])
        if isinstance(msg.get("mates"), dict):
            for tx, val in msg["mates"].items():
                if isinstance(val, dict):
                    self.on_mate(tx, val)

    def on_error(self, osc):
        # {"osc":{"error":[{"mates":{"tx2":[424, ...]}}]}}  -> 424 = no hay transmisor
        errs = osc.get("error")
        if not isinstance(errs, list):
            return
        text = json.dumps(errs)
        for tx in set(re.findall(r'"(tx\d)"[^0-9]*424', text)):
            chans = [n for n, t in self.mates.items() if t == tx] or [int(tx[2:])]
            for n in chans:
                if n in self.rx:
                    self.tx_absent(n)

    def tx_absent(self, n):
        ch = self.channel(n)
        ch.set("wireless_tx_present", 0)
        for metric in ("wireless_tx_battery_percent", "wireless_tx_battery_minutes", "wireless_tx_muted"):
            self.store.clear(metric, {"device": self.name, "channel": str(n)})

    def on_rx(self, n, v):
        ch = self.channel(n, "rx")
        if "name" in v:
            ch.set_name(v["name"])
        freq = to_float(v.get("frequency", v.get("carrier")))
        if freq:
            ch.set("wireless_frequency_hz", freq * 1000)
        for k in ("mute", "audio_mute"):
            if isinstance(v.get(k), bool):
                ch.set("wireless_audio_muted", 1 if v[k] else 0)
        warns = v.get("warnings", v.get("active_warnings"))
        if isinstance(warns, list):
            self._rx_warn = getattr(self, "_rx_warn", {})
            self._rx_warn[n] = [w for w in warns if w]
            self.publish_warnings(n)
            ch.set("wireless_encryption_error", 1 if any("aes" in str(w).lower() for w in warns) else 0)
        mates = v.get("mates")
        if isinstance(mates, list) and mates:
            m = re.search(r"(tx\d)", str(mates[0]))
            if m:
                self.mates[n] = m.group(1)
        skx = v.get("skx")
        if isinstance(skx, dict):
            self.on_skx(n, skx)

    def publish_warnings(self, n):
        rx = getattr(self, "_rx_warn", {}).get(n, [])
        tx = getattr(self, "_tx_warn", {}).get(n, [])
        self.channel(n).warnings(sorted(set(rx) | set(tx)))

    def on_mate(self, tx, v):
        chans = [n for n, t in self.mates.items() if t == tx]
        if not chans:
            m = re.match(r"tx(\d)", tx)
            chans = [int(m.group(1))] if m else []
        for n in chans:
            ch = self.channel(n)
            if "type" in v:
                present = bool(v.get("type"))
                ch.set("wireless_tx_present", 1 if present else 0)
                self.store.clear("wireless_channel_info", {"device": self.name, "channel": str(n)})
                ch.set("wireless_channel_info", 1, tx_model=v.get("type") or "")
            bat = v.get("battery")
            if isinstance(bat, dict):
                g, life = to_float(bat.get("gauge")), to_float(bat.get("lifetime"))
                if g is not None and 0 <= g <= 100:
                    ch.set("wireless_tx_battery_percent", g)
                if life is not None and life >= 0:
                    ch.set("wireless_tx_battery_minutes", life)
            if isinstance(v.get("mute"), bool):
                ch.set("wireless_tx_muted", 1 if v["mute"] else 0)
            if isinstance(v.get("warnings"), list):
                self._tx_warn = getattr(self, "_tx_warn", {})
                self._tx_warn[n] = [w for w in v["warnings"] if w]
                self.publish_warnings(n)

    def on_skx(self, n, skx):
        ch = self.channel(n)
        name = skx.get("name")
        if name is not None:
            present = bool(str(name).strip())
            ch.set("wireless_tx_present", 1 if present else 0)
            if not present:
                self.tx_absent(n)
        typ = skx.get("type")
        if isinstance(typ, list) and typ:
            self.store.clear("wireless_channel_info", {"device": self.name, "channel": str(n)})
            ch.set("wireless_channel_info", 1, tx_model=typ[0])
        bat = skx.get("battery")
        if isinstance(bat, list) and len(bat) >= 1:
            state = str(bat[0]).lower()
            pct = {"100%": 100, "70%": 70, "30%": 30, "low": 10}.get(state)
            if pct is not None:
                ch.set("wireless_tx_battery_percent", pct)
            if len(bat) >= 2:
                m = re.match(r"^(\d+):(\d\d)$", str(bat[1]))
                if m:
                    ch.set("wireless_tx_battery_minutes", int(m.group(1)) * 60 + int(m.group(2)))

    def on_meter_ewdx(self, n, v):
        ch = self.channel(n, "rx")
        rssi, rsqi, divi, af = (to_float(v.get(k)) for k in ("rssi", "rsqi", "divi", "af"))
        if rssi is not None:
            ch.set("wireless_rf_level_dbm", rssi, antenna="in_use")
        if rsqi is not None:
            ch.set("wireless_link_quality_ratio", max(0.0, min(1.0, rsqi / 100.0)))
        if divi is not None:
            ch.set("wireless_antenna_active", 1 if divi == 1 else 0, antenna="A")
            ch.set("wireless_antenna_active", 1 if divi == 2 else 0, antenna="B")
            ch.set("wireless_squelch_open", 0 if divi == 0 else 1)
        if af is not None:
            ch.set("wireless_audio_level_dbfs", af, type="peak")

    def on_meter_d6000(self, rows):
        for i, row in enumerate(rows):
            if not isinstance(row, list) or len(row) < 9:
                continue
            n = i + 1
            if n not in self.rx:
                continue
            ch = self.channel(n, "rx")
            r = dict(zip(D6000_ROW, row))
            ch.set("wireless_rf_level_dbm", (r["rf1"] - 255) / 2.0, antenna="A")
            ch.set("wireless_rf_level_dbm", (r["rf2"] - 255) / 2.0, antenna="B")
            ch.set("wireless_antenna_active", 1 if r["div1"] else 0, antenna="A")
            ch.set("wireless_antenna_active", 1 if r["div2"] else 0, antenna="B")
            ch.set("wireless_link_quality_ratio", r["lqi"] / 255.0)
            ch.set("wireless_audio_level_dbfs", (r["af"] + 1) / 2.0 - 128, type="peak")
