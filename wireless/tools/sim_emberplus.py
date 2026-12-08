#!/usr/bin/env python3
"""
Simulador de proveedor Ember+ con un árbol tipo receptor Wisycom. Solo pruebas.
    python3 sim_emberplus.py --port 9000

OJO: el árbol es inventado (el real del MRK980 no está documentado). Sirve para
probar el cliente Ember+ y las reglas de mapeo.
"""
import argparse
import math
import os
import random
import socketserver
import sys
import threading
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "exporter", "drivers"))
import emberplus as ep          # noqa: E402

T0 = time.time()


def rf(t, ch, ant):
    return int(45 + 12 * math.sin(t / 3 + ch + ant) + random.uniform(-2, 2))


def build_tree():
    """path -> dict(kind, id, value, extra)"""
    tree = {(1,): {"kind": "node", "id": "MRK980"}}
    tree[(1, 3)] = {"kind": "node", "id": "Device"}
    tree[(1, 3, 1)] = {"kind": "param", "id": "Model", "value": "MRK980", "type": 3}
    tree[(1, 3, 2)] = {"kind": "param", "id": "Firmware", "value": "2.3.1", "type": 3}
    for ch in (1, 2):
        base = (1, ch)
        tree[base] = {"kind": "node", "id": "Receiver %d" % ch}
        tree[base + (1,)] = {"kind": "param", "id": "Name", "value": "WISY %d" % ch, "type": 3}
        tree[base + (2,)] = {"kind": "param", "id": "Frequency", "value": 650000 + 375 * ch, "type": 1}
        if ch == 1:
            tree[base + (3,)] = {"kind": "param", "id": "RF Level A", "value": 40, "type": 1, "stream": 101}
            tree[base + (4,)] = {"kind": "param", "id": "RF Level B", "value": 40, "type": 1, "stream": 102}
        else:   # stream empaquetado: dos uint8 en un mismo octet string
            tree[base + (3,)] = {"kind": "param", "id": "RF Level A", "value": 40, "type": 1, "stream": 300, "desc": (0, 0)}
            tree[base + (4,)] = {"kind": "param", "id": "RF Level B", "value": 40, "type": 1, "stream": 300, "desc": (0, 1)}
        tree[base + (5,)] = {"kind": "param", "id": "AF Level", "value": 0, "type": 1, "stream": 100 + 10 * ch}
        tree[base + (6,)] = {"kind": "param", "id": "TX Battery", "value": 85 if ch == 1 else 18, "type": 1}
        tree[base + (7,)] = {"kind": "param", "id": "Pilot", "value": True, "type": 4}
        tree[base + (8,)] = {"kind": "param", "id": "Mute", "value": False, "type": 4}
        tree[base + (9,)] = {"kind": "param", "id": "Squelch", "value": 2, "type": 6,
                             "enum": "Off\nLow\nMid\nHigh"}
    return tree


TREE = build_tree()


def enc_element(path, e, qualified, with_children=False):
    if e["kind"] == "node":
        contents = ep.ctx(1, ep.set_(ep.ctx(0, ep.enc_str(e["id"]))))
        kids = b""
        if with_children:
            items = [ep.ctx(0, enc_element(p, TREE[p], False)) for p in sorted(TREE)
                     if len(p) == len(path) + 1 and p[:len(path)] == path]
            kids = ep.ctx(2, ep.app(ep.G_ELEMCOLL, *items))
        if qualified:
            return ep.app(ep.G_QNODE, ep.ctx(0, ep.enc_oid(path)), contents, kids)
        return ep.app(ep.G_NODE, ep.ctx(0, ep.enc_int(path[-1])), contents, kids)
    fields = [ep.ctx(0, ep.enc_str(e["id"])), ep.ctx(2, ep.enc_value(e["value"])),
              ep.ctx(5, ep.enc_int(1)), ep.ctx(13, ep.enc_int(e["type"]))]
    if "enum" in e:
        fields.append(ep.ctx(7, ep.enc_str(e["enum"])))
    if "stream" in e:
        fields.append(ep.ctx(14, ep.enc_int(e["stream"])))
    if "desc" in e:
        fields.append(ep.ctx(16, ep.app(ep.G_STREAMDESC, ep.ctx(0, ep.enc_int(e["desc"][0])),
                                        ep.ctx(1, ep.enc_int(e["desc"][1])))))
    contents = ep.ctx(1, ep.set_(*fields))
    if qualified:
        return ep.app(ep.G_QPARAM, ep.ctx(0, ep.enc_oid(path)), contents)
    return ep.app(ep.G_PARAM, ep.ctx(0, ep.enc_int(path[-1])), contents)


def root(*elements):
    return ep.app(ep.G_ROOT, ep.app(ep.G_ROOTCOLL, *[ep.ctx(0, e) for e in elements]))


class Handler(socketserver.BaseRequestHandler):
    def setup(self):
        self.lock = threading.Lock()
        self.subs = set()
        self.alive = True
        threading.Thread(target=self.pusher, daemon=True).start()

    def send(self, ber):
        # Partimos mensajes grandes en varios paquetes S101 para probar el reensamblado
        with self.lock:
            chunks = [ber[i:i + 300] for i in range(0, len(ber), 300)] or [b""]
            for i, c in enumerate(chunks):
                flags = (ep.FLAG_FIRST if i == 0 else 0) | (ep.FLAG_LAST if i == len(chunks) - 1 else 0)
                self.request.sendall(ep.s101_ember(c, flags))

    def handle(self):
        reader = ep.S101Reader()
        while True:
            data = self.request.recv(65536)
            if not data:
                self.alive = False
                return
            for f in reader.feed(data):
                if f[2] == ep.CMD_KEEPALIVE_REQ:
                    with self.lock:
                        self.request.sendall(ep.s101_keepalive(True))
                    continue
                ber = f[7 + f[6]:]
                tl, _ = ep.ber_decode(ber)
                for t in tl:
                    self.on_root(t)

    def on_root(self, t):
        coll = t.children[0]
        for item in coll.children:
            el = item.children[0]
            if el.num == ep.G_COMMAND:
                # getDirectory en la raíz
                tops = [enc_element(p, TREE[p], False) for p in sorted(TREE) if len(p) == 1]
                self.send(root(*tops))
            elif el.num in (ep.G_QNODE, ep.G_QPARAM):
                path = ep.dec_value(el.ctx(0))
                cmdcoll = el.ctx(2)
                cmd = ep.dec_value(cmdcoll.children[0].children[0].ctx(0))
                if cmd == ep.CMD_GETDIR and path in TREE:
                    self.send(root(enc_element(path, TREE[path], True, with_children=True)))
                elif cmd == ep.CMD_SUBSCRIBE and path in TREE and "stream" in TREE[path]:
                    self.subs.add(TREE[path]["stream"])

    def pusher(self):
        n = 0
        while self.alive:
            time.sleep(0.2)
            n += 1
            t = time.time() - T0
            entries = []
            for sid in sorted(self.subs):
                if sid == 300:
                    val = bytes([rf(t, 2, 0), rf(t, 2, 1)])
                elif sid in (101, 102):
                    val = rf(t, 1, sid - 101)
                else:
                    val = int(50 + 30 * math.sin(t * 2 + sid))
                entries.append(ep.ctx(0, ep.app(ep.G_STREAMENTRY, ep.ctx(0, ep.enc_int(sid)),
                                                 ep.ctx(1, ep.enc_value(val)))))
            try:
                if entries:
                    self.send(ep.app(ep.G_ROOT, ep.app(ep.G_STREAMCOLL, *entries)))
                if n % 10 == 0:      # cada 2 s, la batería baja un poco
                    for ch in (1, 2):
                        p = (1, ch, 6)
                        TREE[p]["value"] = max(5, TREE[p]["value"] - random.choice([0, 0, 1]))
                        self.send(root(enc_element(p, TREE[p], True)))
            except OSError:
                return


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=9000)
    ap.add_argument("--bind", default="127.0.0.1")
    a = ap.parse_args()
    socketserver.ThreadingTCPServer.allow_reuse_address = True
    srv = socketserver.ThreadingTCPServer((a.bind, a.port), Handler)
    srv.daemon_threads = True
    print("Simulador Ember+ (árbol tipo Wisycom) en %s:%d" % (a.bind, a.port))
    srv.serve_forever()


if __name__ == "__main__":
    main()
