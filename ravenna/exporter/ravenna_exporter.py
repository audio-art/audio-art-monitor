#!/usr/bin/env python3
"""
RAVENNA / AES67 exporter para Prometheus  (solo librería estándar de Python 3.8+)

Escucha la red de audio en modo pasivo y publica métricas en http://<host>:9877/metrics

  * PTPv2 (UDP 320, 224.0.1.129)  -> Announce: grandmaster, dominio, prioridades, BMCA
  * SAP   (UDP 9875)              -> anuncios SDP AES67 (239.255.255.255 y 224.2.127.254)
  * mDNS  (DNS-SD)                -> equipos RAVENNA (_ravenna._sub._http._tcp)
                                      y sesiones RAVENNA (_ravenna_session._sub._rtsp._tcp)
  * RTSP DESCRIBE                 -> SDP de cada sesión RAVENNA

No transmite audio ni modifica nada: solo escucha y hace consultas mDNS/RTSP.

Variables de entorno:
  BIND_IPS         IP(s) de las interfaces a escuchar, separadas por comas
                   (p.ej. "10.17.197.50,192.168.10.5"). El lanzador las pone solo.
  BIND_IP          (antiguo) una sola IP; se sigue aceptando.
  METRICS_PORT     puerto HTTP de métricas (9877)
  MDNS_INTERVAL    segundos entre búsquedas mDNS (15)
  RTSP_INTERVAL    segundos entre DESCRIBE a cada sesión (30)
  DEVICE_TIMEOUT   segundos sin ver un equipo para marcarlo OFFLINE (60)
  STREAM_TIMEOUT   segundos sin ver un stream para marcarlo inactivo (120)
  FORGET_AFTER     segundos tras los que se olvida un equipo/stream (3600)
  PTP_TIMEOUT      segundos sin Announce para descartar un reloj (6)
  LOG_LEVEL        INFO / DEBUG
"""

import logging
import os
import re
import socket
import struct
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# --------------------------------------------------------------------------- config

BIND_IPS = [x.strip() for x in os.environ.get("BIND_IPS", os.environ.get("BIND_IP", "")).split(",")
            if x.strip() and x.strip() != "0.0.0.0"]
BIND_IP = BIND_IPS[0] if BIND_IPS else "0.0.0.0"
METRICS_PORT = int(os.environ.get("METRICS_PORT", "9877"))
MDNS_INTERVAL = float(os.environ.get("MDNS_INTERVAL", "15"))
RTSP_INTERVAL = float(os.environ.get("RTSP_INTERVAL", "30"))
DEVICE_TIMEOUT = float(os.environ.get("DEVICE_TIMEOUT", "60"))
STREAM_TIMEOUT = float(os.environ.get("STREAM_TIMEOUT", "120"))
FORGET_AFTER = float(os.environ.get("FORGET_AFTER", "3600"))
PTP_TIMEOUT = float(os.environ.get("PTP_TIMEOUT", "6"))

PTP_GROUP = "224.0.1.129"
SAP_GROUPS = ["239.255.255.255", "224.2.127.254"]
SAP_PORT = 9875
MDNS_GROUP = "224.0.0.251"
MDNS_PORT = 5353

SVC_RAV_DEVICE = "_ravenna._sub._http._tcp.local"
SVC_RAV_SESSION = "_ravenna_session._sub._rtsp._tcp.local"
SVC_RTSP = "_rtsp._tcp.local"

logging.basicConfig(
    level=os.environ.get("LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s %(levelname)s %(threadName)s: %(message)s",
)
log = logging.getLogger("ravenna")

# --------------------------------------------------------------------------- estado

lock = threading.Lock()
ptp_sources = {}      # (domain, src_port_id) -> dict
ptp_current_gm = {}   # domain -> gm_id
ptp_gm_changes = {}   # domain -> int
ptp_packets = {"v1": 0, "v2": 0}
devices = {}          # ip -> dict(name, ip, source, last_seen)
streams = {}          # key -> dict(...)
sessions_rtsp = {}    # session name -> dict(host, ip, port, last_seen)
counters = {"sap_packets": 0, "sap_deletions": 0, "mdns_responses": 0,
            "rtsp_ok": 0, "rtsp_errors": 0}
START = time.time()


def now():
    return time.time()


# --------------------------------------------------------------------------- utilidades

def mcast_socket(port, groups, reuse_port=True):
    """Socket UDP unido a uno o más grupos multicast en TODAS las interfaces de BIND_IPS."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    if reuse_port and hasattr(socket, "SO_REUSEPORT"):
        try:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
        except OSError:
            pass
    s.bind(("", port))
    joined = 0
    for ip in BIND_IPS or ["0.0.0.0"]:
        for g in groups:
            try:
                s.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP,
                             socket.inet_aton(g) + socket.inet_aton(ip))
                joined += 1
            except OSError as e:
                log.warning("No se pudo unir %s en %s: %s", g, ip, e)
    if not joined:
        raise OSError("no se pudo unir a ningún grupo multicast")
    return s


def fmt_clock_id(b):
    return "-".join(f"{x:02X}" for x in b)


def norm_clock_id(s):
    return re.sub(r"[^0-9a-f]", "", (s or "").lower())


lawo = None      # LawoMonitor (equipos Lawo por Ember+), si está disponible


def lawo_device_for_ip(ip):
    if lawo is None or not ip:
        return None
    for d in lawo.snapshot():
        if ip in d.all_ips():
            return d
    return None


def name_for_ip(ip):
    d = devices.get(ip)
    if d and d.get("source") != "ptp":
        return d["name"]
    ld = lawo_device_for_ip(ip)
    if ld is not None:
        return ld.name
    return d["name"] if d else ""


# --------------------------------------------------------------------------- PTP

ACCURACY = {0x20: "25ns", 0x21: "100ns", 0x22: "250ns", 0x23: "1us", 0x24: "2.5us",
            0x25: "10us", 0x26: "25us", 0x27: "100us", 0x28: "250us", 0x29: "1ms",
            0x2A: "2.5ms", 0x2B: "10ms", 0x2C: "25ms", 0x2D: "100ms", 0x2E: "250ms",
            0x2F: "1s", 0x30: "10s", 0x31: ">10s", 0xFE: "unknown"}


def parse_ptp_announce(data):
    """Devuelve dict con el contenido de un Announce PTPv2 o None."""
    if len(data) < 64:
        return None
    msg_type = data[0] & 0x0F
    version = data[1] & 0x0F
    if version != 2 or msg_type != 0x0B:
        return None
    return {
        "domain": data[4],
        "src_clock": fmt_clock_id(data[20:28]),
        "src_port": struct.unpack("!H", data[28:30])[0],
        "log_interval": struct.unpack("!b", data[33:34])[0],
        "utc_offset": struct.unpack("!h", data[44:46])[0],
        "priority1": data[47],
        "clock_class": data[48],
        "clock_accuracy": data[49],
        "variance": struct.unpack("!H", data[50:52])[0],
        "priority2": data[52],
        "gm_id": fmt_clock_id(data[53:61]),
        "steps_removed": struct.unpack("!H", data[61:63])[0],
        "time_source": data[63],
    }


def bmca_key(a):
    # Menor es mejor (IEEE 1588-2008, comparación de datasets)
    return (a["priority1"], a["clock_class"], a["clock_accuracy"], a["variance"],
            a["priority2"], norm_clock_id(a["gm_id"]), a["steps_removed"])


def recompute_gm():
    """Elige el mejor grandmaster por dominio entre los Announce vigentes."""
    t = now()
    best = {}
    for k, s in list(ptp_sources.items()):
        if t - s["last_seen"] > PTP_TIMEOUT:
            continue
        d = s["domain"]
        if d not in best or bmca_key(s) < bmca_key(best[d]):
            best[d] = s
    for d, s in best.items():
        prev = ptp_current_gm.get(d)
        if prev != s["gm_id"]:
            if prev is not None:
                ptp_gm_changes[d] = ptp_gm_changes.get(d, 0) + 1
                log.warning("PTP dominio %d: cambio de grandmaster %s -> %s", d, prev, s["gm_id"])
            else:
                log.info("PTP dominio %d: grandmaster %s (%s)", d, s["gm_id"], s["src_ip"])
            ptp_current_gm[d] = s["gm_id"]
            ptp_gm_changes.setdefault(d, 0)
    for d in list(ptp_current_gm):
        if d not in best and ptp_current_gm[d] is not None:   # avisar solo una vez
            log.warning("PTP dominio %d: sin Announce (grandmaster perdido)", d)
            ptp_current_gm[d] = None


def handle_ptp(data, src_ip):
    """Procesa un paquete PTP (UDP 320) venga del socket o de la captura directa."""
    if len(data) < 2:
        return
    ver = data[1] & 0x0F
    with lock:
        if ver == 1:
            ptp_packets["v1"] += 1   # PTPv1 de Dante, se cuenta pero no se analiza
            return
        ptp_packets["v2"] += 1
        a = parse_ptp_announce(data)
        if not a:
            return
        a["src_ip"] = src_ip
        a["last_seen"] = now()
        # El equipo que emite PTP también cuenta como equipo de la red (p.ej. un core Lawo
        # o un switch boundary clock que no se anuncia por mDNS); si aparece por mDNS se le pone su nombre.
        dev = devices.get(src_ip)
        if dev is None:
            label = src_ip if a["steps_removed"] == 0 else "Boundary clock PTP %s" % src_ip
            devices[src_ip] = {"name": label, "ip": src_ip, "source": "ptp",
                               "last_seen": a["last_seen"], "first_seen": a["last_seen"]}
        else:
            dev["last_seen"] = a["last_seen"]
        ptp_sources[(a["domain"], a["src_clock"], a["src_port"])] = a
        recompute_gm()


def ptp_thread():
    try:
        s = mcast_socket(320, [PTP_GROUP])
    except OSError as e:
        log.error("No se pudo abrir PTP UDP 320 (%s)", e)
        return
    log.info("Escuchando PTP en UDP 320")
    while True:
        data, addr = s.recvfrom(2048)
        if capture_covers_all():       # la captura directa ya lo procesa (el socket solo mantiene el join)
            continue
        handle_ptp(data, addr[0])


# --------------------------------------------------------------------------- SDP

def parse_sdp(text):
    """Extrae lo importante de un SDP AES67/RAVENNA."""
    info = {"name": "", "origin_ip": "", "mcast": "", "port": "", "encoding": "",
            "rate": "", "channels": "", "ptime": "", "ref_gm": "", "ref_domain": "",
            "refclk": "", "session_id": ""}
    media_seen = False
    mcast_media = False
    for raw in text.splitlines():
        line = raw.strip()
        if len(line) < 2 or line[1] != "=":
            continue
        k, v = line[0], line[2:]
        if k == "s" and not info["name"]:
            info["name"] = v.strip()
        elif k == "o":
            p = v.split()
            if len(p) >= 6:
                info["session_id"] = p[1]
                info["origin_ip"] = p[5]
        elif k == "c":
            p = v.split()
            if len(p) >= 3 and (not info["mcast"] or (media_seen and not mcast_media)):
                info["mcast"] = p[2].split("/")[0]
                mcast_media = media_seen
        elif k == "m":
            media_seen = True
            p = v.split()
            if len(p) >= 2 and not info["port"]:
                info["port"] = p[1].split("/")[0]
        elif k == "a":
            if v.startswith("rtpmap:") and not info["encoding"]:
                m = re.match(r"rtpmap:\d+\s+([^/]+)/(\d+)(?:/(\d+))?", v)
                if m:
                    info["encoding"] = m.group(1)
                    info["rate"] = m.group(2)
                    info["channels"] = m.group(3) or "1"
            elif v.startswith("ptime:"):
                info["ptime"] = v.split(":", 1)[1].strip()
            elif v.startswith("ts-refclk:") and not info["refclk"]:
                ref = v.split(":", 1)[1].strip()
                info["refclk"] = ref
                # ptp=IEEE1588-2008:00-1D-C1-FF-FE-12-34-56:0   |  ptp=IEEE1588-2008:traceable
                m = re.match(r"ptp=IEEE1588-\d+:([0-9A-Fa-f\-:]{16,23})(?::(\d+))?", ref)
                if m:
                    info["ref_gm"] = m.group(1).upper().replace(":", "-")
                    info["ref_domain"] = m.group(2) or "0"
                elif "traceable" in ref:
                    info["ref_gm"] = "traceable"
    return info


def upsert_stream(sdp_info, source, sender_ip):
    name = sdp_info["name"] or f"{sdp_info['mcast']}:{sdp_info['port']}"
    origin = sdp_info["origin_ip"] or sender_ip
    key = (origin, sdp_info["session_id"] or name)
    st = streams.get(key)
    if st is None:
        log.info("Nuevo stream [%s] '%s' de %s -> %s:%s", source, name, origin,
                 sdp_info["mcast"], sdp_info["port"])
        st = {"sources": set()}
        streams[key] = st
    st.update(sdp_info)
    st["name"] = name
    st["origin_ip"] = origin
    st["sources"].add(source)
    st["last_seen"] = now()
    if origin and origin not in devices and lawo_device_for_ip(origin) is None:
        devices[origin] = {"name": origin, "ip": origin, "source": source,
                           "last_seen": now(), "first_seen": now()}
    elif origin in devices:
        devices[origin]["last_seen"] = now()


# --------------------------------------------------------------------------- SAP

def parse_sap(data):
    """Devuelve (is_deletion, origin_ip, sdp_text) o None."""
    if len(data) < 8:
        return None
    b0 = data[0]
    version = b0 >> 5
    if version != 1:
        return None
    addr_v6 = bool(b0 & 0x10)
    deletion = bool(b0 & 0x04)
    encrypted = bool(b0 & 0x02)
    compressed = bool(b0 & 0x01)
    if encrypted or compressed:
        return None
    auth_len = data[1] * 4
    off = 4
    if addr_v6:
        origin = socket.inet_ntop(socket.AF_INET6, data[off:off + 16]); off += 16
    else:
        origin = socket.inet_ntoa(data[off:off + 4]); off += 4
    off += auth_len
    payload = data[off:]
    if not payload.startswith(b"v=0"):
        nul = payload.find(b"\x00")
        if nul < 0:
            return None
        ptype = payload[:nul].decode("ascii", "replace")
        if ptype and ptype != "application/sdp":
            return None
        payload = payload[nul + 1:]
    return deletion, origin, payload.decode("utf-8", "replace")


def handle_sap(data, src_ip):
    r = parse_sap(data)
    if not r:
        return
    deletion, origin, sdp = r
    info = parse_sdp(sdp)
    with lock:
        counters["sap_packets"] += 1
        if deletion:
            counters["sap_deletions"] += 1
            key = (info["origin_ip"] or origin, info["session_id"] or info["name"])
            if key in streams:
                log.info("SAP: stream eliminado '%s'", streams[key]["name"])
                streams[key]["last_seen"] = 0
            return
        upsert_stream(info, "sap", origin)


def sap_thread():
    try:
        s = mcast_socket(SAP_PORT, SAP_GROUPS)
    except OSError as e:
        log.error("No se pudo abrir SAP UDP %d: %s", SAP_PORT, e)
        return
    log.info("Escuchando SAP en UDP %d (%s)", SAP_PORT, ", ".join(SAP_GROUPS))
    while True:
        data, addr = s.recvfrom(4096)
        if capture_covers_all():
            continue
        handle_sap(data, addr[0])


# --------------------------------------------------------------------------- mDNS / DNS-SD

T_A, T_PTR, T_TXT, T_SRV = 1, 12, 16, 33


def dns_encode_name(name):
    out = b""
    for part in name.rstrip(".").split("."):
        p = part.encode("utf-8")
        out += bytes([len(p)]) + p
    return out + b"\x00"


def dns_query(qnames, qtype=T_PTR):
    hdr = struct.pack("!HHHHHH", 0, 0, len(qnames), 0, 0, 0)
    body = b"".join(dns_encode_name(n) + struct.pack("!HH", qtype, 1) for n in qnames)
    return hdr + body


def dns_read_name(data, off):
    labels, jumped, end = [], False, off
    for _ in range(128):
        if off >= len(data):
            raise ValueError("nombre truncado")
        ln = data[off]
        if ln == 0:
            off += 1
            break
        if ln & 0xC0 == 0xC0:
            ptr = ((ln & 0x3F) << 8) | data[off + 1]
            if not jumped:
                end = off + 2
            jumped = True
            off = ptr
            continue
        off += 1
        labels.append(data[off:off + ln].decode("utf-8", "replace"))
        off += ln
    if not jumped:
        end = off
    return ".".join(labels), end


def dns_parse(data):
    """Devuelve lista de registros (name, type, value) de todas las secciones."""
    if len(data) < 12:
        return []
    _id, flags, qd, an, ns, ar = struct.unpack("!HHHHHH", data[:12])
    if not flags & 0x8000:
        return []                      # es una consulta, no respuesta
    off = 12
    for _ in range(qd):
        _, off = dns_read_name(data, off)
        off += 4
    recs = []
    for _ in range(an + ns + ar):
        name, off = dns_read_name(data, off)
        rtype, _cls, _ttl, rdlen = struct.unpack("!HHIH", data[off:off + 10])
        off += 10
        rd = data[off:off + rdlen]
        val = None
        try:
            if rtype == T_A and rdlen == 4:
                val = socket.inet_ntoa(rd)
            elif rtype == T_PTR:
                val, _ = dns_read_name(data, off)
            elif rtype == T_SRV:
                prio, weight, port = struct.unpack("!HHH", rd[:6])
                target, _ = dns_read_name(data, off + 6)
                val = (target, port)
            elif rtype == T_TXT:
                items, i = [], 0
                while i < len(rd):
                    ln = rd[i]
                    items.append(rd[i + 1:i + 1 + ln].decode("utf-8", "replace"))
                    i += 1 + ln
                val = items
        except Exception:
            val = None
        if val is not None:
            recs.append((name.lower() if rtype != T_PTR else name, rtype, val))
        off += rdlen
    return recs


class MdnsBrowser:
    """Navegador DNS-SD mínimo: consulta 'legacy unicast' + escucha pasiva en 5353."""

    def __init__(self):
        self.ptr = {}    # service -> set(instance)
        self.srv = {}    # instance(lower) -> (host, port)
        self.addr = {}   # host(lower) -> ip
        self.txt = {}    # instance(lower) -> list
        self.seen = {}   # instance(lower) -> ts
        # Un socket de consulta por interfaz: así preguntamos en todas las redes a la vez
        self.qs = []
        for ip in BIND_IPS or [""]:
            q = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                q.bind((ip, 0))
                q.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 255)
                if ip:
                    q.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(ip))
                self.qs.append(q)
            except OSError as e:
                log.warning("mDNS: no puedo usar la interfaz %s: %s", ip, e)
                q.close()
        self.passive = None
        try:
            self.passive = mcast_socket(MDNS_PORT, [MDNS_GROUP])
            log.info("mDNS: escucha pasiva en UDP 5353 activa")
        except OSError as e:
            log.info("mDNS: UDP 5353 ocupado (%s); solo consultas unicast", e)

    def handle(self, data):
        recs = dns_parse(data)
        if not recs:
            return
        t = now()
        with lock:
            counters["mdns_responses"] += 1
            for name, rtype, val in recs:
                if rtype == T_PTR:
                    self.ptr.setdefault(name.lower(), set()).add(val)
                    self.seen[val.lower()] = t
                elif rtype == T_SRV:
                    self.srv[name] = val
                    self.seen[name] = t
                elif rtype == T_A:
                    self.addr[name] = val
                elif rtype == T_TXT:
                    self.txt[name] = val

    def listen(self, sock, passive=False):
        while True:
            try:
                data, _ = sock.recvfrom(9000)
                if passive and capture_covers_all():
                    continue
                self.handle(data)
            except Exception as e:
                log.debug("mDNS: paquete ignorado: %s", e)

    def query(self, names, qtype=T_PTR):
        pkt = dns_query(names, qtype)
        for q in self.qs:
            try:
                q.sendto(pkt, (MDNS_GROUP, MDNS_PORT))
            except OSError as e:
                log.warning("mDNS: error enviando consulta: %s", e)

    def resolve_missing(self):
        """Pide SRV/A que no llegaron como registros adicionales."""
        with lock:
            insts = [i for s in self.ptr.values() for i in s]
            need_srv = [i for i in insts if i.lower() not in self.srv]
            need_a = [h for (h, _p) in self.srv.values() if h.lower() not in self.addr]
        if need_srv:
            self.query(need_srv[:20], T_SRV)
        if need_a:
            self.query(list(set(need_a))[:20], T_A)

    def instances(self, service):
        out = []
        for inst in self.ptr.get(service.lower(), set()):
            li = inst.lower()
            srv = self.srv.get(li)
            if not srv:
                continue
            host, port = srv
            ip = self.addr.get(host.lower())
            if not ip:
                continue
            # DNS-SD: las instancias de un subtipo (_ravenna._sub._http._tcp) se llaman
            # "<nombre>._http._tcp.local", así que se quita el servicio base, no el subtipo.
            base = service.split("._sub.", 1)[-1]
            label = inst
            for suf in (service, base):
                if inst.lower().endswith("." + suf.lower()):
                    label = inst[: -(len(suf) + 1)]
                    break
            out.append({"instance": label, "host": host, "ip": ip, "port": port,
                        "seen": self.seen.get(li, 0), "txt": self.txt.get(li, [])})
        return out

    def run(self):
        for i, q in enumerate(self.qs):
            threading.Thread(target=self.listen, args=(q,), name="mdns-uni%d" % i, daemon=True).start()
        if self.passive:
            threading.Thread(target=self.listen, args=(self.passive, True), name="mdns-mc", daemon=True).start()
        log.info("mDNS: buscando equipos y sesiones RAVENNA cada %.0f s", MDNS_INTERVAL)
        while True:
            self.query([SVC_RAV_DEVICE, SVC_RAV_SESSION, SVC_RTSP])
            time.sleep(1.5)
            self.resolve_missing()
            time.sleep(1.5)
            self.sync()
            time.sleep(max(1, MDNS_INTERVAL - 3))

    def sync(self):
        t = now()
        with lock:
            for d in self.instances(SVC_RAV_DEVICE):
                if t - d["seen"] > DEVICE_TIMEOUT:
                    continue
                dev = devices.get(d["ip"])
                if dev is None:
                    log.info("Nuevo equipo RAVENNA '%s' (%s)", d["instance"], d["ip"])
                    dev = {"first_seen": t}
                    devices[d["ip"]] = dev
                dev.update({"name": d["instance"], "ip": d["ip"], "source": "mdns",
                            "last_seen": t, "host": re.sub(r"\.local\.?$", "", d["host"])})
            for svc in (SVC_RAV_SESSION, SVC_RTSP):
                for sdesc in self.instances(svc):
                    if t - sdesc["seen"] > STREAM_TIMEOUT:
                        continue
                    sessions_rtsp[sdesc["instance"]] = {
                        "ip": sdesc["ip"], "port": sdesc["port"], "last_seen": t}


# --------------------------------------------------------------------------- RTSP

def rtsp_describe(ip, port, session_name, timeout=3.0):
    path = "/by-name/" + urllib.parse.quote(session_name, safe="")
    url = f"rtsp://{ip}:{port}{path}"
    req = (f"DESCRIBE {url} RTSP/1.0\r\nCSeq: 1\r\nAccept: application/sdp\r\n"
           f"User-Agent: ravenna-exporter\r\n\r\n").encode()
    with socket.create_connection((ip, port), timeout=timeout) as c:
        c.sendall(req)
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = c.recv(4096)
            if not chunk:
                break
            buf += chunk
        head, _, body = buf.partition(b"\r\n\r\n")
        status = head.split(b"\r\n", 1)[0].decode(errors="replace")
        if " 200 " not in status + " ":
            raise IOError(f"{url}: {status}")
        m = re.search(rb"content-length:\s*(\d+)", head, re.I)
        clen = int(m.group(1)) if m else None
        while clen is not None and len(body) < clen:
            chunk = c.recv(4096)
            if not chunk:
                break
            body += chunk
        return body.decode("utf-8", "replace")


def rtsp_thread():
    while True:
        with lock:
            todo = [(n, s["ip"], s["port"]) for n, s in sessions_rtsp.items()
                    if now() - s["last_seen"] < STREAM_TIMEOUT]
        for name, ip, port in todo:
            try:
                sdp = rtsp_describe(ip, port, name)
                info = parse_sdp(sdp)
                if not info["name"]:
                    info["name"] = name
                with lock:
                    counters["rtsp_ok"] += 1
                    upsert_stream(info, "ravenna", ip)
            except Exception as e:
                with lock:
                    counters["rtsp_errors"] += 1
                log.debug("RTSP %s (%s:%s): %s", name, ip, port, e)
        time.sleep(RTSP_INTERVAL)


# --------------------------------------------------------------------------- limpieza

def janitor_thread():
    while True:
        time.sleep(10)
        t = now()
        with lock:
            for k in [k for k, s in ptp_sources.items() if t - s["last_seen"] > 300]:
                del ptp_sources[k]
            for k in [k for k, s in streams.items() if t - s["last_seen"] > FORGET_AFTER]:
                del streams[k]
            for k in [k for k, d in devices.items() if t - d["last_seen"] > FORGET_AFTER]:
                del devices[k]
            for k in [k for k, s in sessions_rtsp.items() if t - s["last_seen"] > FORGET_AFTER]:
                del sessions_rtsp[k]
            recompute_gm()


# --------------------------------------------------------------------------- captura directa
#
# Lee los paquetes PTP / SAP / mDNS directamente de la tarjeta de red, como tcpdump
# (BPF en macOS, AF_PACKET en Linux). Así llegan aunque el sistema no los entregue a los
# sockets UDP: p.ej. en un Mac con una tarjeta de sonido virtual RAVENNA cuyo driver se
# queda con el PTP, o detrás de un switch boundary clock. Si no hay permiso de captura,
# el exportador sigue con los sockets normales y lo vuelve a intentar cada 30 s.

CAPTURE = os.environ.get("CAPTURE", "auto").lower()       # auto | off
CAP_RETRY = 30.0

# Filtro BPF clásico: IPv4 + UDP + no fragmentado + puerto destino 319/320/9875/5353
BPF_PROG = [
    (0x28, 0, 0, 12),        # 0  ldh [12]                 ethertype
    (0x15, 0, 11, 0x0800),   # 1  jeq IPv4      ? 2 : 13
    (0x30, 0, 0, 23),        # 2  ldb [23]                 protocolo IP
    (0x15, 0, 9, 17),        # 3  jeq UDP       ? 4 : 13
    (0x28, 0, 0, 20),        # 4  ldh [20]                 flags / offset
    (0x45, 7, 0, 0x1FFF),    # 5  jset frag     ? 13 : 6
    (0xB1, 0, 0, 14),        # 6  ldxb 4*([14]&0xf)        longitud cabecera IP
    (0x48, 0, 0, 16),        # 7  ldh [x+16]               puerto UDP destino
    (0x15, 3, 0, 319),       # 8  jeq 319       ? 12 : 9
    (0x15, 2, 0, 320),       # 9  jeq 320       ? 12 : 10
    (0x15, 1, 0, SAP_PORT),  # 10 jeq 9875      ? 12 : 11
    (0x15, 0, 1, MDNS_PORT), # 11 jeq 5353      ? 12 : 13
    (0x06, 0, 0, 0x40000),   # 12 ret aceptar
    (0x06, 0, 0, 0),         # 13 ret descartar
]


def parse_frame(pkt):
    """Trama Ethernet -> (ip_origen, puerto_destino, payload UDP) o None."""
    if len(pkt) < 42:
        return None
    off = 12
    etype = struct.unpack_from("!H", pkt, off)[0]
    while etype in (0x8100, 0x88A8) and len(pkt) >= off + 6:     # VLAN
        off += 4
        etype = struct.unpack_from("!H", pkt, off)[0]
    if etype != 0x0800:
        return None
    ip = off + 2
    ihl = (pkt[ip] & 0x0F) * 4
    if pkt[ip + 9] != 17 or len(pkt) < ip + ihl + 8:
        return None
    src = socket.inet_ntoa(pkt[ip + 12:ip + 16])
    udp = ip + ihl
    dport, ulen = struct.unpack_from("!HH", pkt, udp + 2)
    end = udp + ulen if ulen >= 8 else len(pkt)
    return src, dport, bytes(pkt[udp + 8:end])


def iface_for_ip(ip):
    """Nombre de la interfaz que tiene esa IPv4 (macOS: ifconfig, Linux: ip)."""
    import subprocess
    try:
        if sys.platform == "darwin":
            out = subprocess.run(["ifconfig"], capture_output=True, text=True, timeout=5).stdout
            cur = None
            for line in out.splitlines():
                m = re.match(r"^(\S+?):\s", line)
                if m:
                    cur = m.group(1)
                elif cur and re.search(r"\binet %s\b" % re.escape(ip), line):
                    return cur
        else:
            import fcntl
            sk = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                for _idx, name in socket.if_nameindex():
                    try:
                        r = fcntl.ioctl(sk.fileno(), 0x8915, struct.pack("256s", name.encode()[:15]))  # SIOCGIFADDR
                    except OSError:
                        continue
                    if socket.inet_ntoa(r[20:24]) == ip:
                        return name
            finally:
                sk.close()
    except (OSError, subprocess.SubprocessError):
        pass
    return None


class _BpfMac:
    BIOCSBLEN = 0xC0044266
    BIOCGBLEN = 0x40044266
    BIOCSETIF = 0x8020426C
    BIOCIMMEDIATE = 0x80044270
    BIOCSETF = 0x80104267

    def __init__(self, iface):
        import ctypes
        import errno
        import fcntl
        fd, denied = None, False
        for i in range(256):
            try:
                fd = os.open("/dev/bpf%d" % i, os.O_RDONLY)
                break
            except FileNotFoundError:
                break
            except OSError as e:
                if e.errno in (errno.EACCES, errno.EPERM):
                    denied = True
                    break
                continue                   # EBUSY: está en uso, probar la siguiente
        if fd is None:
            raise PermissionError("sin permiso de captura (/dev/bpf)") if denied else \
                OSError("no hay dispositivos /dev/bpf libres")
        try:
            fcntl.ioctl(fd, self.BIOCSBLEN, struct.pack("I", 1 << 19))
            fcntl.ioctl(fd, self.BIOCSETIF, struct.pack("16s16x", iface.encode()))
            fcntl.ioctl(fd, self.BIOCIMMEDIATE, struct.pack("I", 1))
            prog = b"".join(struct.pack("=HBBI", *ins) for ins in BPF_PROG)
            self._prog = ctypes.create_string_buffer(prog, len(prog))
            fcntl.ioctl(fd, self.BIOCSETF, struct.pack("=I4xQ", len(BPF_PROG), ctypes.addressof(self._prog)))
            self.blen = struct.unpack("I", fcntl.ioctl(fd, self.BIOCGBLEN, struct.pack("I", 0)))[0]
        except OSError:
            os.close(fd)
            raise
        self.fd = fd

    def packets(self):
        while True:
            buf = os.read(self.fd, self.blen)
            off = 0
            while off + 18 <= len(buf):
                caplen, _datalen, hdrlen = struct.unpack_from("=IIH", buf, off + 8)
                yield buf[off + hdrlen:off + hdrlen + caplen]
                off += (hdrlen + caplen + 3) & ~3      # BPF_WORDALIGN (4 bytes en macOS)


class _PacketLinux:
    def __init__(self, iface):
        import ctypes
        s = socket.socket(socket.AF_PACKET, socket.SOCK_RAW, socket.htons(0x0003))
        prog = b"".join(struct.pack("=HBBI", *ins) for ins in BPF_PROG)
        self._prog = ctypes.create_string_buffer(prog, len(prog))
        s.setsockopt(socket.SOL_SOCKET, 26,   # SO_ATTACH_FILTER
                     struct.pack("=H6xQ", len(BPF_PROG), ctypes.addressof(self._prog)))
        s.bind((iface, 0))
        self.s = s

    def packets(self):
        while True:
            yield self.s.recv(65535)


class Capture:
    def __init__(self):
        self.state = {}          # iface -> {"mode", "error", "packets"}
        self.active = set()
        self.ifaces = []
        self.mdns_handler = None

    def covers_all(self):
        return bool(self.ifaces) and all(i in self.active for i in self.ifaces)

    def start(self):
        if CAPTURE == "off":
            log.info("Captura directa desactivada (CAPTURE=off): solo sockets UDP")
            return
        if not (sys.platform == "darwin" or sys.platform.startswith("linux")):
            return
        for ip in BIND_IPS:
            name = iface_for_ip(ip)
            if name and name not in self.ifaces:
                self.ifaces.append(name)
                self.state[name] = {"mode": "socket", "error": "", "packets": 0}
                threading.Thread(target=self.run, args=(name,), name="cap-" + name, daemon=True).start()
            elif not name:
                log.warning("Captura: no encuentro la interfaz de %s", ip)

    def run(self, iface):
        warned = False
        while True:
            try:
                dev = _BpfMac(iface) if sys.platform == "darwin" else _PacketLinux(iface)
            except Exception as e:
                self.state[iface].update(mode="socket", error=str(e))
                if not warned:
                    log.warning("Captura directa en %s no disponible (%s); uso sockets UDP. "
                                "Reintento cada %.0f s.", iface, e, CAP_RETRY)
                    warned = True
                time.sleep(CAP_RETRY)
                continue
            log.info("Captura directa activa en %s (PTP, SAP y mDNS leídos de la tarjeta)", iface)
            self.state[iface].update(mode="bpf" if sys.platform == "darwin" else "packet", error="")
            self.active.add(iface)
            try:
                for pkt in dev.packets():
                    r = parse_frame(pkt)
                    if not r:
                        continue
                    src, dport, payload = r
                    self.state[iface]["packets"] += 1
                    try:
                        if dport == 320:
                            handle_ptp(payload, src)
                        elif dport == SAP_PORT:
                            handle_sap(payload, src)
                        elif dport == MDNS_PORT and self.mdns_handler:
                            self.mdns_handler(payload)
                    except Exception as e:     # un paquete raro no para la captura
                        log.debug("Captura: paquete ignorado: %s", e)
            except Exception as e:
                log.warning("Captura en %s interrumpida (%s); reintento", iface, e)
            self.active.discard(iface)
            self.state[iface].update(mode="socket", error="interrumpida")
            time.sleep(5)


capture = Capture()


def capture_covers_all():
    return capture.covers_all()


# --------------------------------------------------------------------------- métricas

def esc(v):
    return str(v).replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


def labels(**kw):
    return "{" + ",".join(f'{k}="{esc(v)}"' for k, v in kw.items()) + "}"


def clock_state(st):
    """OK / MISMATCH / UNKNOWN comparando el ts-refclk del SDP con el GM real."""
    ref = st.get("ref_gm", "")
    if not ref or ref == "traceable":
        return "UNKNOWN", -1
    dom = int(st.get("ref_domain") or 0)
    gm = ptp_current_gm.get(dom)
    if not gm:
        return "NO_GM", 0
    return ("OK", 1) if norm_clock_id(gm) == norm_clock_id(ref) else ("MISMATCH", 0)


# Fabricante por los 3 primeros bytes del clock ID (OUI). Solo los que se conocen con seguridad.
CLOCK_VENDORS = {"000B72": "Lawo", "001DC1": "Audinate"}


def clock_vendor(clock_id):
    return CLOCK_VENDORS.get(norm_clock_id(clock_id)[:6].upper(), "")


def gm_name(gm_id, domain):
    """Nombre del grandmaster. Si anuncia él mismo (steps_removed=0), su nombre mDNS o IP.
    Si llega a través de un boundary clock, la IP es la del switch: se usa el fabricante del clock ID."""
    for s in ptp_sources.values():
        if s["domain"] == domain and s["gm_id"] == gm_id and s["steps_removed"] == 0:
            return name_for_ip(s["src_ip"]) or s["src_ip"], s["src_ip"]
    lname = lawo.name_for_clock(gm_id) if lawo is not None else ""
    for s in ptp_sources.values():
        if s["domain"] == domain and s["gm_id"] == gm_id:
            who = lname or clock_vendor(gm_id) or "Grandmaster"
            return "%s (vía boundary clock %s)" % (who, s["src_ip"]), ""
    return "", ""


def render_metrics():
    t = now()
    out = []

    def h(name, typ, help_):
        out.append(f"# HELP {name} {help_}")
        out.append(f"# TYPE {name} {typ}")

    with lock:
        # ---- PTP
        h("ravenna_ptp_grandmaster_info", "gauge",
          "Grandmaster PTPv2 elegido por BMCA en cada dominio (1 = activo)")
        for dom, gm in sorted(ptp_current_gm.items()):
            if not gm:
                continue
            best = min((s for s in ptp_sources.values()
                        if s["domain"] == dom and s["gm_id"] == gm
                        and t - s["last_seen"] <= PTP_TIMEOUT),
                       key=bmca_key, default=None)
            if not best:
                continue
            nm, ip = gm_name(gm, dom)
            out.append("ravenna_ptp_grandmaster_info" + labels(
                domain=dom, gm_id=gm, gm_name=nm, gm_ip=ip,
                priority1=best["priority1"], priority2=best["priority2"],
                clock_class=best["clock_class"],
                clock_accuracy=ACCURACY.get(best["clock_accuracy"], hex(best["clock_accuracy"])),
                utc_offset=best["utc_offset"]) + " 1")

        h("ravenna_ptp_grandmaster_present", "gauge", "1 si hay grandmaster en el dominio")
        for dom, gm in sorted(ptp_current_gm.items()):
            out.append(f"ravenna_ptp_grandmaster_present{labels(domain=dom)} {1 if gm else 0}")

        h("ravenna_ptp_grandmaster_changes_total", "counter", "Cambios de grandmaster detectados")
        for dom, n in sorted(ptp_gm_changes.items()):
            out.append(f"ravenna_ptp_grandmaster_changes_total{labels(domain=dom)} {n}")

        h("ravenna_ptp_announce_source_info", "gauge",
          "Relojes que emiten Announce (master / boundary clocks). Valor 1 = vigente")
        h_rows = []
        for s in ptp_sources.values():
            alive = 1 if t - s["last_seen"] <= PTP_TIMEOUT else 0
            h_rows.append("ravenna_ptp_announce_source_info" + labels(
                domain=s["domain"], clock_id=s["src_clock"], port=s["src_port"],
                source_ip=s["src_ip"], source_name=name_for_ip(s["src_ip"]),
                gm_id=s["gm_id"], priority1=s["priority1"], priority2=s["priority2"],
                clock_class=s["clock_class"], steps_removed=s["steps_removed"]) + f" {alive}")
        out.extend(sorted(h_rows))

        h("ravenna_ptp_announce_age_seconds", "gauge", "Segundos desde el último Announce")
        for s in ptp_sources.values():
            out.append("ravenna_ptp_announce_age_seconds" + labels(
                domain=s["domain"], clock_id=s["src_clock"], source_ip=s["src_ip"])
                + f" {t - s['last_seen']:.1f}")

        h("ravenna_ptp_packets_total", "counter", "Paquetes PTP recibidos en UDP 320 por versión")
        for v, n in ptp_packets.items():
            out.append(f"ravenna_ptp_packets_total{labels(version=v)} {n}")

        # ---- equipos
        h("aes67_device_info", "gauge", "Equipos RAVENNA/AES67 (1 = online, 0 = offline)")
        for d in sorted(devices.values(), key=lambda d: d["name"].lower()):
            online = 1 if t - d["last_seen"] <= DEVICE_TIMEOUT else 0
            ld = lawo_device_for_ip(d["ip"]) if d.get("source") == "ember" else None
            dips = ld.all_ips() if ld is not None else {d["ip"]}
            n_streams = sum(1 for s in streams.values() if s["origin_ip"] in dips)
            out.append("aes67_device_info" + labels(
                name=d["name"], ip=d["ip"], host=d.get("host", ""), source=d["source"],
                tx_streams=n_streams) + f" {online}")
        h("aes67_device_last_seen_seconds", "gauge", "Segundos desde que se vio el equipo")
        for d in devices.values():
            out.append("aes67_device_last_seen_seconds" + labels(name=d["name"], ip=d["ip"])
                       + f" {t - d['last_seen']:.1f}")

        # ---- streams
        h("aes67_stream_info", "gauge", "Streams AES67/RAVENNA anunciados (1 = activo, 0 = caducado)")
        h2 = []
        for st in streams.values():
            active = 1 if t - st["last_seen"] <= STREAM_TIMEOUT else 0
            cs, _ = clock_state(st)
            h2.append("aes67_stream_info" + labels(
                name=st["name"], sender=name_for_ip(st["origin_ip"]) or st["origin_ip"],
                origin_ip=st["origin_ip"], mcast=st["mcast"], port=st["port"],
                encoding=st["encoding"], rate=st["rate"], channels=st["channels"],
                ptime=st["ptime"], ref_gm=st["ref_gm"], ref_domain=st["ref_domain"],
                clock=cs, discovery="+".join(sorted(st["sources"]))) + f" {active}")
        out.extend(sorted(h2))

        h("aes67_stream_clock_match", "gauge",
          "1 = el stream referencia al grandmaster real, 0 = distinto/sin GM, -1 = desconocido")
        for st in streams.values():
            if t - st["last_seen"] > STREAM_TIMEOUT:
                continue
            _, v = clock_state(st)
            out.append("aes67_stream_clock_match" + labels(
                name=st["name"], origin_ip=st["origin_ip"], mcast=st["mcast"]) + f" {v}")

        h("aes67_stream_last_seen_seconds", "gauge", "Segundos desde el último anuncio del stream")
        for st in streams.values():
            out.append("aes67_stream_last_seen_seconds" + labels(
                name=st["name"], origin_ip=st["origin_ip"]) + f" {t - st['last_seen']:.1f}")

        # ---- totales
        h("aes67_devices_online", "gauge", "Equipos online")
        out.append(f"aes67_devices_online {sum(1 for d in devices.values() if t - d['last_seen'] <= DEVICE_TIMEOUT)}")
        h("aes67_streams_active", "gauge", "Streams activos")
        out.append(f"aes67_streams_active {sum(1 for s in streams.values() if t - s['last_seen'] <= STREAM_TIMEOUT)}")
        h("aes67_exporter_events_total", "counter", "Contadores internos del exportador")
        for k, v in counters.items():
            out.append(f"aes67_exporter_events_total{labels(event=k)} {v}")
        h("ravenna_capture_info", "gauge",
          "Cómo se leen PTP/SAP/mDNS en cada interfaz: 1 = captura directa, 0 = solo sockets UDP")
        for ifc, st in sorted(capture.state.items()):
            out.append("ravenna_capture_info" + labels(iface=ifc, mode=st["mode"], error=st["error"])
                       + " %d" % (1 if ifc in capture.active else 0))
        h("ravenna_capture_packets_total", "counter", "Paquetes PTP/SAP/mDNS leídos por captura directa")
        for ifc, st in sorted(capture.state.items()):
            out.append("ravenna_capture_packets_total" + labels(iface=ifc) + " %d" % st["packets"])
        render_lawo(out, h)
        h("aes67_exporter_uptime_seconds", "gauge", "Tiempo en marcha del exportador")
        out.append(f"aes67_exporter_uptime_seconds {t - START:.0f}")
    return "\n".join(out) + "\n"


def lawo_on_device(ip, name, product):
    ld = lawo_device_for_ip(ip)
    others = (ld.all_ips() - {ip}) if ld is not None else set()
    with lock:
        for o in others:
            if o in devices and devices[o].get("name") == o:
                del devices[o]
        d = devices.get(ip)
        if d is None:
            log.info("Nuevo equipo Lawo '%s' (%s, %s)", name, product, ip)
            d = devices[ip] = {"first_seen": now()}
        d.update({"name": name, "ip": ip, "source": "ember", "host": product, "last_seen": now()})


def lawo_on_sdp(sdp, sender_ip):
    info = parse_sdp(sdp)
    if not info["mcast"]:
        return
    with lock:
        upsert_stream(info, "ember", sender_ip)


def render_lawo(out, h):
    """Métricas de los equipos Lawo leídos por Ember+ (se llama con `lock` tomado)."""
    if lawo is None:
        return
    t = now()
    devs = lawo.snapshot()
    h("lawo_device_info", "gauge", "Equipos Lawo por Ember+ (1 = conectado)")
    for d in devs:
        i = d.ident()
        out.append("lawo_device_info" + labels(
            name=d.name, product=i["product"], version=i["version"], serial=i["serial"], ip=d.ip,
            ips=",".join(sorted(d.all_ips())), port=d.port) + " %d" % (1 if d.connected else 0))
    h("lawo_ptp_sync", "gauge",
      "PTP de cada equipo Lawo: 1 = sincronizado con el grandmaster de la red, 0 = no, -1 = desconocido")
    h_off = []
    h_ports = []
    for d in devs:
        if not d.connected:
            continue
        dom = 0
        try:
            dom = int(d.vals.get("ptp/config/domain_number", 0))
        except (TypeError, ValueError):
            pass
        p = d.ptp(ptp_current_gm.get(dom))
        gm_label = (lawo.name_for_clock(p["gm_id"]) or clock_vendor(p["gm_id"])) if p["gm_id"] else ""
        out.append("lawo_ptp_sync" + labels(device=d.name, mode=p["mode"], gm_id=p["gm_id"],
                                            gm_name=gm_label, detail=p["detail"]) + " %d" % p["ok"])
        if p["offset_s"] is not None:
            h_off.append("lawo_ptp_offset_seconds" + labels(device=d.name) + " %.9f" % p["offset_s"])
        for pt in p["ports"]:
            h_ports.append("lawo_ptp_port_state" + labels(
                device=d.name, port=pt["port"], state=pt["state_name"], gm_id=pt["gm_id"],
                master_ip=pt["master_ip"]) + " %d" % pt["state"])
    h("lawo_ptp_offset_seconds", "gauge", "Desviación PTP que informa el equipo Lawo")
    out.extend(h_off)
    h("lawo_ptp_port_state", "gauge", "Estado PTP de cada puerto (6 = MASTER, 9 = SLAVE, 3 = DISABLED)")
    out.extend(h_ports)
    h("lawo_link_up", "gauge", "Enlace de cada puerto de red del equipo Lawo (1 = con enlace)")
    for d in devs:
        if d.connected:
            for l in d.links():
                out.append("lawo_link_up" + labels(device=d.name, iface=l["iface"], ip=l["ip"], speed=l["speed"],
                                                   switch=l["switch"], switch_port=l["switch_port"],
                                                   vlan=l["vlan"]) + " %d" % l["up"])
    h("lawo_alarm", "gauge", "Alarmas activas del equipo Lawo (valor = severidad)")
    h_cnt = []
    for d in devs:
        if not d.connected:
            continue
        al = d.alarms()
        for a in al:
            out.append("lawo_alarm" + labels(device=d.name, alarm=a["alarm"], detail=a["detail"])
                       + " %d" % a["severity"])
        h_cnt.append("lawo_alarms_active" + labels(device=d.name) + " %d" % len(al))
    h("lawo_alarms_active", "gauge", "Número de alarmas activas por equipo Lawo")
    out.extend(h_cnt)
    h("lawo_scan_age_seconds", "gauge", "Segundos desde la última búsqueda de equipos Lawo")
    out.append("lawo_scan_age_seconds %.0f" % ((t - lawo.last_scan) if lawo.last_scan else -1))


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path.startswith("/metrics"):
            body = render_metrics().encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; version=0.0.4; charset=utf-8")
        else:
            body = b'<h3>RAVENNA / AES67 exporter</h3><a href="/metrics">/metrics</a>'
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


def main():
    log.info("RAVENNA/AES67 exporter — interfaces %s, métricas en :%d",
             ", ".join(BIND_IPS) or "por defecto", METRICS_PORT)
    if not BIND_IPS:
        log.warning("BIND_IPS no definido: el multicast usará la interfaz por defecto.")
    threading.Thread(target=ptp_thread, name="ptp", daemon=True).start()
    threading.Thread(target=sap_thread, name="sap", daemon=True).start()
    browser = MdnsBrowser()
    capture.mdns_handler = browser.handle
    threading.Thread(target=browser.run, name="mdns", daemon=True).start()
    capture.start()
    global lawo
    try:
        import lawo_ember
        lawo = lawo_ember.LawoMonitor(BIND_IPS, on_device=lawo_on_device, on_sdp=lawo_on_sdp)
        lawo.start()
    except Exception as e:      # noqa  (p.ej. falta emberplus.py en una instalación antigua)
        log.warning("Equipos Lawo por Ember+ no disponibles: %s", e)
    threading.Thread(target=rtsp_thread, name="rtsp", daemon=True).start()
    threading.Thread(target=janitor_thread, name="janitor", daemon=True).start()
    ThreadingHTTPServer(("", METRICS_PORT), Handler).serve_forever()


if __name__ == "__main__":
    main()
