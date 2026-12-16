#!/usr/bin/env python3
"""
Vuelca el árbol Ember+ completo de un equipo (Wisycom MRK980, MTK952, MTK982,
Lawo...) con sus valores. No cambia nada en el equipo.

    python3 tools/ember_dump.py 10.17.197.60            # puerto 9000 por defecto
    python3 tools/ember_dump.py 10.17.197.60 9000 -o mrk980_arbol.txt

Mándame el fichero de salida y ajusto las reglas de mapeo del driver Wisycom.
"""
import argparse
import logging
import os
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "exporter", "drivers"))
import emberplus as ep          # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("host")
    ap.add_argument("port", nargs="?", type=int, default=9000)
    ap.add_argument("-o", "--out", help="guardar también en este fichero")
    ap.add_argument("-t", "--timeout", type=float, default=30, help="tiempo máx. de recorrido (s)")
    ap.add_argument("--listen", type=float, default=5, help="segundos escuchando streams al final")
    ap.add_argument("--no-streams", action="store_true",
                    help="no pedir los valores en streaming (si el equipo corta la conexión)")
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")

    cons = ep.EmberConsumer(a.host, a.port, log=logging.getLogger("ember"),
                            **({"subscribe_streams": False} if a.no_streams else {}))
    print("Conectando a %s:%d ..." % (a.host, a.port), file=sys.stderr)
    cons.connect()
    t0 = time.time()
    last_ka = time.time()
    while time.time() - t0 < a.timeout and not cons.tree_done:
        if not cons.poll():
            print("el equipo cerró la conexión (¿Wisycom Manager u otro programa conectado? "
                  "Ciérralo y repite; si sigue, prueba con --no-streams)", file=sys.stderr)
            break
        if time.time() - last_ka > 5:
            cons.keepalive()
            last_ka = time.time()
        sys.stderr.write("\r%d elementos..." % len(cons.elements))
    end = time.time() + a.listen
    while time.time() < end:
        cons.poll()
    sys.stderr.write("\n")

    lines = ["# Ember+ %s:%d  -  %d elementos  -  %s" % (a.host, a.port, len(cons.elements),
                                                          time.strftime("%Y-%m-%d %H:%M:%S"))]
    lines.append("# oid\truta\ttipo\tvalor\textra")
    for path in sorted(cons.elements):
        el = cons.elements[path]
        oid = ".".join(str(x) for x in path)
        idp = cons.id_path(path)
        if el.kind == "param":
            v, label = cons.display_value(el)
            extra = []
            for k in ("type", "access", "minimum", "maximum", "factor", "format", "streamIdentifier"):
                if el.f.get(k) is not None:
                    val = el.f[k]
                    if k == "type":
                        val = ep.PARAM_TYPES.get(val, val)
                    extra.append("%s=%s" % (k, val))
            if el.stream_desc:
                extra.append("streamDesc=%s" % (el.stream_desc,))
            if el.enum:
                extra.append("enum=%s" % "|".join("%s:%s" % kv for kv in sorted(el.enum.items())))
            if label is not None:
                v = "%s (%s)" % (v, label)
            if isinstance(v, bytes):
                v = v.hex()
            lines.append("%s\t%s\tparam\t%s\t%s" % (oid, idp, v, " ".join(extra)))
        else:
            desc = el.f.get("description") or ""
            lines.append("%s\t%s\t%s\t\t%s" % (oid, idp, el.kind, desc))
    text = "\n".join(lines) + "\n"
    print(text)
    if a.out:
        with open(a.out, "w") as f:
            f.write(text)
        print("Guardado en %s" % a.out, file=sys.stderr)
    cons.close()


if __name__ == "__main__":
    main()
