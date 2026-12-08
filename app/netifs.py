"""Adaptadores de red cableados con IP (sin Wi-Fi, VPN, puentes...).

Misma lógica que los lanzadores de los servicios (dante-launcher.sh / ravenna-launcher.sh),
en Python para que la app funcione en macOS y, más adelante, en Windows.
"""
import os
import re
import subprocess
import sys

SKIP_PREFIXES = ("lo", "utun", "bridge", "awdl", "llw", "gif", "stf", "anpi", "vmnet", "ipsec", "ppp",
                 "docker", "veth", "br-", "virbr", "tailscale", "zt")


def _run(cmd, timeout=5):
    kw = {"creationflags": 0x08000000} if sys.platform.startswith("win") else {}   # sin ventana de consola
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, **kw).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def _mac_wifi_devices():
    out = _run(["networksetup", "-listallhardwareports"])
    devs, wifi = set(), False
    for line in out.splitlines():
        if line.startswith("Hardware Port:"):
            wifi = ("Wi-Fi" in line) or ("AirPort" in line)
        elif line.startswith("Device:") and wifi:
            devs.add(line.split(":", 1)[1].strip())
    return devs


def _skip(name):
    return name.startswith(SKIP_PREFIXES) or re.match(r"^ap\d", name) is not None


def wired_ips(iface="auto", subnet=""):
    """Lista [(interfaz, ip)] ordenada. iface: "auto" o "en7,en8". subnet: prefijos "10.17.197.,192.168.10."."""
    test = os.environ.get("AAM_TEST_ADAPTERS_FILE")   # solo para pruebas: líneas "eth0 192.0.2.2"
    if test:
        try:
            return sorted(tuple(l.split()[:2]) for l in open(test) if len(l.split()) >= 2)
        except OSError:
            return []
    fixed = [x.strip() for x in iface.split(",") if x.strip()] if iface and iface != "auto" else None
    prefixes = [x.strip() for x in (subnet or "").split(",") if x.strip()]
    found = []
    if sys.platform == "darwin":
        wifi = set() if fixed else _mac_wifi_devices()
        names = fixed or _run(["ifconfig", "-l"]).split()
        for n in names:
            if _skip(n) or n in wifi:
                continue
            ip = _run(["ipconfig", "getifaddr", n]).strip()
            if ip:
                found.append((n, ip))
    elif sys.platform.startswith("win"):
        found = _windows_ips(fixed)
    else:
        out = _run(["ip", "-4", "-o", "addr", "show"])
        for m in re.finditer(r"\d+: (\S+)\s+inet (\d+\.\d+\.\d+\.\d+)/\d+", out):
            n, ip = m.group(1), m.group(2)
            if fixed and n not in fixed:
                continue
            if not fixed and (_skip(n) or n.startswith("wl")):
                continue
            found.append((n, ip))
    found = [(n, ip) for n, ip in found if not ip.startswith("127.")]
    if prefixes:
        found = [(n, ip) for n, ip in found if any(ip.startswith(p) for p in prefixes)]
    return sorted(set(found), key=lambda x: x[1])


def _windows_ips(fixed):
    """Windows: adaptadores Ethernet (802.3) activos, sin Wi-Fi ni adaptadores virtuales."""
    out = _run(["powershell", "-NoProfile", "-NonInteractive", "-Command",
                "Get-NetIPAddress -AddressFamily IPv4 | ForEach-Object { $a=Get-NetAdapter -InterfaceIndex "
                "$_.InterfaceIndex -ErrorAction SilentlyContinue; if ($a -and $a.Status -eq 'Up' -and "
                "$a.MediaType -eq '802.3' -and $a.Virtual -ne $true) { $a.Name + '|' + $_.IPAddress } }"], timeout=15)
    res = []
    for line in out.splitlines():
        if "|" in line:
            n, ip = line.strip().split("|", 1)
            if not fixed or n in fixed:
                res.append((n, ip))
    return res


if __name__ == "__main__":
    for n, ip in wired_ips():
        print(n, ip)
