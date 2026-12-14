"""
Equipos Lawo por Ember+ para el monitor RAVENNA/AES67 (A__UHD Core, PowerCore, ...).

Muchos cores Lawo no anuncian sus streams por SAP ni mDNS (se configuran desde la consola o
HOME/VSM), así que el monitor les pregunta directamente por Ember+:

  * Busca en la red de cada adaptador (BIND_IPS) equipos con Ember+ en TCP 9000/9001.
  * Se queda solo con los Lawo (identity/company) y une las varias IPs de un mismo equipo.
  * Lee solo las ramas útiles del árbol (no las matrices): identidad, PTP, enlaces de red,
    alarmas y la lista de streams RAVENNA con su SDP.
  * Solo LEE: no cambia nada en los equipos.

Variables de entorno:
  LAWO_SCAN            auto (por defecto) | off
  LAWO_HOSTS           IPs fijas además de la búsqueda: "10.17.197.181,10.17.197.186:9001"
  LAWO_SCAN_INTERVAL   segundos entre búsquedas (300)
"""
import ipaddress
import json
import logging
import os
import re
import socket
import struct
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor

try:                                        # app (PyInstaller): wireless/exporter está en el path
    from drivers import emberplus as ep
except ImportError:
    try:                                    # servicio: emberplus.py copiado junto a este fichero
        import emberplus as ep
    except ImportError:                     # repositorio
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                        "..", "..", "wireless", "exporter", "drivers"))
        import emberplus as ep

log = logging.getLogger("lawo")

EMBER_PORTS = (9000, 9001)
SCAN = os.environ.get("LAWO_SCAN", "auto").lower()
SCAN_INTERVAL = float(os.environ.get("LAWO_SCAN_INTERVAL", "300"))
FIXED = [x.strip() for x in os.environ.get("LAWO_HOSTS", "").split(",") if x.strip()]
REWALK = 600.0          # releer el árbol cada 10 min (streams nuevos)
MAX_SCAN_HOSTS = 1024   # redes más grandes: solo la /24 del adaptador

# Ramas que se leen. "*" = un nivel cualquiera, "**" = todo lo que cuelga.
WANT = [
    # A__UHD Core (y otros "nodectrl" de Lawo)
    "identity/**",
    "system",                               # solo sus parámetros directos (hostname)
    "system/interfaces/*/status",
    "system/interfaces/*/lldp/**",
    "system/alarm/**",
    "ptp/status/**",
    "ptp/config",
    "sync/main/status",
    # PowerCore
    "PowerCore/identity",
    "PowerCore/System/System States",
    "PowerCore/System/Sync/**",
    "PowerCore/RAVENNA/PTP/**",
    "PowerCore/RAVENNA/Remote Streams/**",
]

PTP_STATES = {1: "INITIALIZING", 2: "FAULTY", 3: "DISABLED", 4: "LISTENING", 5: "PRE_MASTER",
              6: "MASTER", 7: "PASSIVE", 8: "UNCALIBRATED", 9: "SLAVE"}


# --------------------------------------------------------------------------- Ember+ filtrado

class FilteredConsumer(ep.EmberConsumer):
    """EmberConsumer que solo recorre las ramas de WANT (los árboles Lawo tienen >20.000 nodos)."""

    def __init__(self, *a, **kw):
        kw.setdefault("max_elements", 15000)
        kw.setdefault("subscribe_streams", False)
        super().__init__(*a, **kw)
        self.patterns = [p.split("/") for p in WANT]

    def wanted(self, path):
        ids = self.id_path(path).split("/")
        for pat in self.patterns:
            ok = True
            for i, seg in enumerate(ids):
                if i >= len(pat):
                    ok = False
                    break
                if pat[i] == "**":
                    break
                if pat[i] != "*" and pat[i] != seg:
                    ok = False
                    break
            if ok:
                return True
        return False

    def _walk_more(self):
        self.pending = [p for p in self.pending if self.wanted(p)]
        super()._walk_more()

    def values(self):
        """{ruta_por_identificadores: valor} de todos los parámetros leídos."""
        out = {}
        for path, el in list(self.elements.items()):
            if el.kind != "param":
                continue
            v, label = self.display_value(el)
            out[self.id_path(path)] = label if label is not None else v
        return out


# --------------------------------------------------------------------------- utilidades

def _netmask(ip):
    """Máscara de la interfaz que tiene esa IP (macOS: ifconfig, Linux: ioctl)."""
    try:
        if sys.platform == "darwin":
            out = subprocess.run(["ifconfig"], capture_output=True, text=True, timeout=5).stdout
            m = re.search(r"inet %s netmask (0x[0-9a-f]+)" % re.escape(ip), out)
            if m:
                return socket.inet_ntoa(struct.pack("!I", int(m.group(1), 16)))
        elif sys.platform.startswith("linux"):
            import fcntl
            sk = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                for _i, name in socket.if_nameindex():
                    try:
                        a = fcntl.ioctl(sk.fileno(), 0x8915, struct.pack("256s", name.encode()[:15]))
                        if socket.inet_ntoa(a[20:24]) != ip:
                            continue
                        m = fcntl.ioctl(sk.fileno(), 0x891B, struct.pack("256s", name.encode()[:15]))
                        return socket.inet_ntoa(m[20:24])
                    except OSError:
                        continue
            finally:
                sk.close()
    except (OSError, subprocess.SubprocessError):
        pass
    return "255.255.255.0"


def subnet_hosts(ip):
    net = ipaddress.ip_network("%s/%s" % (ip, _netmask(ip)), strict=False)
    if net.num_addresses > MAX_SCAN_HOSTS + 2:
        net = ipaddress.ip_network("%s/24" % ip, strict=False)
    return [str(h) for h in net.hosts() if str(h) != ip]


def port_open(ip, port, timeout=0.4):
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        return s.connect_ex((ip, port)) == 0
    except OSError:
        return False
    finally:
        s.close()


def parse_time_us(txt):
    """'+0.031 us' / '-12 ns' / '0.5 ms' -> segundos."""
    m = re.match(r"\s*([+-]?[0-9.]+)\s*(ns|us|µs|ms|s)?", str(txt or ""))
    if not m:
        return None
    v = float(m.group(1))
    return v * {"ns": 1e-9, "us": 1e-6, "µs": 1e-6, "ms": 1e-3, "s": 1.0}.get(m.group(2) or "us", 1e-6)


def norm_id(s):
    return re.sub(r"[^0-9a-f]", "", str(s or "").lower())


# --------------------------------------------------------------------------- equipo

class LawoDevice(object):
    def __init__(self, ip, port):
        self.ip, self.port = ip, port
        self.ips = {ip}
        self.cons = None
        self.vals = {}
        self.connected = False
        self.last_ok = 0.0
        self.key = None
        self.error = ""

    # ---- identidad
    def ident(self):
        v = self.vals
        if "PowerCore/identity/product" in v:
            return {"company": v.get("PowerCore/identity/company", ""),
                    "product": v.get("PowerCore/identity/product", ""),
                    "version": v.get("PowerCore/identity/version", ""),
                    "serial": v.get("PowerCore/identity/serial", ""),
                    "name": v.get("PowerCore/identity/role") or "PowerCore"}
        return {"company": v.get("identity/company", ""),
                "product": v.get("identity/product", ""),
                "version": v.get("identity/version", ""),
                "serial": v.get("identity/serial", ""),
                "name": v.get("system/hostname") or v.get("identity/role") or v.get("identity/product", "")}

    @property
    def name(self):
        i = self.ident()
        return i["name"] or self.ip

    def own_clock_id(self):
        return self.vals.get("ptp/status/clock/status/clock_id", "")

    def all_ips(self):
        """IPs del equipo según su propio árbol (A__UHD: system/interfaces/*/status/addresses)."""
        ips = set(self.ips)
        for k, v in self.vals.items():
            if k.startswith("system/interfaces/") and k.endswith("/status/addresses"):
                try:
                    for a in json.loads(v) if isinstance(v, str) else []:
                        ips.add(a.split("/")[0])
                except (ValueError, AttributeError):
                    pass
        ips.discard("0.0.0.0")
        return ips

    # ---- PTP
    def ptp(self, current_gm):
        """-> dict(mode, gm_id, ok(1/0/-1), detail, offset_s, ports[])"""
        v = self.vals
        out = {"mode": "", "gm_id": "", "ok": -1, "detail": "", "offset_s": None, "ports": []}
        if "PowerCore/RAVENNA/PTP/Global Data/Grandmaster Clock ID" in v:
            g = "PowerCore/RAVENNA/PTP/"
            out["mode"] = str(v.get(g + "Global Data/PTP Mode", ""))
            out["gm_id"] = str(v.get(g + "Global Data/Grandmaster Clock ID", ""))
            stab = str(v.get(g + "Slave-Only Engine/Stability", ""))
            stat = str(v.get(g + "Slave-Only Engine/Status", ""))
            out["detail"] = "%s · %s · vía %s" % (stat, stab, v.get(g + "Global Data/Active Clock IP Address", "?"))
            out["offset_s"] = parse_time_us(v.get(g + "Slave-Only Engine/Time Difference"))
            locked = stab.lower() == "stable" or out["mode"].lower().startswith("master")
            out["ok"] = 1 if locked else 0
        elif any(k.startswith("ptp/status/ports/") for k in v):
            own = norm_id(self.own_clock_id())
            gms, states = set(), []
            for k, val in v.items():
                m = re.match(r"ptp/status/ports/([^/]+)/status/port_state$", k)
                if not m:
                    continue
                port = m.group(1)
                try:
                    st = int(val)
                except (TypeError, ValueError):
                    st = 0
                gm = v.get("ptp/status/ports/%s/status/grandmaster_id" % port, "")
                out["ports"].append({"port": port, "state": st, "state_name": PTP_STATES.get(st, str(st)),
                                     "gm_id": gm, "master_ip": v.get("ptp/status/ports/%s/status/master_ip" % port, "")})
                if st in (6, 9):
                    states.append(st)
                    if gm:
                        gms.add(gm)
            if gms:
                out["gm_id"] = sorted(gms)[0]
            if 9 in states:
                out["mode"] = "Slave"
            elif 6 in states and out["gm_id"] and norm_id(out["gm_id"]) == own:
                out["mode"] = "Grandmaster"
            elif 6 in states:
                out["mode"] = "Master"
            else:
                out["mode"] = "Sin PTP"
            ns = v.get("ptp/status/clock/offset/offset_nsec")
            out["offset_s"] = float(ns) * 1e-9 if isinstance(ns, (int, float)) else None
            locked = v.get("sync/main/status/clockLock")
            out["detail"] = "%d puertos activos · reloj %s" % (
                len(states), "enganchado" if locked is True else ("SIN ENGANCHAR" if locked is False else "?"))
            out["ok"] = 1 if states and locked is not False else 0
        if out["ok"] == 1 and current_gm and out["gm_id"] and norm_id(out["gm_id"]) != norm_id(current_gm):
            out["ok"] = 0
            out["detail"] += " · GM distinto del de la red"
        return out

    # ---- enlaces (A__UHD)
    def links(self):
        v, out = self.vals, []
        names = sorted({k.split("/")[2] for k in v if k.startswith("system/interfaces/")})
        for n in names:
            p = "system/interfaces/%s/" % n
            up = v.get(p + "status/link-up")
            if up is None:
                continue
            try:
                addrs = json.loads(v.get(p + "status/addresses") or "[]")
            except ValueError:
                addrs = []
            out.append({"iface": n, "up": 1 if up is True else 0, "speed": v.get(p + "status/speed", ""),
                        "ip": ",".join(a.split("/")[0] for a in addrs),
                        "switch": v.get(p + "lldp/chassis/name", ""),
                        "switch_port": v.get(p + "lldp/port/id", ""),
                        "vlan": v.get(p + "lldp/port/pvid", "")})
        return out

    # ---- alarmas (A__UHD: system/alarm/**)
    def alarms(self):
        v, out = self.vals, []
        groups = {}
        for k, val in v.items():
            if not k.startswith("system/alarm/"):
                continue
            base, _, leaf = k.rpartition("/")
            groups.setdefault(base, {})[leaf] = val
        for base, g in groups.items():
            name = base[len("system/alarm/"):]
            if name == "global":                 # resumen de todas: no es una alarma en sí
                continue
            sev = g.get("severity")
            high, low = g.get("too-high") is True, g.get("too-low") is True
            if (isinstance(sev, int) and not isinstance(sev, bool) and sev > 0) or high or low:
                what = ""
                if g.get("hide-value") is not True:     # alarmas de valor (temperatura, tensión...)
                    what = "por encima del límite" if high else ("por debajo del límite" if low else "")
                if g.get("resettable") is True:
                    what = (what + " · " if what else "") + "memorizada (se borra con Reset Alarm)"
                val, unit = g.get("value"), g.get("unit") or ""
                if isinstance(val, (int, float)) and not isinstance(val, bool) and g.get("hide-value") is not True:
                    what = "%g %s · %s" % (val, unit, what)
                out.append({"alarm": name, "severity": sev if isinstance(sev, int) else 1, "detail": what})
        return sorted(out, key=lambda a: (-a["severity"], a["alarm"]))

    # ---- streams (PowerCore: RAVENNA/Remote Streams/*/SDP)
    def sdps(self):
        return [val for k, val in self.vals.items()
                if k.startswith("PowerCore/RAVENNA/Remote Streams/") and k.endswith("/SDP")
                and isinstance(val, str) and val.startswith("v=0")]


# --------------------------------------------------------------------------- gestor

class LawoMonitor(object):
    def __init__(self, bind_ips, on_device=None, on_sdp=None):
        self.bind_ips = list(bind_ips)
        self.on_device = on_device          # (ip, name, product) -> None
        self.on_sdp = on_sdp                # (sdp_text, sender_ip) -> None
        self.devices = {}                   # key -> LawoDevice
        self.not_lawo = {}                  # (ip, port) -> hasta cuándo ignorar
        self.busy = set()                   # (ip, port) con hilo propio
        self.lock = threading.Lock()
        self.last_scan = 0.0
        self.scanned_hosts = 0

    def start(self):
        if SCAN == "off" and not FIXED:
            log.info("Lawo/Ember+: desactivado (LAWO_SCAN=off)")
            return
        threading.Thread(target=self.scan_loop, name="lawo-scan", daemon=True).start()

    # ---- búsqueda
    def known_ips(self):
        with self.lock:
            s = set()
            for d in self.devices.values():
                s |= d.all_ips()
            return s

    def scan_loop(self):
        while True:
            try:
                self.scan_once()
            except Exception as e:      # noqa
                log.warning("Lawo/Ember+: búsqueda fallida: %s", e)
            time.sleep(SCAN_INTERVAL)

    def scan_once(self):
        targets = []
        for h in FIXED:
            ip, _, p = h.partition(":")
            for port in ([int(p)] if p else EMBER_PORTS):
                targets.append((ip, port))
        if SCAN != "off":
            for ip in self.bind_ips:
                for h in subnet_hosts(ip):
                    for port in EMBER_PORTS:
                        targets.append((h, port))
        known, now = self.known_ips(), time.time()
        targets = [t for t in targets if t[0] not in known and t not in self.busy
                   and self.not_lawo.get(t, 0) < now]
        self.scanned_hosts = len({t[0] for t in targets})
        t0 = time.time()
        with ThreadPoolExecutor(max_workers=64) as ex:
            found = [t for t, ok in zip(targets, ex.map(lambda t: port_open(*t), targets)) if ok]
        self.last_scan = time.time()
        log.info("Lawo/Ember+: %d IPs revisadas en %.1f s, Ember+ en: %s", self.scanned_hosts,
                 time.time() - t0, ", ".join("%s:%d" % t for t in found) or "ninguna")
        for t in found:
            if t[0] in self.known_ips():
                continue
            self.busy.add(t)
            threading.Thread(target=self.device_loop, args=t, name="lawo-%s" % t[0], daemon=True).start()

    # ---- conexión con un equipo
    def device_loop(self, ip, port):
        dev = LawoDevice(ip, port)
        identified = False
        try:
            while True:
                try:
                    self.session(dev, identified)
                except Exception as e:      # noqa
                    dev.error = str(e)
                    log.debug("Lawo %s:%d: %s", ip, port, e)
                dev.connected = False
                if dev.key is None:         # no era Lawo o no respondió al identificarse
                    return
                identified = True
                time.sleep(30)
        finally:
            self.busy.discard((ip, port))

    def session(self, dev, identified):
        cons = FilteredConsumer(dev.ip, dev.port, log=log)
        cons.connect(timeout=3)
        dev.cons = cons
        t0, last_ka, walked_at = time.time(), time.time(), None
        try:
            while True:
                if not cons.poll():
                    raise IOError("el equipo cerró la conexión")
                now = time.time()
                if now - last_ka > 5:
                    cons.keepalive()
                    last_ka = now
                if cons.tree_done and walked_at is None:
                    walked_at = now
                    dev.vals = cons.values()
                    if not self.register(dev):
                        return
                    dev.connected = True
                    log.info("Lawo/Ember+: %s (%s %s) en %s:%d · %d parámetros", dev.name,
                             dev.ident()["product"], dev.ident()["version"], dev.ip, dev.port, len(dev.vals))
                elif walked_at is None and now - t0 > 90:
                    raise IOError("el árbol Ember+ no terminó en 90 s")
                if walked_at is not None and now - dev.last_ok >= 5:
                    dev.vals = cons.values()        # valores que el equipo va actualizando
                    dev.last_ok = now
                    self.publish(dev)
                    if now - walked_at > REWALK:
                        raise IOError("relectura periódica")
        finally:
            cons.close()

    def register(self, dev):
        i = dev.ident()
        if "lawo" not in (i["company"] + " " + i["product"]).lower():
            self.not_lawo[(dev.ip, dev.port)] = time.time() + 1800
            log.info("Lawo/Ember+: %s:%d no es un Lawo (%s), se ignora", dev.ip, dev.port,
                     i["product"] or i["company"] or "sin identidad")
            return False
        key = i["serial"] or norm_id(dev.own_clock_id()) or "%s|%s" % (i["product"], i["name"])
        with self.lock:
            other = self.devices.get(key)
            if other is not None and other is not dev and other.connected:
                other.ips.add(dev.ip)       # otra IP del mismo equipo: no abrir 2 conexiones
                return False
            dev.key = key
            self.devices[key] = dev
        return True

    def publish(self, dev):
        if self.on_device:
            i = dev.ident()
            self.on_device(dev.ip, dev.name, i["product"])
        if self.on_sdp:
            for sdp in dev.sdps():
                self.on_sdp(sdp, dev.ip)

    # ---- consultas para las métricas
    def snapshot(self):
        with self.lock:
            return list(self.devices.values())

    def name_for_clock(self, clock_id):
        n = norm_id(clock_id)
        for d in self.snapshot():
            if n and norm_id(d.own_clock_id()) == n:
                return d.name
        return ""
