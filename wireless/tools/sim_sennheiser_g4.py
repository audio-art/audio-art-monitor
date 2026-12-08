#!/usr/bin/env python3
"""
Simulador Sennheiser ew G4 (UDP 53212, texto). Solo para pruebas.
    python3 sim_sennheiser_g4.py --model EM --port 53212
    python3 sim_sennheiser_g4.py --model SR --port 53213
"""
import argparse
import math
import random
import socket
import threading
import time


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="EM", choices=["EM", "SR"])
    ap.add_argument("--port", type=int, default=53212)
    ap.add_argument("--bind", default="127.0.0.1")
    a = ap.parse_args()
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind((a.bind, a.port))
    push = {"addr": None, "until": 0, "ms": 0}
    name = "EM G4 1" if a.model == "EM" else "IEM BATERIA"
    t0 = time.time()

    def cyclic():
        while True:
            time.sleep(max(0.1, push["ms"] / 1000.0) if push["ms"] else 0.2)
            if not push["addr"] or time.time() > push["until"] or not push["ms"]:
                continue
            t = time.time() - t0
            if a.model == "EM":
                r1 = int(60 + 20 * math.sin(t / 3) + random.uniform(-3, 3))
                r2 = int(45 + 20 * math.cos(t / 3) + random.uniform(-3, 3))
                af = int(40 + 25 * math.sin(t * 2))
                lines = ["RF1 %d %d %d" % (r1 - 5, r1, 1 if r1 >= r2 else 0),
                         "RF2 %d %d %d" % (r2 - 5, r2, 1 if r2 > r1 else 0),
                         "States 0 0", "RF %d %d 1" % (max(r1, r2), 1 if r1 >= r2 else 2),
                         "AF %d %d 0" % (af, af + 5), "Bat 70", "Msg OK", "Config 12"]
            else:
                l, r = int(50 + 30 * math.sin(t * 2)), int(50 + 30 * math.cos(t * 2))
                lines = ["Af %d %d %d %d 0" % (l, r, l + 5, r + 5), "States 1 0", "Msg OK", "Config 7"]
            sock.sendto(("\r".join(lines) + "\r").encode(), push["addr"])

    threading.Thread(target=cyclic, daemon=True).start()
    print("Simulador Sennheiser %s IEM/G4 en %s:%d/udp" % (a.model, a.bind, a.port))
    while True:
        data, addr = sock.recvfrom(4096)
        for cmd in data.decode().split("\r"):
            p = cmd.split()
            if not p:
                continue
            k = p[0]
            out = None
            if k == "Push" and len(p) == 4:
                push.update(addr=addr, until=time.time() + int(p[1]), ms=int(p[2]))
                out = cmd
            elif k == "Mode":
                out = "Mode 1" if a.model == "SR" else "1000: Invalid command [ Mode ]"
            elif k == "Name":
                out = "Name " + name
            elif k == "Frequency":
                out = "Frequency 823500 1 5"
            elif k == "Mute":
                out = "Mute 0"
            elif k == "FirmwareRevision":
                out = "FirmwareRevision 1.7.2"
            else:
                out = "1000: Invalid command [ %s ]" % k
            sock.sendto((out + "\r").encode(), addr)


if __name__ == "__main__":
    main()
