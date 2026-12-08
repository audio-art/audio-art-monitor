#!/usr/bin/env python3
"""Simulador de red AES67/RAVENNA para probar el exportador sin equipos reales.

Emite: Announce PTPv2 (dos relojes compitiendo), anuncios SAP, y un equipo RAVENNA
falso que responde mDNS (unicast legacy) y RTSP DESCRIBE.
Uso:  BIND_IP=<ip> python3 simulator.py
"""
import os, socket, struct, threading, time

BIND_IP = os.environ.get("BIND_IP", "0.0.0.0")
RTSP_PORT = 8554
GM_A = bytes.fromhex("001dc1fffe0a0b0c")   # "Lawo" grandmaster
GM_B = bytes.fromhex("000a35fffe112233")   # "Merging" backup


def send_sock():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 1)
    s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_LOOP, 1)
    if BIND_IP != "0.0.0.0":
        s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(BIND_IP))
    return s


def announce(gm, prio1, domain=0, seq=0):
    hdr = bytearray(34)
    hdr[0] = 0x0B; hdr[1] = 0x02
    struct.pack_into("!H", hdr, 2, 64)
    hdr[4] = domain
    hdr[20:28] = gm
    struct.pack_into("!H", hdr, 28, 1)
    struct.pack_into("!H", hdr, 30, seq)
    hdr[32] = 5; hdr[33] = 0
    body = bytearray(30)
    struct.pack_into("!h", body, 10, 37)
    body[13] = prio1; body[14] = 248; body[15] = 0xFE
    struct.pack_into("!H", body, 16, 0xFFFF)
    body[18] = 128
    body[19:27] = gm
    struct.pack_into("!H", body, 27, 0)
    body[29] = 0xA0
    return bytes(hdr + body)


def sdp(name, sid, origin, mcast, ch, gm, dom=0):
    gmid = "-".join(f"{b:02X}" for b in gm)
    return (f"v=0\r\no=- {sid} 1 IN IP4 {origin}\r\ns={name}\r\nc=IN IP4 {mcast}/32\r\nt=0 0\r\n"
            f"m=audio 5004 RTP/AVP 98\r\na=rtpmap:98 L24/48000/{ch}\r\na=ptime:1\r\n"
            f"a=ts-refclk:ptp=IEEE1588-2008:{gmid}:{dom}\r\na=mediaclk:direct=0\r\n")


def ptp_loop():
    s = send_sock(); seq = 0; t0 = time.time()
    while True:
        seq += 1
        # GM_A gana (prio1 100) durante 40 s, luego desaparece -> cambio a GM_B
        if time.time() - t0 < 40:
            s.sendto(announce(GM_A, 100, seq=seq), ("224.0.1.129", 320))
        s.sendto(announce(GM_B, 110, seq=seq), ("224.0.1.129", 320))
        s.sendto(announce(GM_B, 128, domain=127, seq=seq), ("224.0.1.129", 320))
        time.sleep(1)


def sap_loop(my_ip):
    s = send_sock()
    while True:
        for i, (name, mcast, ch, gm) in enumerate([
            ("DirectOut PRODIGY MADI 1-8", "239.69.10.1", 8, GM_A),
            ("EVS XT VIA Audio 1", "239.69.20.1", 16, bytes.fromhex("aabbccfffe000001")),
        ]):
            body = sdp(name, 1000 + i, my_ip, mcast, ch, gm).encode()
            pkt = bytes([0x20, 0]) + struct.pack("!H", 0x1234 + i) + socket.inet_aton(my_ip) \
                + b"application/sdp\x00" + body
            s.sendto(pkt, ("239.255.255.255", 9875))
        time.sleep(5)


def name_enc(n):
    return b"".join(bytes([len(p)]) + p.encode() for p in n.rstrip(".").split(".")) + b"\0"


def rr(name, rtype, rdata, cache_flush=False):
    return name_enc(name) + struct.pack("!HHIH", rtype, 1 | (0x8000 if cache_flush else 0), 120, len(rdata)) + rdata


def mdns_responder(my_ip):
    dev_inst = "Lawo A__mic8._ravenna._sub._http._tcp.local"
    ses_inst = "Lawo Stage Box 1._ravenna_session._sub._rtsp._tcp.local"
    host = "lawo-a-mic8.local"
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    if hasattr(socket, "SO_REUSEPORT"):
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
    s.bind(("", 5353))
    s.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP,
                 socket.inet_aton("224.0.0.251") + socket.inet_aton(BIND_IP))
    while True:
        data, addr = s.recvfrom(9000)
        if data[2] & 0x80:      # respuesta, ignorar
            continue
        q = data[12:].lower()
        ans = []
        if b"_ravenna\x04_sub\x05_http" in q:
            ans.append(rr("_ravenna._sub._http._tcp.local", 12, name_enc(dev_inst)))
            ans.append(rr(dev_inst, 33, struct.pack("!HHH", 0, 0, 80) + name_enc(host), True))
        if b"_ravenna_session" in q:
            ans.append(rr("_ravenna_session._sub._rtsp._tcp.local", 12, name_enc(ses_inst)))
            ans.append(rr(ses_inst, 33, struct.pack("!HHH", 0, 0, RTSP_PORT) + name_enc(host), True))
        if ans:
            ans.append(rr(host, 1, socket.inet_aton(my_ip), True))
            pkt = struct.pack("!HHHHHH", 0, 0x8400, 0, 0, 0, len(ans)) + b"".join(ans)
            if addr[1] != 5353:
                s.sendto(pkt, addr)       # legacy unicast
            else:
                s.sendto(pkt, ("224.0.0.251", 5353))


def rtsp_server(my_ip):
    srv = socket.socket(); srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("", RTSP_PORT)); srv.listen(5)
    while True:
        c, _ = srv.accept()
        req = c.recv(4096).decode()
        if "/by-name/Lawo%20Stage%20Box%201" in req:
            body = sdp("Lawo Stage Box 1", 555, my_ip, "239.69.1.1", 8, GM_A).encode()
            c.sendall(b"RTSP/1.0 200 OK\r\nCSeq: 1\r\nContent-Type: application/sdp\r\n"
                      + f"Content-Length: {len(body)}\r\n\r\n".encode() + body)
        else:
            c.sendall(b"RTSP/1.0 404 Not Found\r\nCSeq: 1\r\n\r\n")
        c.close()


if __name__ == "__main__":
    my_ip = BIND_IP if BIND_IP != "0.0.0.0" else "127.0.0.1"
    for f, a in [(ptp_loop, ()), (sap_loop, (my_ip,)), (mdns_responder, (my_ip,)), (rtsp_server, (my_ip,))]:
        threading.Thread(target=f, args=a, daemon=True).start()
    print("Simulador en marcha (Ctrl+C para parar)")
    while True:
        time.sleep(1)
