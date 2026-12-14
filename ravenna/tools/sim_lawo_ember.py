#!/usr/bin/env python3
"""
Simulador Ember+ que sirve un árbol volcado con wireless/tools/ember_dump.py (p.ej. de un
A__UHD Core o un PowerCore). Solo para probar el monitor RAVENNA sin equipos.

    python3 sim_lawo_ember.py uhdcore.txt --bind 127.0.0.181 --port 9000
    python3 sim_lawo_ember.py powercore.txt --bind 127.0.0.186 --port 9001
"""
import argparse
import os
import re
import socketserver
import sys
import threading

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "wireless", "exporter", "drivers"))
import emberplus as ep          # noqa: E402

TREE = {}       # path -> dict(kind, id, value, type, enum)
KIDS = {}       # path -> [paths hijos]


def guess(value, extra):
    m = re.search(r"type=(\w+)", extra)
    t = m.group(1) if m else None
    v = value
    if t == "enum" or re.match(r"^-?\d+ \(.*\)$", v):
        v = int(v.split(" ", 1)[0])
        em = re.search(r"enum=(.*)$", extra)
        enum = None
        if em:
            d = dict(x.split(":", 1) for x in em.group(1).split("|") if ":" in x)
            enum = "\n".join(d.get(str(i), "") for i in range(max(int(k) for k in d) + 1))
        return v, 6, enum
    if t == "boolean" or v in ("True", "False"):
        return v == "True", 4, None
    if t == "integer" or re.match(r"^-?\d+$", v):
        try:
            return int(v), 1, None
        except ValueError:
            pass
    if t == "real" or re.match(r"^-?\d+\.\d+$", v):
        try:
            return float(v), 2, None
        except ValueError:
            pass
    return v, 3, None


def load(path):
    cur = None
    for line in open(path, encoding="utf-8", errors="replace"):
        line = line.rstrip("\n")
        if line.startswith("#"):
            continue
        m = re.match(r"^(\d+(?:\.\d+)*)\t([^\t]*)\t(node|param|matrix|function)\t?(.*)$", line)
        if m:
            oid = tuple(int(x) for x in m.group(1).split("."))
            ident = m.group(2).split("/")[-1] or str(oid[-1])
            rest = m.group(4).split("\t")
            val, extra = rest[0], (rest[1] if len(rest) > 1 else "")
            cur = {"kind": "node" if m.group(3) != "param" else "param", "id": ident,
                   "raw": val, "extra": extra}
            TREE[oid] = cur
        elif cur is not None and cur["kind"] == "param":      # continuación (SDP multilínea)
            cur["raw"] += "\n" + line.split("\t")[0]
    for p, e in TREE.items():
        if e["kind"] == "param":
            e["value"], e["type"], enum = guess(e.pop("raw"), e.pop("extra"))
            if enum:
                e["enum"] = enum
        KIDS.setdefault(p[:-1], []).append(p)
    for k in KIDS:
        KIDS[k].sort()


def enc(path, qualified, with_children=False):
    e = TREE[path]
    if e["kind"] == "node":
        contents = ep.ctx(1, ep.set_(ep.ctx(0, ep.enc_str(e["id"]))))
        kids = b""
        if with_children:
            items = [ep.ctx(0, enc(p, False)) for p in KIDS.get(path, [])]
            kids = ep.ctx(2, ep.app(ep.G_ELEMCOLL, *items))
        if qualified:
            return ep.app(ep.G_QNODE, ep.ctx(0, ep.enc_oid(path)), contents, kids)
        return ep.app(ep.G_NODE, ep.ctx(0, ep.enc_int(path[-1])), contents, kids)
    fields = [ep.ctx(0, ep.enc_str(e["id"])), ep.ctx(2, ep.enc_value(e["value"])),
              ep.ctx(5, ep.enc_int(1)), ep.ctx(13, ep.enc_int(e["type"]))]
    if "enum" in e:
        fields.append(ep.ctx(7, ep.enc_str(e["enum"])))
    contents = ep.ctx(1, ep.set_(*fields))
    if qualified:
        return ep.app(ep.G_QPARAM, ep.ctx(0, ep.enc_oid(path)), contents)
    return ep.app(ep.G_PARAM, ep.ctx(0, ep.enc_int(path[-1])), contents)


def root(*elements):
    return ep.app(ep.G_ROOT, ep.app(ep.G_ROOTCOLL, *[ep.ctx(0, e) for e in elements]))


class Handler(socketserver.BaseRequestHandler):
    def setup(self):
        self.lock = threading.Lock()
        self.getdirs = 0

    def send(self, ber):
        with self.lock:
            chunks = [ber[i:i + 1000] for i in range(0, len(ber), 1000)] or [b""]
            for i, c in enumerate(chunks):
                flags = (ep.FLAG_FIRST if i == 0 else 0) | (ep.FLAG_LAST if i == len(chunks) - 1 else 0)
                self.request.sendall(ep.s101_ember(c, flags))

    def handle(self):
        reader = ep.S101Reader()
        while True:
            try:
                data = self.request.recv(65536)
            except OSError:
                return
            if not data:
                print("  cliente desconectado tras %d getDirectory" % self.getdirs)
                return
            for f in reader.feed(data):
                if f[2] == ep.CMD_KEEPALIVE_REQ:
                    with self.lock:
                        self.request.sendall(ep.s101_keepalive(True))
                    continue
                tl, _ = ep.ber_decode(f[7 + f[6]:])
                for t in tl:
                    self.on_root(t)

    def on_root(self, t):
        for item in t.children[0].children:
            el = item.children[0]
            if el.num == ep.G_COMMAND:
                self.getdirs += 1
                self.send(root(*[enc(p, False) for p in KIDS.get((), [])]))
            elif el.num in (ep.G_QNODE, ep.G_QPARAM):
                path = ep.dec_value(el.ctx(0))
                cmd = ep.dec_value(el.ctx(2).children[0].children[0].ctx(0))
                if cmd == ep.CMD_GETDIR and path in TREE:
                    self.getdirs += 1
                    self.send(root(enc(path, True, with_children=True)))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("dump")
    ap.add_argument("--port", type=int, default=9000)
    ap.add_argument("--bind", default="127.0.0.1")
    a = ap.parse_args()
    load(a.dump)
    socketserver.ThreadingTCPServer.allow_reuse_address = True
    srv = socketserver.ThreadingTCPServer((a.bind, a.port), Handler)
    srv.daemon_threads = True
    print("Ember+ simulado (%d elementos de %s) en %s:%d" % (len(TREE), a.dump, a.bind, a.port), flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
