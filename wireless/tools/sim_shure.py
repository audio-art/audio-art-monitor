#!/usr/bin/env python3
"""
Simulador de receptor Shure (command strings TCP). Solo para pruebas.

    python3 sim_shure.py --model AD4Q --port 2202
    python3 sim_shure.py --model ULXD4D --port 2203
    python3 sim_shure.py --model SLXD4D --port 2204

El canal 3 del AD4Q no tiene transmisor (para probar "TX ausente").
"""
import argparse
import math
import random
import socketserver
import threading
import time

ARGS = None


def nch(model):
    return 4 if model.endswith("Q") else (2 if model.endswith("D") else 1)


class Handler(socketserver.BaseRequestHandler):
    def setup(self):
        self.rate = {}
        self.lock = threading.Lock()
        self.alive = True
        self.t0 = time.time()
        self.batt = {c: 300 - c * 60 for c in range(1, 5)}
        threading.Thread(target=self.meter_loop, daemon=True).start()

    def send(self, s):
        with self.lock:
            self.request.sendall(("< %s >" % s).encode())

    def ch_props(self, c):
        m = ARGS.model
        name = "{%-31s}" % ("VOZ%d" % c) if m.startswith("AD") or m.startswith("SLXD") else "{%-8s}" % ("VOZ%d" % c)
        has_tx = not (m.startswith("AD4Q") and c == 3)
        out = ["REP %d CHAN_NAME %s" % (c, name),
               "REP %d FREQUENCY %s" % (c, ("%07d" if not m.startswith("ULXD") else "%06d") % (578000 + c * 350)),
               "REP %d AUDIO_MUTE OFF" % c]
        if m.startswith("AD"):
            out += ["REP %d TX_MODEL %s" % (c, "ADX2" if has_tx else "UNKNOWN"),
                    "REP %d TX_BATT_BARS %03d" % (c, 4 if has_tx else 255),
                    "REP %d TX_BATT_MINS %05d" % (c, self.batt[c] if has_tx else 65535),
                    "REP %d TX_BATT_CHARGE_PERCENT %03d" % (c, 80 - c * 10 if has_tx else 255),
                    "REP %d TX_BATT_TEMP_C %03d" % (c, 68 if has_tx else 255),
                    "REP %d TX_MUTE_MODE_STATUS %s" % (c, "ON" if has_tx else "UNKNOWN"),
                    "REP %d TX_POWER_LEVEL %03d" % (c, 10 if has_tx else 255),
                    "REP %d ENCRYPTION_STATUS OK" % c,
                    "REP %d INTERFERENCE_STATUS %s" % (c, "DETECTED" if c == 4 else "NONE"),
                    "REP %d UNREGISTERED_TX_STATUS OK" % c]
        elif m.startswith("ULXD") or m.startswith("QLXD"):
            out += ["REP %d TX_TYPE ULXD2" % c, "REP %d BATT_BARS 003" % c,
                    "REP %d BATT_RUN_TIME %05d" % (c, self.batt[c]), "REP %d ENCRYPTION_WARNING OFF" % c,
                    "REP %d RF_INT_DET NONE" % c, "REP %d TX_RF_PWR NORMAL" % c]
        else:
            out += ["REP %d TX_MODEL SLXD2" % c, "REP %d TX_BATT_BARS 005" % c,
                    "REP %d TX_BATT_MINS %05d" % (c, self.batt[c])]
        return out

    def handle(self):
        buf = ""
        while True:
            data = self.request.recv(4096)
            if not data:
                self.alive = False
                return
            buf += data.decode()
            while "<" in buf and ">" in buf:
                s, e = buf.index("<"), buf.index(">")
                cmd = buf[s + 1:e].split()
                buf = buf[e + 1:]
                self.cmd(cmd)

    def cmd(self, c):
        if not c:
            return
        if c[0] == "GET":
            if c[1] == "MODEL":
                self.send("REP MODEL {%-32s}" % ARGS.model)
            elif c[1] == "DEVICE_ID":
                self.send("REP DEVICE_ID {%-31s}" % ("SIM-" + ARGS.model))
            elif c[1] == "FW_VER":
                self.send("REP FW_VER {%-24s}" % "1.4.15")
            elif c[1] == "RF_BAND":
                self.send("REP RF_BAND {G56}")
            elif len(c) >= 3 and c[2] == "ALL":
                chs = range(1, nch(ARGS.model) + 1) if c[1] == "0" else [int(c[1])]
                for ch in chs:
                    for line in self.ch_props(ch):
                        self.send(line)
            else:
                self.send("REP ERR")
        elif c[0] == "SET" and len(c) >= 4 and c[2] == "METER_RATE":
            self.rate[int(c[1])] = int(c[3])
            self.send("REP %s METER_RATE %s" % (c[1], c[3]))

    def meter_loop(self):
        last = {}
        while self.alive:
            time.sleep(0.05)
            now = time.time()
            for ch, r in list(self.rate.items()):
                if r <= 0 or now - last.get(ch, 0) < r / 1000.0:
                    continue
                last[ch] = now
                ph = now - self.t0
                rfa = int(120 - 60 + 8 * math.sin(ph / 3 + ch) + random.uniform(-2, 2))
                rfb = int(120 - 66 + 8 * math.cos(ph / 4 + ch) + random.uniform(-2, 2))
                aud = int(120 - 30 + 15 * math.sin(ph * 2 + ch) + random.uniform(-3, 3))
                m = ARGS.model
                try:
                    if m.startswith("AD"):
                        has_tx = not (m.startswith("AD4Q") and ch == 3)
                        if not has_tx:
                            self.send("SAMPLE %d ALL 255 000 000 000 XX 00 000 00 000" % ch)
                        else:
                            q = 5 if ch != 4 else random.choice([2, 3])
                            st = "BX" if rfa > rfb else "XB"
                            self.send("SAMPLE %d ALL %03d 031 %03d %03d %s 31 %03d 31 %03d" %
                                      (ch, q, aud + 6, aud, st, rfa, rfb))
                    elif m.startswith("ULXD") or m.startswith("QLXD"):
                        self.send("SAMPLE %d ALL %s %03d %03d" % (ch, "AX" if rfa > rfb else "XB",
                                                                 rfa - 120 + 128, aud - 120 + 50))
                    else:
                        self.send("SAMPLE %d ALL %03d %03d %03d" % (ch, aud + 6, aud, rfa))
                except OSError:
                    self.alive = False
                    return


def main():
    global ARGS
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="AD4Q")
    ap.add_argument("--port", type=int, default=2202)
    ap.add_argument("--bind", default="127.0.0.1")
    ARGS = ap.parse_args()
    socketserver.ThreadingTCPServer.allow_reuse_address = True
    srv = socketserver.ThreadingTCPServer((ARGS.bind, ARGS.port), Handler)
    srv.daemon_threads = True
    print("Simulador Shure %s en %s:%d" % (ARGS.model, ARGS.bind, ARGS.port))
    srv.serve_forever()


if __name__ == "__main__":
    main()
