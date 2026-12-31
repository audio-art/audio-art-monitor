#!/usr/bin/env python3
"""
Exporter de Prometheus para equipos Dante, pensado para ejecutarse
DIRECTAMENTE en macOS (fuera de Docker), para que el descubrimiento
mDNS/Bonjour vea la red real.

Fuentes de datos:
  1. mDNS (siempre): qué equipos hay, IP, sample rate y latencia anunciados.
  2. Ping cada segundo: alcanzabilidad y tiempo de respuesta.
  3. netaudio (opcional, si está instalado): canales TX/RX, suscripciones,
     modelo/fabricante, velocidad de enlace (si netaudio la da).

Métricas compatibles con el dashboard "Dante - Red de audio" del servidor:
  dante_device_up, dante_device_info{device,ip,manufacturer,model},
  dante_device_sample_rate_hz, dante_device_latency_ms,
  dante_device_tx_channels, dante_device_rx_channels,
  dante_subscription_ok{rx_device,rx_channel,tx_device,tx_channel},
  dante_device_rx_bandwidth_estimated_bps, dante_device_tx_bandwidth_estimated_bps,
  dante_device_link_speed_mbps, dante_scrape_success
Extra: dante_device_reachable, dante_device_ping_seconds, dante_devices_total, ...

Uso:
    python3 dante_exporter.py
    python3 dante_exporter.py --interface-ip 10.17.197.X
    python3 dante_exporter.py --interface-ip 10.17.197.5,192.168.10.5   (varios adaptadores)
    python3 dante_exporter.py --netaudio-cmd ~/.local/bin/netaudio
"""

import argparse
import concurrent.futures
import json
import os
import platform
import re
import select
import shlex
import socket
import struct
import shutil
import subprocess
import sys
import tempfile
import threading
import time

from prometheus_client import start_http_server
from prometheus_client.core import GaugeMetricFamily, REGISTRY
from zeroconf import ServiceBrowser, ServiceListener, Zeroconf, IPVersion

SERVICE_TYPES = [
    "_netaudio-arc._udp.local.",
    "_netaudio-cmc._udp.local.",
    "_netaudio-dbc._udp.local.",
    "_netaudio-chan._udp.local.",
]
CHAN_SERVICE = "_netaudio-chan._udp.local."

PING_TIME_RE = re.compile(r"(?:time|tiempo|temps|Zeit|tempo)[=<]\s*([\d.,]+)\s*m", re.I)
IS_MAC = platform.system() == "Darwin"
IS_WIN = platform.system() == "Windows"
HERE = os.path.dirname(os.path.abspath(__file__))
DEBUG_JSON = os.path.join(HERE, "last_netaudio.json")
NETAUDIO_INTERFACES = ""      # IPs de --interface-ip
NETAUDIO_IFACE_OK = True      # False si netaudio no acepta NETAUDIO_INTERFACE: se deja de pasar


# ----------------------------------------------------------------- utilidades

def _decode(v):
    if v is None:
        return ""
    if isinstance(v, bytes):
        return v.decode("utf-8", errors="replace")
    return str(v)


def _device_name(service_name, service_type):
    """'Stagebox._netaudio-arc._udp.local.' -> 'Stagebox'
    'Ch1@Stagebox._netaudio-chan._udp.local.' -> 'Stagebox'"""
    if service_name.endswith(service_type):
        inst = service_name[: -len(service_type)].rstrip(".")
    else:
        inst = service_name.split("._")[0]
    if "@" in inst:
        inst = inst.split("@", 1)[1]
    return inst


def _num(v):
    """Convierte '48000', 48000, '1 Gbps', '24-bit' -> número (o None)."""
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v)
    m = re.search(r"-?\d+(\.\d+)?", str(v))
    return float(m.group(0)) if m else None


def _get(d, keys, default=None):
    for k in keys:
        if isinstance(d, dict) and k in d and d[k] not in (None, ""):
            return d[k]
    return default


def _latency_ms(key, value):
    n = _num(value)
    if n is None:
        return None
    if key.endswith("_ns") or n >= 100000:      # nanosegundos
        return n / 1e6
    if key.endswith("_us") or n >= 100:         # microsegundos
        return n / 1e3
    return n                                    # ya en ms


def _link_mbps(value):
    if value is None:
        return None
    s = str(value).lower()
    n = _num(s)
    if n is None:
        return None
    if "g" in s:
        return n * 1000
    if "k" in s:
        return n / 1000
    return n


# ----------------------------------------------------------------- almacén

class Store:
    def __init__(self):
        self.lock = threading.Lock()
        # mDNS + ping, por equipo
        self.devices = {}
        # netaudio
        self.na_devices = {}        # device -> dict normalizado
        self.na_subs = []           # lista de dicts normalizados
        self.na_ok = None           # None = netaudio no usado; 0/1 = último resultado
        self.na_last = 0.0
        self.na_duration = 0.0
        # PTP
        self.ptp = {}               # ip -> {"version","src_id","gm","last"}
        self.ptp_ok = 1
        self.leader_ip = None
        self.leader_changes = 0

    # ---- mDNS
    def upsert(self, device, stype, sname, ip, txt):
        with self.lock:
            d = self.devices.setdefault(device, {
                "ip": "", "services": {}, "txt": {}, "last_seen": 0.0,
                "reachable": 0, "rtt": None,
            })
            if ip:
                d["ip"] = ip
            d["services"].setdefault(stype, set()).add(sname)
            d["txt"].update(txt)
            d["last_seen"] = time.time()

    def remove(self, device, stype, sname):
        with self.lock:
            d = self.devices.get(device)
            if not d:
                return
            s = d["services"].get(stype)
            if s:
                s.discard(sname)
                if not s:
                    del d["services"][stype]

    def set_ping(self, device, reachable, rtt):
        with self.lock:
            d = self.devices.get(device)
            if d:
                d["reachable"] = reachable
                d["rtt"] = rtt
                d["pinged"] = True

    # ---- PTP
    def ptp_seen(self, ip, version, src_id, gm):
        with self.lock:
            self.ptp[ip] = {"version": version, "src_id": src_id, "gm": gm, "last": time.time()}

    def set_ptp_error(self):
        with self.lock:
            self.ptp_ok = 0

    def ptp_snapshot(self, window):
        """Líderes activos (vistos en los últimos `window` s) y cuenta de cambios."""
        with self.lock:
            now = time.time()
            active = {ip: dict(v) for ip, v in self.ptp.items() if now - v["last"] <= window}
            # líder principal: el que envía Sync v1 (Dante) o, si no, el anunciado en v2
            main = None
            for ip, v in sorted(active.items()):
                if v["version"] == "v1":
                    main = ip
                    break
            if main is None and active:
                main = sorted(active)[0]
            if main and main != self.leader_ip:
                if self.leader_ip is not None:
                    self.leader_changes += 1
                self.leader_ip = main
            return active, self.leader_ip if main else None, self.leader_changes, self.ptp_ok

    # ---- netaudio
    def set_netaudio(self, ok, devices=None, subs=None, duration=0.0):
        with self.lock:
            self.na_ok = 1 if ok else 0
            self.na_duration = duration
            if ok:
                self.na_devices = devices or {}
                self.na_subs = subs or []
                self.na_last = time.time()

    def snapshot(self):
        with self.lock:
            devs = {k: {**v, "services": {t: set(n) for t, n in v["services"].items()},
                        "txt": dict(v["txt"])} for k, v in self.devices.items()}
            return devs, dict(self.na_devices), list(self.na_subs), self.na_ok, self.na_last, self.na_duration


# ----------------------------------------------------------------- mDNS

class Listener(ServiceListener):
    def __init__(self, store):
        self.store = store

    def _handle(self, zc, stype, name):
        info = zc.get_service_info(stype, name, timeout=2000)
        device = _device_name(name, stype)
        ip, txt = "", {}
        if info:
            addrs = info.parsed_addresses(IPVersion.V4Only)
            ip = addrs[0] if addrs else ""
            txt = {_decode(k): _decode(v) for k, v in (info.properties or {}).items()}
        self.store.upsert(device, stype, name, ip, txt)

    def add_service(self, zc, type_, name):
        self._handle(zc, type_, name)

    def update_service(self, zc, type_, name):
        self._handle(zc, type_, name)

    def remove_service(self, zc, type_, name):
        self.store.remove(_device_name(name, type_), type_, name)


# ----------------------------------------------------------------- ping

def ping(ip, timeout_ms):
    if IS_WIN:
        cmd = ["ping", "-n", "1", "-w", str(timeout_ms), ip]                  # Windows: ms
    elif IS_MAC:
        cmd = ["ping", "-c", "1", "-W", str(timeout_ms), ip]                  # macOS: ms
    else:
        cmd = ["ping", "-c", "1", "-W", str(max(1, timeout_ms // 1000)), ip]  # Linux: s
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout_ms / 1000 + 1)
    except subprocess.TimeoutExpired:
        return 0, None
    m = PING_TIME_RE.search(out.stdout)
    if out.returncode == 0 and m:
        return 1, float(m.group(1).replace(",", ".")) / 1000.0
    return 0, None


def ping_loop(store, interval, timeout_ms):
    pool = concurrent.futures.ThreadPoolExecutor(max_workers=32)
    while True:
        start = time.time()
        devs = store.snapshot()[0]
        futures = {pool.submit(ping, d["ip"], timeout_ms): n for n, d in devs.items() if d["ip"]}
        for f in concurrent.futures.as_completed(futures):
            reachable, rtt = f.result()
            store.set_ping(futures[f], reachable, rtt)
        time.sleep(max(0.0, interval - (time.time() - start)))


# ----------------------------------------------------------------- netaudio

def _looks_like_device(d):
    return isinstance(d, dict) and "name" in d and any(
        k in d for k in ("ipv4", "rx_count", "tx_count", "subscriptions", "channels", "server_name"))


def _as_device_list(data):
    """Busca equipos en cualquier estructura: lista, {nombre: equipo},
    {"dante": {"X.local.": equipo}}, {"devices": ...}."""
    if _looks_like_device(data):
        return [data]
    out = []
    if isinstance(data, dict):
        for v in data.values():
            out.extend(_as_device_list(v))
    elif isinstance(data, list):
        for v in data:
            out.extend(_as_device_list(v))
    return out


def _count_channels(dev, kind):
    n = _get(dev, [f"{kind}_count", f"{kind}_channel_count", f"{kind}_channels_count",
                   f"{kind}Count", f"{kind}_channels_total"])
    if n is not None and _num(n) is not None:
        return _num(n)
    ch = _get(dev, [f"{kind}_channels", f"{kind}Channels", f"{kind}"])
    if isinstance(ch, (list, dict)):
        return float(len(ch))
    return None


def _sub_ok(sub):
    st = sub.get("status") if isinstance(sub, dict) else None
    if isinstance(st, dict):                      # netaudio 0.3.x
        sev = str(st.get("severity", "")).lower()
        state = str(st.get("state", "")).lower()
        if sev:
            return 1 if sev == "ok" else 0
        if state:
            return 1 if state == "connected" else 0
        sub = {**sub, **{k: v for k, v in st.items() if k in ("code", "label")}}
    code = _num(_get(sub, ["status_code", "code", "statusCode"]))
    if code is not None and code in (9, 10):
        return 1
    text = str(_get(sub, ["status_text", "status", "status_message", "state"], "")).lower()
    if any(bad in text for bad in ("no connection", "unresolved", "unconnected", "fail",
                                   "error", "mismatch", "unsupported", "in progress")):
        return 0
    if any(good in text for good in ("connected", "ok", "dynamic", "static")):
        return 1
    if isinstance(_get(sub, ["ok", "connected"]), bool):
        return 1 if _get(sub, ["ok", "connected"]) else 0
    return 0


def _sub_unresolved(sub):
    """True si Dante dice que el emisor no está en la red (Unresolved)."""
    st = sub.get("status") if isinstance(sub, dict) else None
    if isinstance(st, dict):
        if str(st.get("state", "")).lower() == "unresolved" or _num(st.get("code")) == 1:
            return True
        txt = f"{st.get('status', '')} {st.get('label', '')}".lower()
    else:
        txt = str(_get(sub, ["status_text", "status", "status_message"], "")).lower()
    return "unresolved" in txt


def _normalize_sub(sub, default_rx_device):
    tx_ch = _get(sub, ["tx_channel_name", "tx_channel", "txChannel", "tx"])
    if isinstance(tx_ch, dict):
        tx_ch = _get(tx_ch, ["name", "channel"])
    tx_dev = _get(sub, ["tx_device_name", "tx_device", "txDevice"])
    st = sub.get("status") if isinstance(sub, dict) else None
    if isinstance(st, dict) and (str(st.get("state", "")).lower() == "none"
                                 or str(st.get("status", "")).upper() == "NOT_SUBSCRIBED"):
        return None        # netaudio 0.6: canal RX sin suscripción
    if not tx_dev:
        return None        # canal RX sin suscripción (sin equipo emisor)
    rx_ch = _get(sub, ["rx_channel_name", "rx_channel", "rxChannel", "rx"], "")
    if isinstance(rx_ch, dict):
        rx_ch = _get(rx_ch, ["name", "channel"], "")
    rx_dev = _get(sub, ["rx_device_name", "rx_device", "rxDevice"], default_rx_device)
    return {
        "rx_device": str(rx_dev or ""), "rx_channel": str(rx_ch or ""),
        "tx_device": str(tx_dev or ""), "tx_channel": str(tx_ch or ""),
        "ok": _sub_ok(sub),
        "unresolved": _sub_unresolved(sub),
    }


def parse_netaudio(data):
    devices, subs = {}, []
    for dev in _as_device_list(data):
        name = _get(dev, ["name", "device_name", "deviceName"])
        if not name:
            continue
        name = str(name)
        lat_key = next((k for k in ("latency_ms", "latency_us", "latency_ns", "latency") if k in dev), None)
        enc = _num(_get(dev, ["bit_depth", "bits", "encoding", "sample_format"]))
        devices[name] = {
            "ip": str(_get(dev, ["ipv4", "ip", "ip_address", "address", "host"], "")),
            "manufacturer": str(_get(dev, ["manufacturer", "manufacturer_name", "mf", "vendor"], "")),
            "model": str(_get(dev, ["model", "model_name", "dante_model", "product", "model_id"], "")),
            "sample_rate": _num(_get(dev, ["sample_rate_hz", "sample_rate", "samplerate", "rate"])),
            "latency_ms": _latency_ms(lat_key, dev[lat_key]) if lat_key else None,
            "tx_channels": _count_channels(dev, "tx"),
            "rx_channels": _count_channels(dev, "rx"),
            "bits": enc if enc in (16, 24, 32) else 24,
            "link_mbps": _link_mbps(_get(dev, ["link_speed_mbps", "link_speed", "speed", "primary_link_speed"])),
        }
        for s in _get(dev, ["subscriptions", "subs"], []) or []:
            if isinstance(s, dict):
                ns = _normalize_sub(s, name)
                if ns:
                    subs.append(ns)
    return devices, subs


def _extract_json(txt):
    txt = (txt or "").strip()
    idx = [i for i in (txt.find("{"), txt.find("[")) if i >= 0]
    if not idx:
        return None
    try:
        return json.loads(txt[min(idx):])
    except json.JSONDecodeError:
        return None


def netaudio_iface_value(ips_csv):
    """Valor para NETAUDIO_INTERFACE. netaudio espera el NOMBRE del adaptador (en8, eth0),
    no su IP: con "10.2.4.54" falla con "Configured interface ... was not found".
    Se traduce cada IP a su adaptador; si no se puede, o hay varios, se devuelve None
    (netaudio busca entonces en todas las interfaces)."""
    ips = [x.strip() for x in (ips_csv or "").split(",") if x.strip()]
    if not ips:
        return None
    names = []
    try:
        import ifaddr  # dependencia de zeroconf
        by_ip = {}
        for a in ifaddr.get_adapters():
            for ip in a.ips:
                if isinstance(ip.ip, str):
                    # Windows: nice_name es el nombre que se ve ("Ethernet 2"); macOS/Linux: name (en8)
                    by_ip[ip.ip] = (a.nice_name if IS_WIN else a.name)
        for ip in ips:
            n = by_ip.get(ip)
            if not n:
                return None
            if n not in names:
                names.append(n)
    except Exception:
        return None
    return names[0] if len(names) == 1 else None


def _iface_not_found(text):
    t = (text or "").lower()
    return "configured interface" in t and "not found" in t


def run_netaudio_cmd(cmd_base, args_variants, timeout):
    """Prueba varias sintaxis; devuelve (json, None) o (None, errores)."""
    global NETAUDIO_IFACE_OK
    errors = []
    for extra in args_variants:
        cmd = cmd_base + extra
        # netaudio incluido en la app de Windows (sin consola): puede no tener stdout,
        # así que también se le pide que escriba la salida en un fichero.
        out_file = os.path.join(tempfile.gettempdir(), f"aam_netaudio_{os.getpid()}.json")
        env = {**os.environ, "AAM_STDOUT_FILE": out_file, "NETAUDIO_NO_COLOR": "1"}
        iface = netaudio_iface_value(NETAUDIO_INTERFACES) if NETAUDIO_IFACE_OK else None
        if iface:
            env["NETAUDIO_INTERFACE"] = iface   # solo la red de audio (nombre del adaptador)
        try:
            os.remove(out_file)
        except OSError:
            pass
        try:
            out = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout,
                                 env=env, encoding="utf-8", errors="replace")
        except subprocess.TimeoutExpired:
            errors.append(f"[{' '.join(extra)}] timeout {timeout:g}s")
            continue
        except OSError as e:
            errors.append(f"[{' '.join(extra)}] no se pudo lanzar: {e}")
            continue
        stdout = out.stdout or ""
        if not stdout.strip() and os.path.isfile(out_file):
            try:
                with open(out_file, encoding="utf-8", errors="replace") as f:
                    stdout = f.read()
            except OSError:
                pass
        data = _extract_json(stdout)
        if data is not None:
            return data, None
        if iface and _iface_not_found((out.stderr or "") + (out.stdout or "")):
            # este netaudio no reconoce el adaptador: se repite sin limitarlo a una interfaz
            NETAUDIO_IFACE_OK = False
            print(f"[netaudio] no acepta NETAUDIO_INTERFACE={iface}; se usan todas las interfaces")
            return run_netaudio_cmd(cmd_base, args_variants, timeout)
        msg = (out.stderr or out.stdout).strip().splitlines()
        errors.append(f"[{' '.join(extra)}] código {out.returncode}: " + (" ".join(msg[-3:]) if msg else "sin salida"))
    return None, " | ".join(errors)


def run_netaudio(cmd_base, timeout):
    return run_netaudio_cmd(cmd_base, [["--json", "device", "list"],
                                       ["device", "list", "--json"]], timeout)


def netaudio_loop(store, cmd_base, interval, timeout):
    while True:
        start = time.time()
        data, err = run_netaudio(cmd_base, timeout)
        dur = time.time() - start
        if data is not None:
            try:
                with open(DEBUG_JSON, "w") as f:
                    json.dump(data, f, indent=2, ensure_ascii=False)
            except OSError:
                pass
            devices, subs = parse_netaudio(data)
            store.set_netaudio(True, devices, subs, dur)
            if not devices:
                print("[netaudio] respuesta sin equipos reconocibles (ver last_netaudio.json)")
        else:
            print(f"[netaudio] error: {err}")
            store.set_netaudio(False, duration=dur)
        time.sleep(max(0.5, interval - (time.time() - start)))


# ----------------------------------------------------------------- PTP (reloj líder)

PTP_GROUP = "224.0.1.129"


def _local_ipv4s():
    try:
        import ifaddr  # dependencia de zeroconf
        out = []
        for a in ifaddr.get_adapters():
            for ip in a.ips:
                if isinstance(ip.ip, str) and not ip.ip.startswith("127."):
                    out.append(ip.ip)
        return out
    except Exception:
        return []


def _mac(b):
    return ":".join(f"{x:02x}" for x in b)


def parse_ptp(pkt):
    """Devuelve (version, tipo, id_origen, id_grandmaster) o None.
    PTPv1 (Dante por defecto): Sync en puerto 319.
    PTPv2 (AES67 / Dante en modo v2): Announce en puerto 320."""
    if len(pkt) >= 34 and pkt[0] == 0 and pkt[1] == 1:                  # PTPv1
        control = pkt[32]
        src = _mac(pkt[22:28])
        gm = _mac(pkt[54:60]) if len(pkt) >= 60 else ""
        kind = {0: "sync", 2: "follow_up"}.get(control)
        return ("v1", kind, src, gm) if kind else None
    if len(pkt) >= 44 and (pkt[1] & 0x0F) == 2:                         # PTPv2
        mtype = pkt[0] & 0x0F
        src = pkt[20:28].hex()
        if mtype == 0x0B and len(pkt) >= 61:                            # Announce
            return ("v2", "announce", src, pkt[53:61].hex())
        if mtype == 0x0:
            return ("v2", "sync", src, "")
    return None


def _ptp_socket(port, iface_ips):
    sk = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    sk.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    if hasattr(socket, "SO_REUSEPORT"):
        sk.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
    sk.bind(("", port))
    joined = 0
    for ip in iface_ips or ["0.0.0.0"]:
        try:
            mreq = struct.pack("4s4s", socket.inet_aton(PTP_GROUP), socket.inet_aton(ip))
            sk.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, mreq)
            joined += 1
        except OSError:
            pass
    return sk, joined


def ptp_loop(store, iface_ips):
    ips = list(iface_ips) if iface_ips else _local_ipv4s()
    socks = []
    for port in (319, 320):
        try:
            sk, joined = _ptp_socket(port, ips)
            socks.append(sk)
            print(f"PTP: escuchando puerto {port} en {joined} interfaz(es)")
        except OSError as e:
            print(f"PTP: no se pudo abrir el puerto {port}: {e}")
    if not socks:
        store.set_ptp_error()
        return
    while True:
        r, _, _ = select.select(socks, [], [], 1.0)
        for sk in r:
            try:
                pkt, (src_ip, _) = sk.recvfrom(2048)
            except OSError:
                continue
            res = parse_ptp(pkt)
            if res:
                version, kind, src_id, gm = res
                if kind in ("sync", "announce"):
                    store.ptp_seen(src_ip, version, src_id, gm)


# ----------------------------------------------------------------- métricas

class DanteCollector:
    def __init__(self, store, netaudio_stale, ptp_window=5.0):
        self.store = store
        self.netaudio_stale = netaudio_stale
        self.ptp_window = ptp_window

    def collect(self):
        devs, na_devs, na_subs, na_ok, na_last, na_dur = self.store.snapshot()
        now = time.time()
        if na_last and now - na_last > self.netaudio_stale:
            na_devs, na_subs = {}, []           # datos de netaudio caducados

        L = ["device"]
        up = GaugeMetricFamily("dante_device_up", "1 si el equipo está online (mDNS y responde)", labels=["device", "ip"])
        reach = GaugeMetricFamily("dante_device_reachable", "1 si responde a ping", labels=["device", "ip"])
        rtt = GaugeMetricFamily("dante_device_ping_seconds", "Tiempo de respuesta del ping", labels=["device", "ip"])
        seen = GaugeMetricFamily("dante_device_last_seen_age_seconds", "Segundos desde el último anuncio mDNS", labels=L)
        info = GaugeMetricFamily("dante_device_info", "Información del equipo", labels=["device", "ip", "manufacturer", "model"])
        rate = GaugeMetricFamily("dante_device_sample_rate_hz", "Frecuencia de muestreo", labels=L)
        lat = GaugeMetricFamily("dante_device_latency_ms", "Latencia Dante configurada (ms)", labels=L)
        txc = GaugeMetricFamily("dante_device_tx_channels", "Canales de transmisión", labels=L)
        rxc = GaugeMetricFamily("dante_device_rx_channels", "Canales de recepción", labels=L)
        link = GaugeMetricFamily("dante_device_link_speed_mbps", "Velocidad de enlace (Mbps)", labels=L)
        rxbw = GaugeMetricFamily("dante_device_rx_bandwidth_estimated_bps", "Ancho de banda RX estimado (audio)", labels=L)
        txbw = GaugeMetricFamily("dante_device_tx_bandwidth_estimated_bps", "Ancho de banda TX estimado (audio)", labels=L)
        sub = GaugeMetricFamily("dante_subscription_ok", "1 = suscripción OK, 0 = rota",
                                labels=["rx_device", "rx_channel", "tx_device", "tx_channel"])
        sstat = GaugeMetricFamily("dante_subscription_status",
                                  "2 = OK, 1 = pendiente (emisor fuera de la red), 0 = rota",
                                  labels=["rx_device", "rx_channel", "tx_device", "tx_channel"])
        total = GaugeMetricFamily("dante_devices_total", "Equipos Dante presentes")
        scrape = GaugeMetricFamily("dante_scrape_success", "1 si el exporter recoge datos correctamente")
        na_up = GaugeMetricFamily("dante_netaudio_success", "1 si la última consulta a netaudio fue bien (-1 = desactivado)")
        na_d = GaugeMetricFamily("dante_netaudio_duration_seconds", "Duración de la última consulta a netaudio")

        names = set(devs) | set(na_devs)
        rates = {}
        present = 0
        for name in sorted(names):
            m = devs.get(name, {})
            n = na_devs.get(name, {})
            txt = m.get("txt", {})
            ip = m.get("ip") or n.get("ip", "")
            mdns_up = bool(m.get("services"))
            # online = se anuncia por mDNS y (responde a ping o aún no se ha comprobado)
            # online = presente (mDNS o netaudio) y, si ya se ha hecho ping, que responda
            present_now = mdns_up or name in na_devs
            is_up = 1 if present_now and (not m.get("pinged") or m.get("reachable")) else 0
            present += 1 if mdns_up or name in na_devs else 0
            up.add_metric([name, ip], is_up)
            if m:
                reach.add_metric([name, ip], m.get("reachable", 0))
                if m.get("rtt") is not None and m.get("reachable"):
                    rtt.add_metric([name, ip], m["rtt"])
                seen.add_metric([name], now - m.get("last_seen", now))

            info.add_metric([name, ip,
                             n.get("manufacturer") or txt.get("mf", ""),
                             n.get("model") or txt.get("model", "")], 1)

            r = n.get("sample_rate") or _num(txt.get("rate"))
            if r:
                rate.add_metric([name], r)
                rates[name] = r
            lms = n.get("latency_ms")
            if lms is None and txt.get("latency_ns"):
                lms = _latency_ms("latency_ns", txt.get("latency_ns"))
            if lms is not None:
                lat.add_metric([name], lms)

            tx = n.get("tx_channels")
            rx = n.get("rx_channels")
            if tx is None and m.get("services", {}).get(CHAN_SERVICE):
                tx = float(len(m["services"][CHAN_SERVICE]))   # sin netaudio: canales TX anunciados por mDNS
            if tx is not None:
                txc.add_metric([name], tx)
            if rx is not None:
                rxc.add_metric([name], rx)
            if n.get("link_mbps") is not None:
                link.add_metric([name], n["link_mbps"])

        # suscripciones y ancho de banda estimado
        rx_bw, tx_bw = {}, {}
        online_names = {n for n in names if (devs.get(n) or {}).get("services") or n in na_devs}
        for s in na_subs:
            lbl = [s["rx_device"], s["rx_channel"], s["tx_device"], s["tx_channel"]]
            sub.add_metric(lbl, s["ok"])
            if s["ok"]:
                st = 2
            elif s.get("unresolved") or s["tx_device"] not in online_names:
                st = 1
            else:
                st = 0
            sstat.add_metric(lbl, st)
            if s["ok"]:
                r = rates.get(s["rx_device"]) or rates.get(s["tx_device"]) or 48000.0
                bits = na_devs.get(s["rx_device"], {}).get("bits", 24)
                bw = r * bits
                rx_bw[s["rx_device"]] = rx_bw.get(s["rx_device"], 0) + bw
                tx_bw[s["tx_device"]] = tx_bw.get(s["tx_device"], 0) + bw
        if na_ok is not None:
            for name in na_devs:
                rxbw.add_metric([name], rx_bw.get(name, 0.0))
                txbw.add_metric([name], tx_bw.get(name, 0.0))

        # ---- reloj líder (PTP)
        ip2name = {}
        for name in names:
            ip_ = (devs.get(name) or {}).get("ip") or na_devs.get(name, {}).get("ip", "")
            if ip_:
                ip2name[ip_] = name
        active, leader_ip, changes, ptp_ok = self.store.ptp_snapshot(self.ptp_window)
        leader = GaugeMetricFamily("dante_clock_leader", "Equipo que actúa como líder de reloj PTP",
                                   labels=["device", "ip", "clock_id", "ptp_version"])
        is_leader = GaugeMetricFamily("dante_device_is_leader", "1 si el equipo es líder de reloj", labels=L)
        nlead = GaugeMetricFamily("dante_clock_leaders_total", "Nº de equipos enviando sincronización PTP (normal: 1 por versión)")
        chg = GaugeMetricFamily("dante_clock_leader_changes", "Cambios de líder desde que arrancó el exporter")
        ptpok = GaugeMetricFamily("dante_ptp_listener_ok", "1 si el exporter puede escuchar PTP")
        for ip_, v in active.items():
            leader.add_metric([ip2name.get(ip_, ip_), ip_, v["src_id"], v["version"]], 1)
        leader_names = {ip2name.get(ip_, ip_) for ip_ in active}
        for name in sorted(names):
            is_leader.add_metric([name], 1 if name in leader_names else 0)
        nlead.add_metric([], len(active))
        chg.add_metric([], changes)
        ptpok.add_metric([], ptp_ok)

        total.add_metric([], present)
        scrape.add_metric([], 1 if na_ok in (None, 1) else 0)
        na_up.add_metric([], -1 if na_ok is None else na_ok)
        na_d.add_metric([], na_dur)

        yield from (up, reach, rtt, seen, info, rate, lat, txc, rxc, link,
                    rxbw, txbw, sub, sstat, total, scrape, na_up, na_d,
                    leader, is_leader, nlead, chg, ptpok)


# ----------------------------------------------------------------- main

def internal_netaudio_cmd():
    """netaudio incluido dentro de la app (lo ejecuta el propio ejecutable con --run netaudio)."""
    if getattr(sys, "frozen", False):
        return [sys.executable, "--run", "netaudio"]
    launcher = os.path.join(HERE, "..", "app", "audioart_monitor.py")
    return [sys.executable, os.path.abspath(launcher), "--run", "netaudio"]


def netaudio_candidates():
    """Sitios donde suele quedar netaudio instalado (pipx / pip --user / Homebrew), también en Windows."""
    home = os.path.expanduser("~")
    c = [shutil.which("netaudio"), os.path.join(home, ".local", "bin", "netaudio"),
         "/opt/homebrew/bin/netaudio", "/usr/local/bin/netaudio"]
    if IS_WIN:
        import glob
        appdata = os.environ.get("APPDATA", "")
        local = os.environ.get("LOCALAPPDATA", "")
        c += [os.path.join(home, ".local", "bin", "netaudio.exe"),
              os.path.join(home, "pipx", "venvs", "netaudio", "Scripts", "netaudio.exe"),
              os.path.join(local, "pipx", "pipx", "venvs", "netaudio", "Scripts", "netaudio.exe")]
        c += sorted(glob.glob(os.path.join(appdata, "Python", "*", "Scripts", "netaudio.exe")), reverse=True)
        c += sorted(glob.glob(os.path.join(local, "Programs", "Python", "*", "Scripts", "netaudio.exe")), reverse=True)
    return [x for x in c if x]


def find_netaudio(user_cmd):
    if user_cmd:
        if user_cmd == "internal":
            return internal_netaudio_cmd()
        p = os.path.expanduser(user_cmd)
        if os.path.isfile(p):          # ruta completa (también en Windows, con barras invertidas)
            return [p]
        return shlex.split(p, posix=not IS_WIN)
    for p in netaudio_candidates():
        if os.path.isfile(p) and (IS_WIN or os.access(p, os.X_OK)):
            return [p]
    return None


def main():
    p = argparse.ArgumentParser(description="Exporter Dante para Prometheus")
    p.add_argument("--port", type=int, default=9101)
    p.add_argument("--interface-ip", help="IP(s) del Mac en las redes de audio, separadas por comas "
                                         "(por defecto, todas las interfaces)")
    p.add_argument("--ping-interval", type=float, default=1.0)
    p.add_argument("--ping-timeout-ms", type=int, default=800)
    p.add_argument("--netaudio-cmd", help="Ruta/comando de netaudio (por defecto se busca solo)")
    p.add_argument("--netaudio-interval", type=float, default=30.0, help="Segundos entre consultas a netaudio")
    p.add_argument("--netaudio-timeout", type=float, default=90.0)
    p.add_argument("--no-ptp", action="store_true", help="No escuchar PTP (reloj líder)")
    p.add_argument("--no-netaudio", action="store_true", help="No usar netaudio (sólo mDNS + ping)")
    args = p.parse_args()

    store = Store()
    ips = [x.strip() for x in (args.interface_ip or "").split(",") if x.strip()]
    global NETAUDIO_INTERFACES
    NETAUDIO_INTERFACES = ",".join(ips)
    print("Interfaces: " + (", ".join(ips) if ips else "todas"))
    zc = Zeroconf(interfaces=ips) if ips else Zeroconf()
    listener = Listener(store)
    browsers = [ServiceBrowser(zc, t, listener) for t in SERVICE_TYPES]  # noqa: F841

    threading.Thread(target=ping_loop, args=(store, args.ping_interval, args.ping_timeout_ms), daemon=True).start()

    if not args.no_ptp:
        threading.Thread(target=ptp_loop, args=(store, ips), daemon=True).start()

    na_cmd = None if args.no_netaudio else find_netaudio(args.netaudio_cmd)
    if na_cmd:
        print(f"netaudio: {' '.join(na_cmd)} (cada {args.netaudio_interval:g}s)")
        threading.Thread(target=netaudio_loop,
                         args=(store, na_cmd, args.netaudio_interval, args.netaudio_timeout),
                         daemon=True).start()
    else:
        print("netaudio: no encontrado o desactivado -> sólo mDNS + ping "
              "(sin canales, suscripciones ni ancho de banda)")

    REGISTRY.register(DanteCollector(store, netaudio_stale=max(30.0, args.netaudio_interval * 4)))
    start_http_server(args.port)
    print(f"Exporter Dante en http://localhost:{args.port}/metrics  (Ctrl+C para salir)")
    try:
        while True:
            time.sleep(10)
            devs, na_devs, na_subs, na_ok, _, _ = store.snapshot()
            names = sorted(set(devs) | set(na_devs))
            line = ", ".join(f"{n} ({(devs.get(n) or {}).get('ip') or na_devs.get(n, {}).get('ip', '')})" for n in names) or "ninguno"
            _, lip, _, _ = store.ptp_snapshot(5.0)
            lname = next((n for n in names if ((devs.get(n) or {}).get("ip") or na_devs.get(n, {}).get("ip")) == lip), lip)
            extra_l = f" | líder: {lname}" if lip else " | líder: (ninguno visto)"
            extra = extra_l + ("" if na_ok is None else f" | netaudio: {'OK' if na_ok else 'ERROR'}, {len(na_subs)} suscripciones")
            print(f"[{time.strftime('%H:%M:%S')}] equipos: {line}{extra}")
    except KeyboardInterrupt:
        pass
    finally:
        zc.close()


if __name__ == "__main__":
    main()
