"""
Driver Sennheiser - Sound Control Protocol v2 (REST/HTTPS + Server-Sent Events).

  EW-DX EM 2 / EM 2 Dante / EM 4 Dante con firmware >= 4.0 (modelos "S")

Autenticación HTTP Basic, usuario "api" y la contraseña de "3rd party access"
(se fija en Control Cockpit o WSM: Device > Access > 3rd Party Access > Secure).
El certificado del receptor es autofirmado: no se verifica.

Rutas: Sennheiser publica el árbol en su OpenAPI. Por defecto usamos las que
aparecen en el simulador incluido en WSM 4.9 (recurso "channel.0.signalStrengthIndicator"
-> /api/channel/0/signalStrengthIndicator). Si tu firmware usa otras, cámbialas en
config.json ("paths") - tools/ssc2_probe.py prueba cuáles existen.
"""
import base64
import http.client
import json
import re
import ssl
import threading
import time

from core import Device, to_float
from passwords import wait_for_change

DEFAULT_PATHS = {
    "version": "/api/ssc/version",
    "identity": "/api/device/identity",
    "site": "/api/device/site",
    "channel": "/api/channel/{i}",
    "warnings": "/api/channel/{i}/warnings",
    "rssi": "/api/channel/{i}/signalStrengthIndicator",
    "rsqi": "/api/channel/{i}/signalQualityIndicator",
    "divi": "/api/channel/{i}/diversityIndicator",
    "level": "/api/channel/{i}/level",
    "rf_channel": "/api/rf/channels/{i}",
    "encryption": "/api/rf/encryption",
    "tx": "/api/transmitters/{t}",
    "tx_battery": "/api/transmitters/{t}/battery",
    "tx_warnings": "/api/transmitters/{t}/warnings",
}


class SSCv2Device(Device):
    vendor = "sennheiser"
    protocol = "ssc2"
    default_port = 443

    def __init__(self, cfg, store):
        Device.__init__(self, cfg, store)
        self.scheme = cfg.get("scheme", "https")
        if self.scheme == "http" and not cfg.get("port"):
            self.port = 80
        self.poll_s = float(cfg.get("poll_seconds", 3))
        self.paths = dict(DEFAULT_PATHS)
        self.paths.update(cfg.get("paths") or {})
        self.user = cfg.get("user", "api")
        pw = cfg.get("password", "")
        self.cfg_passwords = [pw] if pw and pw != "CAMBIAR" else []
        self.keyring = cfg.get("_keyring")         # passwords.Keyring (contraseñas recordadas)
        self.needs_password = False
        self.key = None                            # número de serie: identifica el equipo entre eventos
        self.set_password(self.cfg_passwords[0] if self.cfg_passwords else "")
        self.ctx = ssl.create_default_context()
        self.ctx.check_hostname = False
        self.ctx.verify_mode = ssl.CERT_NONE
        self.nch = int(cfg.get("channels", 0))
        self.tx_of = {}          # canal (1..) -> índice de transmisor (0..)
        self.sse_ok = False
        self.last_rx = 0
        self._route = []

    def set_password(self, pw):
        self.auth = "Basic " + base64.b64encode(("%s:%s" % (self.user, pw)).encode()).decode()

    def authenticate(self, c):
        """Prueba la contraseña del equipo y las recordadas. True si alguna vale."""
        cands = (self.keyring.candidates(self.key, self.cfg_passwords) if self.keyring
                 else list(self.cfg_passwords))
        for pw in cands:
            self.set_password(pw)
            try:
                self.request(c, "GET", self.paths["site"])
            except ConnectionError as e:
                if str(e).startswith("401"):
                    continue
                raise
            if self.keyring:
                self.keyring.remember(self.key, pw)
            return True
        return False

    def set_up(self, up):
        if not up and self.needs_password:
            return                  # se queda la serie "falta contraseña"
        Device.set_up(self, up)

    def mark_needs_password(self):
        if not self.needs_password:
            self.log.warning("%s (%s, serie %s) necesita la contraseña de 3rd party access: "
                             "escríbela en la página de estado de la app", self.name, self.host, self.key)
        self.needs_password = True
        self.connected = False
        self.store.clear("wireless_up", {"device": self.name})
        self.store.set("wireless_up", {"vendor": self.vendor, "device": self.name, "host": self.host,
                                       "model": (self.model or "EW-DX") + " (falta contraseña)"}, 0)

    # ---------------------------------------------------------------- HTTP
    def conn(self, timeout=5):
        if self.scheme == "http":
            return http.client.HTTPConnection(self.host, self.port, timeout=timeout)
        return http.client.HTTPSConnection(self.host, self.port, timeout=timeout, context=self.ctx)

    def request(self, c, method, path, body=None):
        headers = {"Authorization": self.auth, "Accept": "application/json"}
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        c.request(method, path, body=data, headers=headers)
        r = c.getresponse()
        raw = r.read()
        if r.status == 401:
            raise ConnectionError("401: contraseña de 3rd party access incorrecta")
        if r.status >= 300:
            return r.status, None
        self.last_rx = time.time()
        try:
            return r.status, json.loads(raw.decode() or "null")
        except ValueError:
            return r.status, None

    def get(self, c, key, **kw):
        path = self.paths[key].format(**kw)
        st, data = self.request(c, "GET", path)
        if data is not None:
            self.dispatch(path, data)
        return st, data

    # -------------------------------------------------------------- sesión
    def run(self):
        c = self.conn()
        try:
            st, ver = self.get(c, "version")
            if st >= 300:
                raise ConnectionError("SSCv2 no responde en %s (%s)" % (self.paths["version"], st))
            _, ident = self.get(c, "identity")          # versión e identidad no piden contraseña
            if isinstance(ident, dict):
                self.key = str(ident.get("serial") or "") or None
                self.model = self.cfg.get("model") or ident.get("product", "") or self.model
            self.key = self.key or self.name
            if not self.authenticate(c):
                self.mark_needs_password()
                # Esperamos a que alguien guarde una contraseña nueva (o 5 min) y reintentamos
                wait_for_change(self.keyring, self.stop_event, 300)
                return
            if self.needs_password:
                self.log.info("%s: contraseña aceptada", self.name)
                self.store.clear("wireless_up", {"device": self.name})
            self.needs_password = False
            self.set_up(True)
            if isinstance(ident, dict):
                self.set_model(self.model)
                self.device_info(serial=ident.get("serial"), ssc=json.dumps(ver) if ver else "",
                                 family="ewdx-s")
            if not self.nch:
                for i in range(4):
                    st, _ = self.get(c, "channel", i=i)
                    if st >= 300:
                        break
                    self.nch = i + 1
                self.nch = self.nch or 2
            self.log.info("SSC v2 en %s:%d · %s · %d canales", self.host, self.port, self.model, self.nch)

            stop_sse = threading.Event()
            sse = threading.Thread(target=self.sse_loop, args=(stop_sse,), daemon=True)
            sse.start()
            try:
                next_poll = next_meter = 0
                while not self.stop_event.is_set():
                    now = time.time()
                    if now >= next_poll:
                        next_poll = now + self.poll_s
                        self.poll_all(c, meters=False)
                    if not self.sse_ok and now >= next_meter:
                        # Sin SSE: sondeamos los medidores una vez por segundo
                        next_meter = now + 1.0
                        self.poll_meters(c)
                    if now - self.last_rx > 20:
                        raise ConnectionError("sin datos desde hace 20 s")
                    self.stop_event.wait(0.2)
            finally:
                stop_sse.set()
        finally:
            c.close()

    def channel_paths(self, meters=True, config=True):
        out = []
        for i in range(self.nch):
            if meters:
                out += [self.paths[k].format(i=i) for k in ("rssi", "rsqi", "divi", "level")]
            if config:
                out += [self.paths[k].format(i=i) for k in ("channel", "warnings", "rf_channel")]
                t = self.tx_of.get(i + 1, i)
                out += [self.paths[k].format(t=t) for k in ("tx", "tx_battery", "tx_warnings")]
        return out

    def poll_meters(self, c):
        for p in self.channel_paths(meters=True, config=False):
            st, data = self.request(c, "GET", p)
            if data is not None:
                self.dispatch(p, data)

    def poll_all(self, c, meters):
        for p in self.channel_paths(meters=meters, config=True):
            st, data = self.request(c, "GET", p)
            if data is not None:
                self.dispatch(p, data)
            elif st == 404 and "/transmitters/" in p:
                n = self.channel_of_tx(p)
                if n:
                    self.tx_absent(n)
        try:
            self.get(c, "encryption")
        except Exception:
            pass

    def sse_loop(self, stop):
        """Suscripción SSE: el receptor empuja los medidores en cuanto cambian."""
        while not stop.is_set() and not self.stop_event.is_set():
            c = None
            try:
                c = self.conn(timeout=10)
                c.request("GET", "/api/ssc/state/subscriptions",
                          headers={"Authorization": self.auth, "Accept": "text/event-stream"})
                r = c.getresponse()
                if r.status != 200:
                    self.log.info("SSE no disponible (%s): uso sondeo", r.status)
                    return
                event, data = "message", []
                while not stop.is_set():
                    line = r.fp.readline()
                    if not line:
                        raise ConnectionError("SSE cerrado")
                    line = line.decode("utf-8", "replace").rstrip("\r\n")
                    if line.startswith("event:"):
                        event = line[6:].strip()
                    elif line.startswith("data:"):
                        data.append(line[5:].strip())
                    elif line == "":
                        if data:
                            self.on_sse(event, "\n".join(data))
                        event, data = "message", []
            except Exception as e:
                self.log.debug("SSE: %s", e)
            finally:
                self.sse_ok = False
                if c:
                    c.close()
            stop.wait(5)

    def on_sse(self, event, payload):
        try:
            obj = json.loads(payload)
        except ValueError:
            return
        self.last_rx = time.time()
        if event == "open":
            uuid = obj.get("sessionUUID")
            if uuid:
                c = self.conn()
                try:
                    st, _ = self.request(c, "PUT", "/api/ssc/state/subscriptions/%s/add" % uuid,
                                         self.channel_paths(meters=True, config=True))
                    self.sse_ok = st < 300
                    self.log.info("suscripción SSE %s (%s)", uuid, "ok" if self.sse_ok else st)
                finally:
                    c.close()
            return
        if isinstance(obj, dict):
            for path, val in obj.items():
                if isinstance(path, str) and path.startswith("/"):
                    self.dispatch(path, val)

    # ------------------------------------------------------------ mapeo
    def routes(self):
        if not self._route:
            for key in DEFAULT_PATHS:
                tpl = self.paths[key]
                rx = "^" + re.escape(tpl).replace(r"\{i\}", r"(?P<i>\d+)").replace(r"\{t\}", r"(?P<t>\d+)") + "$"
                self._route.append((re.compile(rx), key))
        return self._route

    def channel_of_tx(self, path):
        m = re.search(r"/(\d+)(/|$)", path.split("transmitters", 1)[-1])
        if not m:
            return None
        t = int(m.group(1))
        for n, tt in self.tx_of.items():
            if tt == t:
                return n
        return t + 1

    def tx_absent(self, n):
        ch = self.channel(n)
        ch.set("wireless_tx_present", 0)
        for metric in ("wireless_tx_battery_percent", "wireless_tx_battery_minutes", "wireless_tx_muted"):
            self.store.clear(metric, {"device": self.name, "channel": str(n)})

    @staticmethod
    def val(v):
        return v.get("value") if isinstance(v, dict) else v

    def dispatch(self, path, data):
        for rx, key in self.routes():
            m = rx.match(path)
            if not m:
                continue
            g = m.groupdict()
            if "i" in g:
                self.on_channel(key, int(g["i"]) + 1, data)
            elif "t" in g:
                n = self.channel_of_tx(path)
                if n:
                    self.on_tx(key, n, data)
            elif key == "encryption" and isinstance(data, dict):
                self.raw("encryption_enabled", 1 if data.get("enabled") else 0)
            return

    def on_channel(self, key, n, d):
        ch = self.channel(n, "rx")
        v = to_float(self.val(d))
        if key == "rssi" and v is not None:
            ch.set("wireless_rf_level_dbm", v, antenna="in_use")
        elif key == "rsqi" and v is not None:
            ch.set("wireless_link_quality_ratio", max(0.0, min(1.0, v / 100.0)))
        elif key == "divi" and v is not None:
            ch.set("wireless_antenna_active", 1 if v == 1 else 0, antenna="A")
            ch.set("wireless_antenna_active", 1 if v == 2 else 0, antenna="B")
            ch.set("wireless_squelch_open", 0 if v == 0 else 1)
        elif key == "level" and v is not None:
            ch.set("wireless_audio_level_dbfs", v, type="peak")
        elif key == "channel" and isinstance(d, dict):
            if "name" in d:
                ch.set_name(d["name"])
            if isinstance(d.get("mute"), bool):
                ch.set("wireless_audio_muted", 1 if d["mute"] else 0)
            mates = d.get("mates")
            if isinstance(mates, list) and mates:
                m = re.search(r"(\d+)", str(mates[0]))
                if m:
                    self.tx_of[n] = int(m.group(1)) - 1      # "TX1" -> transmitters/0
            elif isinstance(mates, list):
                self.tx_absent(n)
        elif key == "warnings" and isinstance(d, list):
            self._rxw = getattr(self, "_rxw", {})
            self._rxw[n] = d
            self.publish_warnings(n)
        elif key == "rf_channel" and isinstance(d, dict):
            f = to_float(d.get("frequency"))
            if f:
                ch.set("wireless_frequency_hz", f * 1000)

    def publish_warnings(self, n):
        w = set(getattr(self, "_rxw", {}).get(n, [])) | set(getattr(self, "_txw", {}).get(n, []))
        self.channel(n).warnings(sorted(str(x) for x in w))
        self.channel(n).set("wireless_encryption_error", 1 if any("aes" in str(x).lower() for x in w) else 0)

    def on_tx(self, key, n, d):
        ch = self.channel(n)
        if key == "tx" and isinstance(d, dict):
            typ = d.get("type") or ""
            ch.set("wireless_tx_present", 1 if typ else 0)
            self.store.clear("wireless_channel_info", {"device": self.name, "channel": str(n)})
            ch.set("wireless_channel_info", 1, tx_model=typ)
            if isinstance(d.get("mute"), bool):
                ch.set("wireless_tx_muted", 1 if d["mute"] else 0)
        elif key == "tx_battery" and isinstance(d, dict):
            g, life = to_float(d.get("gauge")), to_float(d.get("lifetime"))
            if g is not None and 0 <= g <= 100:
                ch.set("wireless_tx_battery_percent", g)
            if life is not None and life >= 0:
                ch.set("wireless_tx_battery_minutes", life)
        elif key == "tx_warnings" and isinstance(d, list):
            self._txw = getattr(self, "_txw", {})
            self._txw[n] = d
            self.publish_warnings(n)
