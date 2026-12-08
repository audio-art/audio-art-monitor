#!/usr/bin/env python3
"""
Comprueba qué rutas SSC v2 responde un EW-DX con firmware >= 4 (HTTPS).
No cambia nada (solo GET).

    python3 tools/ssc2_probe.py 10.17.197.61 MI_PASSWORD

Mándame la salida si alguna ruta "por defecto" da 404.
"""
import base64
import http.client
import json
import ssl
import sys

CANDIDATES = [
    "/api/ssc/version", "/api/device/identity", "/api/device/site", "/api/device/state",
    "/api/rf", "/api/rf/encryption", "/api/rf/transmission", "/api/rf/channels/0",
    "/api/channel/0", "/api/channel/0/warnings", "/api/channel/0/signalStrengthIndicator",
    "/api/channel/0/signalQualityIndicator", "/api/channel/0/diversityIndicator", "/api/channel/0/level",
    "/api/channels/0", "/api/audio/channels/0", "/api/rx/0",
    "/api/transmitters/0", "/api/transmitters/0/battery", "/api/transmitters/0/warnings",
    "/api/mates/0", "/api/interfaces/network",
]


def main():
    if len(sys.argv) < 3:
        print(__doc__)
        sys.exit(1)
    host, pw = sys.argv[1], sys.argv[2]
    port = int(sys.argv[3]) if len(sys.argv) > 3 else 443
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    auth = "Basic " + base64.b64encode(("api:%s" % pw).encode()).decode()
    for p in CANDIDATES:
        try:
            c = http.client.HTTPSConnection(host, port, timeout=5, context=ctx)
            c.request("GET", p, headers={"Authorization": auth, "Accept": "application/json"})
            r = c.getresponse()
            body = r.read().decode("utf-8", "replace")
            try:
                body = json.dumps(json.loads(body), ensure_ascii=False)
            except ValueError:
                pass
            print("%3d  %-45s %s" % (r.status, p, body[:150]))
            c.close()
        except Exception as e:
            print("ERR  %-45s %s" % (p, e))


if __name__ == "__main__":
    main()
