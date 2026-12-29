"""
Descubrimiento automático de receptores / IEM en la red. Solo LEE (preguntas de
identificación), no cambia nada en los equipos.

Métodos:
  1. mDNS / DNS-SD   : _ssc._udp (Sennheiser EW-DX, D6000, SpeechLine) y
                       _ssc-https._tcp (EW-DX firmware >= 4)
  2. Shure SLP       : escucha pasiva del multicast 239.255.254.253:8427
  3. Barrido TCP     : puerto 2202 (Shure command strings) y 9000 (Ember+)
  4. Sondeo UDP      : SSC v1 (45 y 6970) y Sennheiser G4 (53212)
Después se identifica cada equipo (modelo, nombre) con su propio protocolo.

El barrido solo se hace en subredes de hasta /22 (1022 IPs) salvo que se pida.
"""
import concurrent.futures as cf
import ipaddress
import json
import logging
import random
import re
import select
import socket
import struct
import subprocess
import sys
import time

log = logging.getLogger("discovery")

SHURE_PORT, EMBER_PORT = 2202, 9000
SSC_PORTS = (45, 6970)
G4_PORT = 53212
SLP_GROUP, SLP_PORT = "239.255.254.253", 8427
MDNS_GROUP, MDNS_PORT = "224.0.0.251", 5353
MDNS_SERVICES = ("_ssc._udp.local", "_ssc-https._tcp.local")


# ---------------------------------------------------------------------------
# Interfaces de red
# ---------------------------------------------------------------------------
def wifi_devices():
    """Nombres de interfaz Wi-Fi en macOS (p.ej. en0)."""
    try:
        out = subprocess.run(["networksetup", "-listallhardwareports"], capture_output=True,
                             text=True, timeout=5).stdout
        return set(re.findall(r"Hardware Port: (?:Wi-Fi|AirPort)\s*\nDevice: (\S+)", out))
    except (OSError, subprocess.SubprocessError):
        return set()


def local_networks(include_wifi=False):
    """Devuelve [(ip, IPv4Network)] de las interfaces activas (macOS y Linux). Sin Wi-Fi por defecto."""
    if sys.platform.startswith("win"):
        return _windows_networks(include_wifi)
    nets = []
    skip = set() if include_wifi else wifi_devices()
    try:
        out = subprocess.run(["ifconfig"], capture_output=True, text=True, timeout=5).stdout
        iface = ""
        for line in out.splitlines():
            m = re.match(r"^([A-Za-z0-9.]+):", line)
            if m:
                iface = m.group(1)
                continue
            m = re.search(r"inet (\d+\.\d+\.\d+\.\d+) netmask (0x[0-9a-fA-F]+|\d+\.\d+\.\d+\.\d+)", line)
            if not m or iface in skip or iface.startswith(("utun", "bridge", "vmnet", "docker")):
                continue
            ip, mask = m.group(1), m.group(2)
            if mask.startswith("0x"):
                mask = socket.inet_ntoa(struct.pack(">I", int(mask, 16)))
            nets.append((ip, ipaddress.ip_network("%s/%s" % (ip, mask), strict=False)))
    except (OSError, subprocess.SubprocessError):
        pass
    if not nets and not sys.platform.startswith("darwin"):
        try:
            out = subprocess.run(["ip", "-4", "-o", "addr"], capture_output=True, text=True, timeout=5).stdout
            for m in re.finditer(r"\d+: (\S+)\s+inet (\d+\.\d+\.\d+\.\d+)/(\d+)", out):
                if m.group(1).startswith(("wl", "docker", "br-", "veth")):
                    continue
                nets.append((m.group(2), ipaddress.ip_network("%s/%s" % (m.group(2), m.group(3)), strict=False)))
        except (OSError, subprocess.SubprocessError):
            pass
    return [(ip, n) for ip, n in nets if not ip.startswith("127.")]


def _windows_networks(include_wifi=False):
    """Windows: adaptadores activos con IPv4 (sin Wi-Fi por defecto)."""
    ps = ("Get-NetIPAddress -AddressFamily IPv4 | ForEach-Object { $a = Get-NetAdapter -InterfaceIndex "
          "$_.InterfaceIndex -ErrorAction SilentlyContinue; if ($a -and $a.Status -eq 'Up') { "
          "$_.IPAddress + '|' + $_.PrefixLength + '|' + $a.MediaType } }")
    nets = []
    try:
        out = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps],
                             capture_output=True, text=True, timeout=15).stdout
    except (OSError, subprocess.SubprocessError):
        return nets
    for line in out.splitlines():
        parts = line.strip().split("|")
        if len(parts) != 3:
            continue
        ip, plen, media = parts
        if not include_wifi and "802.11" in media:
            continue
        try:
            nets.append((ip, ipaddress.ip_network("%s/%s" % (ip, plen), strict=False)))
        except ValueError:
            pass
    return [(ip, n) for ip, n in nets if not ip.startswith("127.")]


def hosts_of(networks, max_prefix=22):
    hosts = []
    for net in networks:
        if net.prefixlen < max_prefix:
            log.info("subred %s demasiado grande para barrer (usa --max-prefix o --subnet)", net)
            continue
        hosts.extend(str(h) for h in (net.hosts() if net.num_addresses > 2 else net))
    return hosts


# ---------------------------------------------------------------------------
# mDNS (consulta "legacy unicast": respondemos desde un puerto efímero)
# ---------------------------------------------------------------------------
def _dns_name(name):
    out = b""
    for part in name.strip(".").split("."):
        b = part.encode()
        out += bytes([len(b)]) + b
    return out + b"\x00"


def _read_name(data, pos, depth=0):
    labels = []
    jumped, end = False, pos
    while pos < len(data) and depth < 20:
        n = data[pos]
        if n == 0:
            pos += 1
            break
        if n & 0xC0 == 0xC0:
            ptr = ((n & 0x3F) << 8) | data[pos + 1]
            if not jumped:
                end = pos + 2
            jumped, pos, depth = True, ptr, depth + 1
            continue
        labels.append(data[pos + 1:pos + 1 + n].decode("utf-8", "replace"))
        pos += 1 + n
    return ".".join(labels), (end if jumped else pos)


def parse_dns(data):
    recs = []
    try:
        _, _, qd, an, ns, ar = struct.unpack(">HHHHHH", data[:12])
        pos = 12
        for _ in range(qd):
            _, pos = _read_name(data, pos)
            pos += 4
        for _ in range(an + ns + ar):
            name, pos = _read_name(data, pos)
            rtype, _cls, _ttl, rdlen = struct.unpack(">HHIH", data[pos:pos + 10])
            pos += 10
            rd = data[pos:pos + rdlen]
            if rtype == 12:
                recs.append(("PTR", name, _read_name(data, pos)[0]))
            elif rtype == 33:
                port = struct.unpack(">H", rd[4:6])[0]
                recs.append(("SRV", name, (port, _read_name(data, pos + 6)[0])))
            elif rtype == 1 and rdlen == 4:
                recs.append(("A", name, socket.inet_ntoa(rd)))
            pos += rdlen
    except (struct.error, IndexError):
        pass
    return recs


def mdns_query(local_ips, services=MDNS_SERVICES, wait=2.5):
    """Devuelve {ip: [(servicio, instancia, puerto)]}"""
    q = struct.pack(">HHHHHH", random.randint(1, 65535), 0, len(services), 0, 0, 0)
    for s in services:
        q += _dns_name(s) + struct.pack(">HH", 12, 0x8001)       # PTR, IN + bit QU
    found = {}
    socks = []
    for ip in local_ips:
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(ip))
            s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 1)
            s.bind((ip, 0))
            s.sendto(q, (MDNS_GROUP, MDNS_PORT))
            socks.append(s)
        except OSError as e:
            log.debug("mDNS en %s: %s", ip, e)
    end = time.time() + wait
    while socks and time.time() < end:
        r, _, _ = select.select(socks, [], [], max(0.0, end - time.time()))
        for s in r:
            try:
                data, (src, _) = s.recvfrom(9000)
            except OSError:
                continue
            recs = parse_dns(data)
            srv = {n: v for t, n, v in recs if t == "SRV"}
            addr = {n: v for t, n, v in recs if t == "A"}
            for t, n, v in recs:
                if t == "PTR" and any(n.rstrip(".").endswith(sv) for sv in services):
                    port, target = srv.get(v, (None, None))
                    ip = addr.get(target, src)
                    found.setdefault(ip, []).append((n.rstrip("."), v.split(".")[0], port))
    for s in socks:
        s.close()
    return found


# ---------------------------------------------------------------------------
# Shure SLP pasivo
# ---------------------------------------------------------------------------
def shure_slp_listen(local_ips, wait=6.0):
    """IPs que emiten en el multicast de descubrimiento de Shure."""
    seen = {}
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if hasattr(socket, "SO_REUSEPORT"):
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
        s.bind(("", SLP_PORT))
        for ip in local_ips:
            try:
                s.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP,
                             socket.inet_aton(SLP_GROUP) + socket.inet_aton(ip))
            except OSError:
                pass
    except OSError as e:
        log.info("no puedo escuchar SLP 8427 (%s); sigo con el barrido", e)
        return seen
    mine = set(local_ips)
    end = time.time() + wait
    while time.time() < end:
        r, _, _ = select.select([s], [], [], max(0.0, end - time.time()))
        if not r:
            break
        try:
            data, (src, _) = s.recvfrom(9000)
        except OSError:
            break
        if src in mine:
            continue
        txt = data.decode("latin-1")
        m = re.search(r"service:([A-Za-z0-9._-]+)", txt)
        seen[src] = m.group(1) if m else "slp"
    s.close()
    return seen


# ---------------------------------------------------------------------------
# Barridos
# ---------------------------------------------------------------------------
def tcp_open(host, port, timeout=0.4):
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def tcp_sweep(hosts, ports, workers=128, timeout=0.4):
    found = set()
    with cf.ThreadPoolExecutor(max_workers=workers) as ex:
        futs = {ex.submit(tcp_open, h, p, timeout): (h, p) for h in hosts for p in ports}
        for f in cf.as_completed(futs):
            if f.result():
                found.add(futs[f])
    return found


def udp_probe(hosts, port, payload, wait=1.5, match=None):
    """Envía 'payload' a todos los hosts y devuelve {ip: respuesta}."""
    res = {}
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("", 0))
    for h in hosts:
        try:
            s.sendto(payload, (h, port))
        except OSError:
            pass
    end = time.time() + wait
    while time.time() < end:
        r, _, _ = select.select([s], [], [], max(0.0, end - time.time()))
        if not r:
            break
        try:
            data, (src, sport) = s.recvfrom(65535)
        except OSError:
            continue
        if match is None or match(data):
            res[src] = data
    s.close()
    return res


# ---------------------------------------------------------------------------
# Identificación
# ---------------------------------------------------------------------------
def identify_shure(host, port=SHURE_PORT):
    info = {}
    try:
        with socket.create_connection((host, port), timeout=1.5) as s:
            s.sendall(b"< GET MODEL >\r\n< GET DEVICE_ID >\r\n")
            s.settimeout(0.3)
            buf, end = "", time.time() + 1.5
            while time.time() < end and not ("MODEL" in buf and "DEVICE_ID" in buf):
                try:
                    d = s.recv(4096)
                except socket.timeout:
                    continue
                if not d:
                    break
                buf += d.decode("latin-1")
            m = re.search(r"REP(?:ORT)?\s+MODEL\s+\{?([^}>]*)", buf)
            if m:
                info["model"] = m.group(1).strip()
            m = re.search(r"REP(?:ORT)?\s+DEVICE_ID\s+\{?([^}>]*)", buf)
            if m:
                info["id"] = m.group(1).strip()
    except OSError:
        pass
    return info


def identify_ember(host, port=EMBER_PORT):
    from drivers.emberplus import EmberConsumer
    names = []
    c = EmberConsumer(host, port, subscribe_streams=False)
    try:
        c.connect(timeout=2)
        end = time.time() + 2.5
        while time.time() < end:
            c.poll()
            tops = [e for p, e in c.elements.items() if len(p) == 1]
            if tops and any(len(p) == 2 for p in c.elements):
                break
        for p, e in sorted(c.elements.items()):
            if len(p) <= 2:
                names.append(e.identifier)
                d = e.f.get("description")
                if isinstance(d, str) and d.strip() and len(p) == 1:
                    names.insert(0, d.strip())      # Wisycom: raíz "root" con descripción "MRK980"
    except (OSError, ConnectionError):
        pass
    finally:
        c.close()
    return names


SSC_IDENT = json.dumps({"device": {"identity": {"product": None, "serial": None}, "name": None}}).encode()


def _ssc_product(data):
    try:
        d = json.loads(data.decode("utf-8", "replace"))
        dev = d.get("device") or {}
        return (dev.get("identity") or {}).get("product"), dev.get("name")
    except (ValueError, AttributeError):
        return None, None


# ---------------------------------------------------------------------------
def discover(subnets=None, listen=6.0, max_prefix=22, extra_hosts=None, quiet=False, include_wifi=False):
    """
    Devuelve una lista de configuraciones de equipo listas para config.json.
    subnets: lista de redes "10.17.197.0/24" (por defecto, las de las interfaces).
    """
    say = (lambda *a: None) if quiet else (lambda *a: print(*a, file=sys.stderr))
    ifaces = local_networks(include_wifi)
    local_ips = [ip for ip, _ in ifaces]
    if subnets:
        nets = [ipaddress.ip_network(s, strict=False) for s in subnets]
    else:
        # Una red con máscara muy grande (192.168.0.0/16, 10.0.0.0/8...) no se barre entera: se barre
        # el /24 donde está el ordenador, que es donde suelen estar los receptores. (mDNS y los
        # anuncios multicast de Shure siguen viendo toda la red.)
        nets = []
        for ip, n in ifaces:
            if n.prefixlen < max_prefix:
                n24 = ipaddress.ip_network("%s/24" % ip, strict=False)
                log.info("red %s muy grande: barro %s (alrededor de %s)", n, n24, ip)
                n = n24
            if n not in nets:
                nets.append(n)
    hosts = hosts_of(nets, max_prefix)
    for h in extra_hosts or []:
        if h not in hosts:
            hosts.append(h)
    say("Interfaces: %s" % ", ".join("%s (%s)" % (ip, n) for ip, n in ifaces) or "ninguna")
    say("Redes a revisar: %s  ·  %d IPs" % (", ".join(str(n) for n in nets), len(hosts)))

    found = {}      # (vendor, protocolo, host) -> cfg

    def add(cfg):
        key = (cfg["vendor"], cfg.get("protocol", ""), cfg["host"])
        if key not in found:
            found[key] = cfg
        else:
            for k, v in cfg.items():
                found[key].setdefault(k, v)

    # 1) mDNS
    say("· mDNS (Sennheiser)...")
    for ip, items in mdns_query(local_ips or ["0.0.0.0"]).items():
        for svc, inst, port in items:
            cfg = {"vendor": "sennheiser", "host": ip, "name": inst,
                   "protocol": "ssc2" if "https" in svc else "ssc1"}
            if port and port not in (45, 443):
                cfg["port"] = port
            if cfg["protocol"] == "ssc2":
                cfg["password"] = "CAMBIAR"
            add(cfg)

    # 2) Shure SLP (en paralelo con los barridos)
    slp_result = {}
    with cf.ThreadPoolExecutor(max_workers=2) as ex:
        slp_f = ex.submit(shure_slp_listen, local_ips, listen) if local_ips else None
        # 3) barrido TCP
        say("· barrido TCP 2202 (Shure) y 9000 (Ember+)...")
        tcp = tcp_sweep(hosts, (SHURE_PORT, EMBER_PORT)) if hosts else set()
        # 4) sondeo UDP SSC v1 y G4
        say("· sondeo UDP SSC (45/6970) y G4 (53212)...")
        ssc = {}
        for p in SSC_PORTS:
            for ip, data in udp_probe(hosts, p, SSC_IDENT, match=lambda d: d[:1] == b"{").items():
                ssc.setdefault(ip, (p, data))
        g4 = udp_probe(hosts, G4_PORT, b"Name\r", match=lambda d: d.startswith(b"Name"))
        if slp_f:
            say("· escuchando anuncios Shure (%.0f s)..." % listen)
            slp_result = slp_f.result()

    for ip, (p, data) in ssc.items():
        prod, name = _ssc_product(data)
        cfg = {"vendor": "sennheiser", "protocol": "ssc1", "host": ip, "model": prod or "",
               "name": name or prod or ip}
        if p != 45:
            cfg["port"] = p
        add(cfg)
    for ip, data in g4.items():
        nm = data.decode("latin-1").strip()[4:].strip()
        add({"vendor": "sennheiser", "protocol": "g4", "host": ip, "name": nm or "G4-" + ip.split(".")[-1]})

    shure_hosts = {h for h, p in tcp if p == SHURE_PORT} | set(slp_result)
    say("· identificando %d Shure y %d Ember+..." % (len(shure_hosts), sum(1 for _, p in tcp if p == EMBER_PORT)))
    with cf.ThreadPoolExecutor(max_workers=16) as ex:
        sh = {h: ex.submit(identify_shure, h) for h in shure_hosts}
        em = {h: ex.submit(identify_ember, h) for h, p in tcp if p == EMBER_PORT}
        for h, f in sh.items():
            info = f.result()
            if not info and (h, SHURE_PORT) not in tcp:
                # Anuncia Shure por SLP pero no contesta en 2202: suele ser la IP de Dante de un
                # Axient (AD4/ADTQ). Los datos van por su interfaz de control.
                log.info("Shure en %s (%s) no contesta en el puerto 2202: ¿IP de Dante? "
                         "Usa la IP de la interfaz de control", h, slp_result.get(h, "tcp"))
                continue
            model = info.get("model", "")
            cfg = {"vendor": "shure", "host": h, "model": model,
                   "name": info.get("id") or "%s-%s" % (model or "SHURE", h.split(".")[-1])}
            from drivers.shure import classify
            if model and classify(model)[0] == "unknown":
                cfg["enabled"] = False      # p.ej. un cargador SBRC: no es un receptor ni un IEM
                cfg["_nota"] = "Shure %s: no es un receptor ni un IEM conocido" % model
            add(cfg)
        for h, f in em.items():
            names = f.result()
            text = " ".join(names)
            wisy = re.search(r"MRK|MTK|MTP|MCR|wisy", text, re.I)
            cfg = {"vendor": "wisycom" if wisy else "emberplus", "host": h, "port": EMBER_PORT,
                   "name": (names[0] if names else "EMBER") + "-" + h.split(".")[-1],
                   "ember_root": names[:6]}
            if not wisy:
                cfg["enabled"] = False      # p.ej. un Lawo: no es inalámbrico
                cfg["_nota"] = "Ember+ que no parece Wisycom (¿Lawo u otro?). Pon enabled:true si es un inalámbrico."
            add(cfg)

    out = sorted(found.values(), key=lambda c: (c["vendor"], tuple(int(x) for x in c["host"].split("."))))
    # nombres únicos
    used = set()
    for c in out:
        n = re.sub(r"[^\w.-]+", "-", c["name"]).strip("-") or c["host"]
        base, i = n, 2
        while n in used:
            n = "%s-%d" % (base, i)
            i += 1
        used.add(n)
        c["name"] = n
    return out
