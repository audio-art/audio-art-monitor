#!/usr/bin/env python3
"""
Wireless Monitor - exportador Prometheus para sistemas inalámbricos.

  Shure      : Axient Digital (AD4D/AD4Q), ULX-D, QLX-D, SLX-D, PSM1000 (P10T),
               Axient Digital PSM (ADTD/ADTQ)            -> command strings TCP 2202
  Sennheiser : EW-DX (firmware < 4)  y Digital 6000       -> SSC v1 (UDP)
               EW-DX "S" (firmware >= 4)                  -> SSC v2 (HTTPS)
               EM 300-500 G4 y SR IEM G4                  -> media control UDP 53212
  Wisycom    : MRK980, MTK952, MTK982 ...                 -> Ember+

Uso:
    python3 wireless_exporter.py -c config.json
    curl http://localhost:9878/metrics

Solo usa la biblioteca estándar de Python 3.8+. Solo LEE de los equipos:
nunca cambia frecuencias, ganancias ni mutes.
"""
import argparse
import json
import logging
import os
import signal
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from core import Store                                  # noqa: E402
from drivers import build_device                        # noqa: E402
from passwords import Keyring                           # noqa: E402

KEYRING = None          # llavero de contraseñas (EW-DX SSC v2), se abre en main()

VERSION = "1.1.0"


def make_handler(store, devices):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path.startswith("/metrics"):
                body = store.render().encode()
                ctype = "text/plain; version=0.0.4; charset=utf-8"
            elif self.path.startswith("/status"):
                body = json.dumps({
                    "version": VERSION,
                    "devices": [{"name": d.name, "vendor": d.vendor, "host": d.host,
                                 "port": d.port, "model": d.model, "connected": d.connected,
                                 "protocol": d.protocol, "serial": getattr(d, "key", None),
                                 "needs_password": bool(getattr(d, "needs_password", False)),
                                 "channels": sorted(d.channels)} for d in devices],
                    "series": store.snapshot(),
                }, indent=1, default=str).encode()
                ctype = "application/json"
            else:
                rows = "".join(
                    "<tr><td>%s</td><td>%s</td><td>%s:%s</td><td>%s</td><td>%s</td></tr>" % (
                        d.name, d.vendor, d.host, d.port, d.model or "?",
                        "&#9989; conectado" if d.connected else "&#10060; sin conexión")
                    for d in devices)
                body = ("<html><head><meta charset='utf-8'><title>Wireless Monitor</title></head>"
                        "<body style='font-family:sans-serif'><h2>Wireless Monitor %s</h2>"
                        "<table border=1 cellpadding=4><tr><th>Equipo</th><th>Marca</th><th>IP</th>"
                        "<th>Modelo</th><th>Estado</th></tr>%s</table>"
                        "<p><a href='/metrics'>/metrics</a> · <a href='/status'>/status</a></p>"
                        "</body></html>" % (VERSION, rows)).encode()
                ctype = "text/html; charset=utf-8"
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass
    return Handler


def auto_discovery(cfg, store, devices):
    """
    Modo automático: busca equipos al arrancar, cada vez que cambian las redes del
    Mac (otro evento, otra subred, otro adaptador) y cada 'discovery_interval' s.
    Los equipos descubiertos que llevan 'discovery_forget_minutes' sin responder se
    retiran (los de config.json nunca se retiran).
    """
    from discovery import discover, local_networks
    log = logging.getLogger("discovery")
    interval = float(cfg.get("discovery_interval", 120))
    forget = float(cfg.get("discovery_forget_minutes", 10)) * 60
    wifi = bool(cfg.get("discovery_include_wifi"))
    nets_now = lambda: sorted(str(n) for _, n in local_networks(wifi))
    last_nets, next_scan = None, 0
    time.sleep(3)
    while True:
        try:
            nets = nets_now()
            if nets != last_nets:
                if last_nets is not None:
                    log.info("las redes del ordenador han cambiado: %s -> %s", last_nets, nets)
                last_nets, next_scan = nets, 0
            if time.time() >= next_scan and (nets or cfg.get("discovery_subnets")):
                next_scan = time.time() + interval
                scan(cfg, store, devices, discover, log)
            # retirar equipos descubiertos que ya no están
            for d in list(devices):
                if d.discovered and not d.connected and time.time() - d.last_seen > forget:
                    log.info("retiro %s (%s): sin respuesta desde hace %d min", d.name, d.host, forget // 60)
                    d.stop()
                    devices.remove(d)
                    store.clear(match={"device": d.name})
        except Exception as e:
            log.warning("descubrimiento: %s", e)
        time.sleep(10)


def scan(cfg, store, devices, discover, log):
    wifi = bool(cfg.get("discovery_include_wifi"))
    have = {(d.vendor, d.protocol, d.host, d.port) for d in devices}
    names = {d.name for d in devices}
    for dcfg in discover(cfg.get("discovery_subnets") or None, listen=4, quiet=True, include_wifi=wifi):
        if dcfg.get("enabled", True) is False:
            continue
        if dcfg.get("protocol") == "ssc2":
            # EW-DX firmware >= 4: el driver prueba las contraseñas recordadas y, si ninguna
            # vale, se queda "pendiente de contraseña" hasta que la escribas en la app.
            dcfg["password"] = cfg.get("ssc2_password", "")
            dcfg["_keyring"] = KEYRING
        dcfg["_discovered"] = True
        try:
            dev = build_device(dcfg, store)
        except Exception as e:
            log.warning("no puedo crear %s: %s", dcfg, e)
            continue
        if (dev.vendor, dev.protocol, dev.host, dev.port) in have:
            continue
        base, i = dev.name, 2
        while dev.name in names:
            dev.name, i = "%s-%d" % (base, i), i + 1
        names.add(dev.name)
        devices.append(dev)
        dev.start()
        log.info("NUEVO equipo: %s %s %s:%s", dev.vendor, dev.name, dev.host, dev.port)


def main():
    ap = argparse.ArgumentParser(description="Wireless Monitor (Shure / Sennheiser / Wisycom)")
    ap.add_argument("-c", "--config", default=os.environ.get("WIRELESS_CONFIG", "config.json"))
    ap.add_argument("--port", type=int, default=None, help="puerto HTTP de /metrics (def. 9878)")
    ap.add_argument("--log", default=os.environ.get("LOG_LEVEL", "INFO"))
    ap.add_argument("--passwords", default=None,
                    help="llavero de contraseñas (def. wireless-passwords.json junto al config)")
    args = ap.parse_args()

    logging.basicConfig(level=getattr(logging, args.log.upper(), logging.INFO),
                        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    log = logging.getLogger("wireless")

    if os.path.exists(args.config):
        with open(args.config) as f:
            cfg = json.load(f)
    else:
        log.info("sin %s: modo automático (busco los equipos en todas las redes del ordenador)", args.config)
        cfg = {"auto_discovery": True, "devices": []}
    # Un config solo con ajustes (p.ej. "ssc2_password") no debe apagar el descubrimiento
    cfg.setdefault("auto_discovery", not cfg.get("devices"))
    global KEYRING
    KEYRING = Keyring(args.passwords or os.path.join(os.path.dirname(os.path.abspath(args.config)),
                                                     "wireless-passwords.json"))

    store = Store(stale_seconds=float(cfg.get("stale_seconds", 15)))
    devices = []
    for dcfg in cfg.get("devices", []):
        if dcfg.get("enabled", True) is False:
            continue
        dcfg.setdefault("_keyring", KEYRING)
        try:
            dev = build_device(dcfg, store)
        except Exception as e:
            log.error("equipo %s ignorado: %s", dcfg.get("name") or dcfg.get("host"), e)
            continue
        devices.append(dev)
        log.info("equipo %-16s %-10s %s:%s", dev.name, dev.vendor + "/" + dev.protocol, dev.host, dev.port)

    for d in devices:
        d.start()

    if cfg.get("auto_discovery"):
        threading.Thread(target=auto_discovery, args=(cfg, store, devices), daemon=True).start()

    port = args.port or int(os.environ.get("METRICS_PORT", cfg.get("listen_port", 9878)))
    httpd = ThreadingHTTPServer(("0.0.0.0", port), make_handler(store, devices))
    log.info("Wireless Monitor %s escuchando en http://0.0.0.0:%d/metrics (%d equipos en config%s)",
             VERSION, port, len(devices), ", descubrimiento automático ACTIVADO" if cfg.get("auto_discovery") else "")

    def shutdown(*_):
        for d in devices:
            d.stop()
        threading.Thread(target=httpd.shutdown, daemon=True).start()
    signal.signal(signal.SIGTERM, shutdown)
    signal.signal(signal.SIGINT, shutdown)
    httpd.serve_forever()


if __name__ == "__main__":
    main()
