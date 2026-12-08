"""
Driver Sennheiser ew G4 - "Media Control Protocol" (texto ASCII sobre UDP 53212).

  EM 300-500 G4  (receptor)
  SR IEM G4      (transmisor de in-ear, estéreo)

Se pide un "Push": el equipo envía cada X ms un bloque de valores:
  EM: RF1/RF2 (min, max %, antena activa) · RF · AF (pico %, hold, bits de mute)
      Bat (0/30/70/100/?) · Msg (avisos) · States · Config
  SR: AF (picos L/R %) · States · Msg · Config
Nivel RF: 0 % = 0 dBµV, 100 % = 40 dBµV  ->  dBm = dBµV - 107 (50 ohm)

Nota: el EM 100 G4 no tiene red. Las series 2000 y ew G3 usan un protocolo
parecido (documento aparte); puede que funcionen, pero no está probado.
"""
import socket
import time

from core import Device, to_float, dbuv_to_dbm


class G4Device(Device):
    vendor = "sennheiser"
    protocol = "g4"
    default_port = 53212

    def __init__(self, cfg, store):
        Device.__init__(self, cfg, store)
        self.cycle_ms = max(100, int(round(int(cfg.get("meter_ms", 300)) / 100.0)) * 100)
        self.kind = cfg.get("kind", "")       # "rx" o "iem"; si no, se detecta
        self.sock = None
        self.last_rx = 0
        self.af_sr = []

    def send(self, s):
        self.sock.send((s + "\r").encode("ascii"))

    def run(self):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.connect((self.host, self.port))
        self.sock.settimeout(0.5)
        self.last_rx = 0
        try:
            self._session()
        finally:
            try:
                self.send("Push 0 0 0")
            except Exception:
                pass
            self.sock.close()

    def _session(self):
        for q in ("Mode", "Name", "Frequency", "Mute", "FirmwareRevision"):
            self.send(q)
        next_push = 0
        next_get = time.time() + 5
        t0 = time.time()
        while not self.stop_event.is_set():
            now = time.time()
            if now >= next_push:
                # timeout 10 s, ciclo cada cycle_ms, config al cambiar (1) + avisos (2)
                self.send("Push 10 %d 3" % self.cycle_ms)
                next_push = now + 5
            if now >= next_get:
                for q in ("Name", "Frequency", "Mute"):
                    self.send(q)
                next_get = now + 10
            try:
                data = self.sock.recv(65535)
            except socket.timeout:
                data = b""
            except ConnectionRefusedError:
                raise ConnectionError("UDP %d rechazado" % self.port)
            if data:
                self.last_rx = time.time()
                if not self.connected:
                    self.set_up(True)
                    self.log.info("G4 respondiendo en %s:%d", self.host, self.port)
                for line in data.decode("latin-1").replace("\n", "\r").split("\r"):
                    if line.strip():
                        try:
                            self.on_line(line.strip())
                        except Exception as e:
                            self.log.debug("línea rara %r: %s", line, e)
            ref = self.last_rx or t0
            if time.time() - ref > 15:
                raise ConnectionError("sin respuesta del G4 en %s:%d" % (self.host, self.port))

    def ch(self):
        if not self.kind:
            return None
        return self.channel(1, self.kind)

    def on_line(self, line):
        parts = line.split()
        key = parts[0].rstrip(":")
        args = parts[1:]
        K = key.upper()

        if key[0].isdigit():                       # error "1000: Invalid command [ Mode ]"
            if "[ Mode" in line and not self.kind:
                self.kind = "rx"                   # el EM no entiende "Mode" -> receptor
                self.set_model(self.cfg.get("model") or "EM 300-500 G4")
            return
        if K == "MODE" and not self.kind:
            self.kind = "iem"
            self.set_model(self.cfg.get("model") or "SR IEM G4")
            return
        if K in ("RF1", "RF2", "RF", "BAT", "SQUELCH") and not self.kind:
            self.kind = "rx"
            self.set_model(self.cfg.get("model") or "EM 300-500 G4")
        ch = self.ch()
        if ch is None:
            return

        if K == "NAME":
            ch.set_name(" ".join(args))
        elif K == "FREQUENCY" and args:
            f = to_float(args[0])
            if f:
                ch.set("wireless_frequency_hz", f * 1000)
        elif K == "FIRMWAREREVISION" and args:
            self.device_info(firmware=args[0], family="ew-g4")
        elif K == "MUTE" and args:
            # EM: mute de audio del receptor · SR: RF mute (portadora apagada)
            if self.kind == "iem":
                ch.set("wireless_rf_muted", 1 if args[0] == "1" else 0)
            else:
                ch.set("wireless_audio_muted", 1 if args[0] == "1" else 0)
        elif K in ("RF1", "RF2") and len(args) >= 3:
            ant = "A" if K == "RF1" else "B"
            mx = to_float(args[1])
            if mx is not None:
                ch.set("wireless_rf_level_dbm", dbuv_to_dbm(mx * 0.4), antenna=ant)
            ch.set("wireless_antenna_active", 1 if args[2] == "1" else 0, antenna=ant)
        elif K == "RF" and len(args) >= 3:
            ch.set("wireless_squelch_open", 1 if args[2] == "1" else 0)     # pilot
        elif K == "AF" and self.kind == "rx" and len(args) >= 3:
            pk = to_float(args[0])
            if pk is not None:
                ch.set("wireless_audio_level_percent", pk, type="peak")
            bits = int(to_float(args[2], 0))
            ch.set("wireless_tx_muted", 1 if bits & 2 else 0)
            ch.set("wireless_audio_muted", 1 if bits & 8 else 0)
        elif K == "AF" and self.kind == "iem" and len(args) >= 2:
            for side, v in zip(("L", "R"), args[:2]):
                v = to_float(v)
                if v is not None:
                    ch.set("wireless_audio_level_percent", v, type="peak", side=side)
        elif K == "BAT" and args:
            v = to_float(args[0])
            if v is None:                          # "?" -> sin señal de batería (sin TX)
                ch.set("wireless_tx_present", 0)
                self.store.clear("wireless_tx_battery_percent", {"device": self.name})
            else:
                ch.set("wireless_tx_present", 1)
                ch.set("wireless_tx_battery_percent", v)
        elif K == "MSG":
            ch.warnings([a for a in args if a.upper() != "OK"])
        elif K in ("STATES", "CONFIG"):
            pass
        else:
            if len(args) == 1:
                self.raw(key, args[0], 1)
