#!/usr/bin/env python3
"""
Simulador Sennheiser SSC v2 (REST + SSE) en HTTP plano. Solo para pruebas.
    python3 sim_sennheiser_ssc2.py --port 8443
En config.json usa "scheme": "http" para apuntar a este simulador.
"""
import argparse
import base64
import json
import math
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

T0 = time.time()
SUBS = {}          # uuid -> set(paths)


def state():
    t = time.time() - T0
    s = {"/api/ssc/version": {"protocol": "2.0", "schema": "1.5"},
         "/api/device/identity": {"product": "EWDX4CHDS", "serial": "983456987", "vendor": "Sennheiser"},
         "/api/rf/encryption": {"enabled": True}}
    for i in range(4):
        has = i != 1
        s["/api/channel/%d" % i] = {"name": "CH%d" % (i + 1), "mute": False,
                                    "mates": ["TX%d" % (i + 1)] if has else [], "gain": 3}
        s["/api/channel/%d/warnings" % i] = ["LowSignal"] if not has else []
        s["/api/channel/%d/signalStrengthIndicator" % i] = {"value": round(-60 + 7 * math.sin(t / 2 + i), 1) if has else -107}
        s["/api/channel/%d/signalQualityIndicator" % i] = {"value": int(80 + 15 * math.sin(t / 4 + i)) if has else 0}
        s["/api/channel/%d/diversityIndicator" % i] = {"value": (1 if math.sin(t + i) > 0 else 2) if has else 0}
        s["/api/channel/%d/level" % i] = {"value": round(-28 + 10 * math.sin(t * 2 + i), 1) if has else -138.5}
        s["/api/rf/channels/%d" % i] = {"frequency": 606200 + 400 * i}
        if has:
            s["/api/transmitters/%d" % i] = {"type": "EW_D_SKM_S", "name": "TX%d" % (i + 1), "mute": i == 3}
            s["/api/transmitters/%d/battery" % i] = {"type": "Battery", "lifetime": 200 - 30 * i, "gauge": 90 - 20 * i}
            s["/api/transmitters/%d/warnings" % i] = ["LowBattery"] if i == 3 else []
    return s


PASSWORD = "secret"


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def reply(self, code, obj=None):
        body = b"" if obj is None else json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        # Como un EW-DX real (firmware 4): versión e identidad no piden contraseña
        if self.path not in ("/api/ssc/version", "/api/device/identity") and \
                self.headers.get("Authorization") != "Basic " + base64.b64encode(("api:" + PASSWORD).encode()).decode():
            return self.reply(401)
        if self.path == "/api/ssc/state/subscriptions":
            return self.sse()
        s = state()
        if self.path in s:
            return self.reply(200, s[self.path])
        self.reply(404)

    def do_PUT(self):
        n = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(n) or b"[]")
        parts = self.path.split("/")
        if len(parts) >= 6 and parts[5] in SUBS:
            SUBS[parts[5]].update(body)
            return self.reply(200)
        self.reply(404)

    def sse(self):
        sid = str(uuid.uuid4())
        SUBS[sid] = set()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Location", "/api/ssc/state/subscriptions/" + sid)
        self.end_headers()
        try:
            self.wfile.write(("event: open\ndata: %s\n\n" % json.dumps(
                {"path": "/api/ssc/state/subscriptions/" + sid, "sessionUUID": sid})).encode())
            self.wfile.flush()
            while True:
                time.sleep(0.25)
                s = state()
                upd = {p: s[p] for p in SUBS[sid] if p in s}
                if upd:
                    self.wfile.write(("data: %s\n\n" % json.dumps(upd)).encode())
                    self.wfile.flush()
        except OSError:
            SUBS.pop(sid, None)

    def log_message(self, *a):
        pass


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8443)
    ap.add_argument("--bind", default="127.0.0.1")
    ap.add_argument("--password", default="secret")
    a = ap.parse_args()
    global PASSWORD
    PASSWORD = a.password
    srv = ThreadingHTTPServer((a.bind, a.port), H)
    srv.daemon_threads = True
    print("Simulador Sennheiser SSC v2 (HTTP) en %s:%d  usuario api / contraseña %s" % (a.bind, a.port, a.password))
    srv.serve_forever()


if __name__ == "__main__":
    main()
