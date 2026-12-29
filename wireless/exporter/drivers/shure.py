"""
Driver Shure - "command strings" por TCP 2202.

Receptores : AD4D, AD4Q (Axient Digital), ULXD4/4D/4Q, QLXD4, SLXD4/4D (+)
IEM        : P10T (PSM1000), ADTD/ADTQ (Axient Digital PSM)

Formato:  < GET x PROP >   < REP x PROP valor >   < SAMPLE x ALL ... >
Las mediciones en tiempo real llegan como SAMPLE cada METER_RATE ms.
Las propiedades del transmisor (batería, modelo...) se piden con GET x ALL
cada pocos segundos y además el equipo avisa (REP) cuando cambian.

Cada familia codifica distinto los niveles:
  Axient Digital : RSSI y audio  -> valor - 120  (dBm / dBFS), dos o cuatro antenas
  ULX-D / QLX-D  : RF  -> valor - 128 dBm (antena en uso), audio -> valor - 50 dBFS
  SLX-D          : RSSI y audio  -> valor - 120
"""
import re
import socket
import time

from core import Device, to_float

TOKEN_RE = re.compile(r"\{[^}]*\}|\S+")
MSG_RE = re.compile(r"<\s*([^<>]*?)\s*>")

# modelo -> (familia, nº de canales, tipo)
MODELS = [
    (r"^AD4Q", ("ad", 4, "rx")),
    (r"^AD4D", ("ad", 2, "rx")),
    (r"^ADX5D", ("ad", 2, "rx")),
    (r"^ANX4", ("ad", 4, "rx")),
    (r"^ADTQ", ("adt", 4, "iem")),
    (r"^ADTD", ("adt", 2, "iem")),
    (r"^ULXD4Q", ("ulxd", 4, "rx")),
    (r"^ULXD4D", ("ulxd", 2, "rx")),
    (r"^ULXD4", ("ulxd", 1, "rx")),
    (r"^QLXD4", ("ulxd", 1, "rx")),
    (r"^SLXD4Q", ("slxd", 4, "rx")),
    (r"^SLXD4D", ("slxd", 2, "rx")),
    (r"^SLXD4", ("slxd", 1, "rx")),
    (r"^P10T", ("p10t", 2, "iem")),
    (r"PSM", ("p10t", 2, "iem")),
]

UNKNOWN_TX = ("", "UNKNOWN", "UNKN", "NONE", "TX_NONE")
ANTENNAS = "ABCD"


def classify(model):
    m = (model or "").upper().replace("-", "")
    for pat, info in MODELS:
        if re.search(pat, m):
            return info
    return ("unknown", 4, "rx")


def unbrace(v):
    v = v.strip()
    if v.startswith("{") and v.endswith("}"):
        v = v[1:-1]
    return v.strip()


class ShureDevice(Device):
    vendor = "shure"
    protocol = "cmdstr"
    default_port = 2202

    def __init__(self, cfg, store):
        Device.__init__(self, cfg, store)
        self.meter_ms = max(100, int(cfg.get("meter_ms", 250)))
        self.poll_s = float(cfg.get("poll_seconds", 5))
        self.family, self.nch, self.kind = classify(self.model)
        if cfg.get("channels"):
            self.nch = int(cfg["channels"])
        self.sock = None
        self.buf = ""
        self.fw = ""
        self.devid = ""
        self.tx_model = {}
        self.batt_real_pct = {}   # canal -> True si el TX da % real (baterías Shure SB9xx)

    # ---------------------------------------------------------------- red
    def send(self, cmd):
        self.sock.sendall(("< %s >\r\n" % cmd).encode("ascii", "replace"))

    def read_messages(self):
        try:
            data = self.sock.recv(65536)
        except socket.timeout:
            return []
        if not data:
            raise ConnectionError("el equipo cerró la conexión")
        self.buf += data.decode("latin-1")
        msgs = []
        while True:
            m = MSG_RE.search(self.buf)
            if not m:
                # Evita crecer sin límite con basura
                if len(self.buf) > 65536:
                    self.buf = self.buf[-4096:]
                break
            msgs.append(m.group(1))
            self.buf = self.buf[m.end():]
        return msgs

    def run(self):
        self.sock = socket.create_connection((self.host, self.port), timeout=5)
        self.sock.settimeout(0.5)
        self.buf = ""
        self.log.info("conectado a %s:%d", self.host, self.port)
        try:
            self._session()
        finally:
            try:
                for ch in range(1, self.nch + 1):
                    self.send("SET %d METER_RATE 00000" % ch)
            except Exception:
                pass
            try:
                self.sock.close()
            except Exception:
                pass

    def _session(self):
        for q in ("GET MODEL", "GET DEVICE_ID", "GET FW_VER", "GET RF_BAND"):
            self.send(q)
        # Esperamos el modelo (máx. 3 s) para saber familia y nº de canales
        t0 = time.time()
        got_model = False
        last_rx = time.time()
        while time.time() - t0 < 3 and not got_model:
            for msg in self.read_messages():
                last_rx = time.time()
                got_model |= self.handle(msg) == "MODEL"
        self.set_up(True)
        self.publish_device_info()

        rate = "%05d" % min(self.meter_ms, 65535)
        for ch in range(1, self.nch + 1):
            self.channel(ch, self.kind)
            self.send("GET %d ALL" % ch)
            self.send("SET %d METER_RATE %s" % (ch, rate))

        next_poll = time.time() + self.poll_s
        while not self.stop_event.is_set():
            for msg in self.read_messages():
                last_rx = time.time()
                self.handle(msg)
            now = time.time()
            if now >= next_poll:
                next_poll = now + self.poll_s
                for ch in range(1, self.nch + 1):
                    self.send("GET %d ALL" % ch)
            if now - last_rx > max(15, 3 * self.poll_s):
                raise ConnectionError("sin datos desde hace %ds" % (now - last_rx))

    # ----------------------------------------------------------- parsing
    def handle(self, msg):
        toks = TOKEN_RE.findall(msg)
        if not toks:
            return None
        kind = toks[0].upper()
        if kind in ("REP", "REPORT"):
            return self.on_rep(toks[1:])
        if kind == "SAMPLE":
            self.on_sample(toks[1:])
            return "SAMPLE"
        return None

    def publish_device_info(self):
        self.device_info(firmware=self.fw, device_id=self.devid, family=self.family)

    def on_rep(self, t):
        if not t:
            return None
        if re.match(r"^\d+$", t[0]) and len(t) >= 2:
            ch, key, vals = int(t[0]), t[1].upper(), t[2:]
        elif re.match(r"^\d+\.\d+$", t[0]):
            return None                          # propiedades de "slot" (no se usan)
        else:
            ch, key, vals = None, t[0].upper(), t[1:]
        val = unbrace(" ".join(vals)) if vals else ""

        if ch is None or ch == 0:
            if key == "MODEL":
                if not self.cfg.get("model"):
                    self.set_model(val)
                    fam, n, kind = classify(val)
                    self.family, self.kind = fam, kind
                    if not self.cfg.get("channels"):
                        self.nch = n
                self.publish_device_info()
                return "MODEL"
            if key == "DEVICE_ID":
                self.devid = val
                self.publish_device_info()
            elif key == "FW_VER":
                self.fw = val
                self.publish_device_info()
            elif ch == 0 and vals:
                for c in range(1, self.nch + 1):
                    self.on_channel_prop(c, key, val, vals)
            return key
        self.on_channel_prop(ch, key, val, vals)
        return key

    def on_channel_prop(self, n, key, val, vals):
        ch = self.channel(n, self.kind)
        num = to_float(val)
        V = val.upper()

        if key == "CHAN_NAME":
            ch.set_name(val)
        elif key in ("FREQUENCY",):
            if val.isdigit():
                ch.set("wireless_frequency_hz", int(val) * 1000)
        elif key == "AUDIO_MUTE":
            ch.set("wireless_audio_muted", 1 if V == "ON" else 0)
        elif key == "ENCRYPTION_STATUS":
            ch.set("wireless_encryption_error", 1 if V == "ERROR" else 0)
        elif key == "ENCRYPTION_WARNING":
            ch.set("wireless_encryption_error", 1 if V == "ON" else 0)
        elif key in ("INTERFERENCE_STATUS", "RF_INT_DET"):
            ch.set("wireless_interference", 0 if V in ("NONE", "OK", "") else 1)
        elif key == "UNREGISTERED_TX_STATUS":
            ch.warnings(["UnregisteredTx"] if V == "ERROR" else [])
        elif key in ("TX_MODEL", "TX_TYPE"):
            present = V not in UNKNOWN_TX
            ch.set("wireless_tx_present", 1 if present else 0)
            if present:
                self.tx_model[n] = val
            else:
                self.tx_model.pop(n, None)
                self.batt_real_pct.pop(n, None)
                for m in ("wireless_tx_battery_percent", "wireless_tx_battery_minutes",
                          "wireless_tx_battery_bars", "wireless_tx_muted",
                          "wireless_tx_battery_info"):
                    self.store.clear(m, {"device": self.name, "channel": str(n)})
            self.store.clear("wireless_channel_info", {"device": self.name, "channel": str(n)})
            ch.set("wireless_channel_info", 1, tx_model=val if present else "")
        elif key in ("TX_BATT_BARS", "BATT_BARS"):
            lab = {"device": self.name, "channel": str(n)}
            if num is not None and 0 <= num <= 5:
                ch.set("wireless_tx_battery_bars", num)
                # Pilas AA (ALKA/NIMH/LITH) no dan % ni minutos: estimamos el % con las barras
                if not self.batt_real_pct.get(n):
                    ch.set("wireless_tx_battery_percent", num * 20)
            else:
                self.store.clear("wireless_tx_battery_bars", lab)
                if not self.batt_real_pct.get(n):
                    self.store.clear("wireless_tx_battery_percent", lab)
        elif key in ("TX_BATT_MINS", "BATT_RUN_TIME"):
            if num is not None and 0 <= num <= 65532:
                ch.set("wireless_tx_battery_minutes", num)
            else:
                self.store.clear("wireless_tx_battery_minutes", {"device": self.name, "channel": str(n)})
        elif key == "TX_BATT_TYPE":
            self.store.clear("wireless_tx_battery_info", {"device": self.name, "channel": str(n)})
            if V not in ("UNKN", "UNKNOWN", ""):
                ch.set("wireless_tx_battery_info", 1, type=val)
        elif key in ("TX_BATT_CHARGE_PERCENT", "BATT_CHARGE"):
            if num is not None and 0 <= num <= 100:
                self.batt_real_pct[n] = True
                ch.set("wireless_tx_battery_percent", num)
            else:
                self.batt_real_pct[n] = False   # se queda la estimación por barras
        elif key in ("TX_BATT_HEALTH_PERCENT", "BATT_HEALTH"):
            if num is not None and 0 <= num <= 100:
                ch.set("wireless_tx_battery_health_percent", num)
        elif key in ("TX_BATT_TEMP_C", "BATT_TEMP_C"):
            if num is not None and 0 <= num < 255:
                ch.set("wireless_tx_battery_temperature_celsius", num - 40)
        elif key in ("TX_MUTE_MODE_STATUS",):
            if V in ("ON", "MUTE"):
                ch.set("wireless_tx_muted", 1 if V == "MUTE" else 0)
        elif key in ("TX_MUTE_STATUS",):
            if V in ("ON", "OFF"):
                ch.set("wireless_tx_muted", 1 if V == "ON" else 0)
        elif key in ("TX_POWER_LEVEL", "RF_TX_LVL", "SLOT_RF_POWER"):
            if num is not None and 0 < num < 255:
                ch.set("wireless_tx_rf_power_mw", num)
        elif key == "RF_MUTE":
            ch.set("wireless_rf_muted", 1 if V in ("1", "ON", "MUTE") else 0)
        elif key == "SLOT_RF_OUTPUT":
            ch.set("wireless_rf_muted", 1 if V == "RF_MUTE" else 0)
        # --- medidores pedidos con GET (además de SAMPLE)
        elif key in ("RSSI",) and len(vals) >= 2:
            # < REP 1 RSSI 1 099 >  (antena, valor)
            ant = ANTENNAS[int(vals[0]) - 1] if vals[0].isdigit() and 0 < int(vals[0]) <= 4 else vals[0]
            v = to_float(vals[-1])
            if v is not None:
                ch.set("wireless_rf_level_dbm", v - 120, antenna=ant)
        elif key == "RX_RF_LVL":
            if num is not None:
                ch.set("wireless_rf_level_dbm", num - 128, antenna="in_use")
        elif key == "AUDIO_LVL":
            if num is not None:
                ch.set("wireless_audio_level_dbfs", num - 50, type="rms")
        elif key in ("AUDIO_LEVEL_PEAK",):
            if num is not None:
                ch.set("wireless_audio_level_dbfs", num - 120, type="peak")
        elif key in ("AUDIO_LEVEL_RMS",):
            if num is not None:
                ch.set("wireless_audio_level_dbfs", num - 120, type="rms")
        elif key in ("CHAN_QUALITY", "CHANNEL_QUALITY"):
            if num is not None and num <= 5:
                ch.set("wireless_link_quality_ratio", num / 5.0)
        elif key == "RF_ANTENNA":
            self._antenna_flags(ch, V)
        elif key in ("METER_RATE", "FLASH", "GROUP_CHANNEL", "GROUP_CHAN"):
            pass
        else:
            # Todo lo demás numérico queda como diagnóstico
            if num is not None and len(vals) == 1:
                self.raw(key, num, n)

    def _antenna_flags(self, ch, status):
        # AX = A activa, XB = B activa, AB = ambas, XX = ninguna
        if len(status) == 2 and set(status) <= set("ABX"):
            ch.set("wireless_antenna_active", 1 if status[0] == "A" else 0, antenna="A")
            ch.set("wireless_antenna_active", 1 if status[1] == "B" else 0, antenna="B")
            ch.set("wireless_squelch_open", 0 if status == "XX" else 1)

    def on_sample(self, t):
        # t = [canal, "ALL", campos...]
        if len(t) < 3 or not t[0].isdigit():
            return
        ch = self.channel(int(t[0]), self.kind)
        f = t[2:] if t[1].upper() == "ALL" else t[1:]
        fam = self.family
        if fam not in ("ad", "ulxd", "slxd"):
            if f and re.match(r"^[ABX]{2}$", f[0]):
                fam = "ulxd"
            elif len(f) == 3:
                fam = "slxd"
            elif len(f) >= 7:
                fam = "ad"
            else:
                for i, v in enumerate(f):
                    self.raw("SAMPLE_%d" % i, v, ch.number)
                return
        try:
            if fam == "ad":
                self._sample_ad(ch, f)
            elif fam == "ulxd":
                self._antenna_flags(ch, f[0])
                rf, au = to_float(f[1]), to_float(f[2])
                if rf is not None:
                    ch.set("wireless_rf_level_dbm", rf - 128, antenna="in_use")
                if au is not None:
                    ch.set("wireless_audio_level_dbfs", au - 50, type="rms")
            elif fam == "slxd":
                pk, rms, rssi = to_float(f[0]), to_float(f[1]), to_float(f[2])
                if pk is not None:
                    ch.set("wireless_audio_level_dbfs", pk - 120, type="peak")
                if rms is not None:
                    ch.set("wireless_audio_level_dbfs", rms - 120, type="rms")
                if rssi is not None:
                    ch.set("wireless_rf_level_dbm", rssi - 120, antenna="A")
        except (IndexError, ValueError) as e:
            self.log.debug("SAMPLE raro %s: %s", t, e)

    def _sample_ad(self, ch, f):
        # qual audBitmap audPeak audRms  rfAntStats (bitmap rssi)*  [rfAntStats2 (bitmap rssi)*]
        qual, _bitmap, pk, rms = (to_float(x) for x in f[:4])
        if qual is not None and qual <= 5:
            ch.set("wireless_link_quality_ratio", qual / 5.0)
        if pk is not None:
            ch.set("wireless_audio_level_dbfs", pk - 120, type="peak")
        if rms is not None:
            ch.set("wireless_audio_level_dbfs", rms - 120, type="rms")
        rest = list(f[4:])
        group = 0
        any_on = False
        while rest:
            stats = rest.pop(0).upper()
            if not re.match(r"^[XRB]+$", stats):
                break
            group += 1
            suffix = "" if group == 1 else str(group)
            for i, led in enumerate(stats):
                if len(rest) < 2:
                    break
                rest.pop(0)                      # bitmap de LEDs
                rssi = to_float(rest.pop(0))
                ant = ANTENNAS[i] + suffix
                ch.set("wireless_antenna_active", 1 if led == "B" else 0, antenna=ant)
                any_on |= led != "X"
                if rssi is not None:
                    ch.set("wireless_rf_level_dbm", rssi - 120, antenna=ant)
        if group:
            ch.set("wireless_squelch_open", 1 if any_on else 0)
