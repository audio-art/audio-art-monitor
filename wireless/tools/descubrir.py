#!/usr/bin/env python3
"""
Busca receptores e IEM (Shure, Sennheiser, Wisycom) en la red y genera config.json.
No cambia nada en los equipos: solo les pregunta su modelo y nombre.

    python3 tools/descubrir.py                       # todas las interfaces del Mac
    python3 tools/descubrir.py --subnet 10.17.197.0/24
    python3 tools/descubrir.py --merge config.json   # añade lo nuevo a tu config.json

Sin --merge escribe config.descubierto.json para que lo revises.
"""
import argparse
import json
import logging
import os
import shutil
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "exporter"))
from discovery import discover          # noqa: E402

PROTO = {"shure": "TCP 2202", "wisycom": "Ember+", "emberplus": "Ember+", "ssc1": "SSC v1", "ssc2": "SSC v2 HTTPS", "g4": "G4 UDP"}


def main():
    ap = argparse.ArgumentParser(description="Descubrir inalámbricos en la red")
    ap.add_argument("--subnet", action="append", help="red a revisar, p.ej. 10.17.197.0/24 (repetible)")
    ap.add_argument("--host", action="append", help="IP concreta a probar además (repetible)")
    ap.add_argument("--listen", type=float, default=6, help="segundos escuchando anuncios Shure")
    ap.add_argument("--max-prefix", type=int, default=22, help="no barrer redes mayores que /N (def. 22)")
    ap.add_argument("-o", "--out", default="config.descubierto.json")
    ap.add_argument("--merge", help="añadir los equipos nuevos a este config.json (hace copia .bak)")
    ap.add_argument("--wifi", action="store_true", help="buscar también por la Wi-Fi (por defecto no)")
    ap.add_argument("-v", "--verbose", action="store_true")
    a = ap.parse_args()
    logging.basicConfig(level=logging.DEBUG if a.verbose else logging.INFO, format="  %(message)s")

    t0 = time.time()
    devs = discover(a.subnet, listen=a.listen, max_prefix=a.max_prefix, extra_hosts=a.host, include_wifi=a.wifi)
    print("\nEncontrados %d equipos en %.0f s:\n" % (len(devs), time.time() - t0))
    if devs:
        print("  %-11s %-12s %-16s %-22s %s" % ("MARCA", "PROTOCOLO", "IP", "MODELO", "NOMBRE"))
        for d in devs:
            proto = PROTO.get(d.get("protocol") or d["vendor"], d.get("protocol", ""))
            model = d.get("model") or " ".join(d.get("ember_root", [])[:2])
            flag = "" if d.get("enabled", True) else "   (desactivado: revisar)"
            print("  %-11s %-12s %-16s %-22s %s%s" % (d["vendor"], proto[:12], d["host"], model[:22], d["name"], flag))
    else:
        print("  Nada. Comprueba que el Mac está en la misma red que los equipos y que tienen")
        print("  activado el control por red (Sennheiser: 3rd party access; Wisycom: Ember+).")

    clean = []
    for d in devs:
        d = dict(d)
        d.pop("ember_root", None)
        clean.append(d)

    if a.merge:
        cfg = {"listen_port": 9878, "stale_seconds": 15, "devices": []}
        if os.path.exists(a.merge):
            with open(a.merge) as f:
                cfg = json.load(f)
            shutil.copy(a.merge, a.merge + ".bak")
        key = lambda d: (d.get("vendor"), d.get("protocol", ""), d.get("host"), d.get("port"))
        have = {key(d) for d in cfg.get("devices", [])}
        new = [d for d in clean if key(d) not in have]
        cfg.setdefault("devices", []).extend(new)
        with open(a.merge, "w") as f:
            json.dump(cfg, f, indent=2, ensure_ascii=False)
        print("\n%d equipos nuevos añadidos a %s (copia en %s.bak)" % (len(new), a.merge, a.merge))
    else:
        with open(a.out, "w") as f:
            json.dump({"listen_port": 9878, "stale_seconds": 15, "devices": clean}, f, indent=2, ensure_ascii=False)
        print("\nGuardado en %s. Si está bien:  cp %s config.json" % (a.out, a.out))
    if any(d.get("protocol") == "ssc2" for d in clean):
        print("\nOJO: los EW-DX con firmware >= 4 necesitan la contraseña de 3rd party access en \"password\".")


if __name__ == "__main__":
    main()
