#!/usr/bin/env python3
"""
Simulador Sennheiser SSC v1 (UDP/JSON). Solo para pruebas.

    python3 sim_sennheiser_ssc.py --model EWDX4CHD --port 45
    python3 sim_sennheiser_ssc.py --model EM6000   --port 6970

En el EW-DX el canal 2 no tiene transmisor (responde error 424).
"""
import argparse
import json
import math
import random
import socket
import time


def state_ewdx(n, t):
    s = {"device": {"identity": {"product": "EWDX EM 4 DANTE", "version": "3.0.1", "serial": "SIM123"},
                    "name": "EWDX-SIM", "encryption": True}, "m": {}, "mates": {}}
    for c in range(1, n + 1):
        s["rx%d" % c] = {"name": "MIC%d" % c, "frequency": 606200 + 400 * c, "mute": False,
                         "warnings": ["LowSignal"] if c == 3 else [], "mates": ["mates/tx%d" % c], "gain": 20}
        has = c != 2
        s["m"]["rx%d" % c] = {"rssi": round(-65 + 8 * math.sin(t / 3 + c) + random.uniform(-2, 2), 1) if has else -107.0,
                              "rsqi": int(max(0, min(100, 85 + 10 * math.sin(t / 5 + c)))) if has else 0,
                              "divi": (1 if math.sin(t + c) > 0 else 2) if has else 0,
                              "af": round(-30 + 12 * math.sin(t * 2 + c), 1) if has else -138.5}
        if has:
            s["mates"]["tx%d" % c] = {"battery": {"gauge": 90 - 15 * c, "lifetime": 300 - 40 * c, "type": "BATTERY"},
                                      "type": "EW-DX SKM-S", "name": "MIC%d" % c, "mute": c == 4,
                                      "warnings": ["Low_Battery"] if c == 4 else []}
    return s


def state_d6000(t):
    rows = []
    for c in range(2):
        rf1 = int(255 + 2 * (-60 + 6 * math.sin(t / 3 + c)))
        rf2 = int(255 + 2 * (-70 + 6 * math.cos(t / 3 + c)))
        af = int((-35 + 10 * math.sin(t * 2 + c) + 128) * 2 - 1)
        rows.append([rf1, 0, rf2, 0, 1, 0, 200 - 30 * c, af, 0])
    s = {"device": {"identity": {"product": "EM6000", "version": "2.2.4", "serial": "SIM6000"}, "name": "D6000-SIM"},
         "mm": rows}
    for c in (1, 2):
        s["rx%d" % c] = {"name": "D6K-%d" % c, "carrier": 470200 + 500 * c, "audio_mute": False,
                         "active_warnings": [] if c == 1 else ["LowBattery"],
                         "skx": {"name": "SKM%d" % c, "type": ["SKM 6000", "470", "558"],
                                 "battery": ["70%", "4:20"] if c == 1 else ["low", "0:25"]}}
    return s


def fill(req, st, path, errors):
    """Rellena los null de la petición con el estado; anota errores."""
    out = {}
    for k, v in req.items():
        if k not in st:
            if path and path[-1] == "mates" or k.startswith("tx"):
                errors.append({k: [424, {"desc": "not available"}]})
            else:
                errors.append({k: [404, {"desc": "not found"}]})
            continue
        if isinstance(v, dict) and isinstance(st[k], dict):
            out[k] = fill(v, st[k], path + [k], errors)
        else:
            out[k] = st[k]
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="EWDX4CHD")
    ap.add_argument("--port", type=int, default=45)
    ap.add_argument("--bind", default="127.0.0.1")
    a = ap.parse_args()
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind((a.bind, a.port))
    print("Simulador Sennheiser SSC %s en %s:%d/udp" % (a.model, a.bind, a.port))
    t0 = time.time()
    while True:
        data, addr = sock.recvfrom(65535)
        try:
            req = json.loads(data)
        except ValueError:
            continue
        t = time.time() - t0
        st = state_d6000(t) if "6000" in a.model else state_ewdx(4 if "4" in a.model else 2, t)
        errors = []
        out = fill(req, st, [], errors)
        if errors:
            out = {"osc": {"error": errors}}       # un error invalida toda la petición
        sock.sendto(json.dumps(out).encode(), addr)


if __name__ == "__main__":
    main()
