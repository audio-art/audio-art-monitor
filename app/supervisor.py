"""Arranca, vigila y para todas las piezas de Audio Art Monitor.

Piezas: Prometheus, Grafana y los exportadores Dante, RAVENNA y Wireless
(en la edición Wireless, solo Prometheus, Grafana y el exportador Wireless).
Dante y RAVENNA se reinician con la lista de adaptadores cableados cada vez que cambia.
"""
import json
import logging
import os
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import netifs

VERSION = "0.1.4"
LABELS = {"grafana": "Grafana (dashboards)", "prometheus": "Prometheus (datos)",
          "dante": "Monitor Dante", "ravenna": "Monitor RAVENNA / AES67", "wireless": "Monitor Wireless"}

# Ediciones: la app completa y la versión solo Wireless. Cada una con su nombre, carpeta de datos y
# puertos propios, para que se puedan instalar y abrir las dos a la vez en el mismo ordenador.
EDITIONS = {
    "full": {
        "name": "Audio Art Monitor",
        "order": ["prometheus", "grafana", "dante", "ravenna", "wireless"],
        "ports": {"grafana": 3300, "prometheus": 9390, "control": 9399,
                  "dante": 9101, "ravenna": 9877, "wireless": 9878},
        "home": "home.json",
    },
    "wireless": {
        "name": "Audio Art Wireless Monitor",
        "order": ["prometheus", "grafana", "wireless"],
        "ports": {"grafana": 3310, "prometheus": 9392, "control": 9398, "wireless": 9879},
        "home": "wireless.json",
    },
}

log = logging.getLogger("supervisor")
APP_DIR = Path(__file__).resolve().parent
REPO_DIR = APP_DIR.parent


def frozen():
    return getattr(sys, "frozen", False)


# ---------------------------------------------------------------- permiso de captura (macOS)
#
# El monitor RAVENNA lee PTP/SAP/mDNS directamente de la tarjeta (BPF, como tcpdump/Wireshark) porque
# a veces macOS no los entrega a las apps (driver de tarjeta de sonido virtual RAVENNA, switch boundary
# clock...). /dev/bpf* solo lo puede leer root; esto instala, con la contraseña del usuario y una sola
# vez, un pequeño servicio que da permiso de lectura al grupo "admin" (igual que ChmodBPF de Wireshark).

BPF_LABEL = "es.audio-art.bpf-access"
BPF_DIR = "/Library/Application Support/Audio Art"
BPF_INSTALLER = r"""#!/bin/bash
set -e
D="/Library/Application Support/Audio Art"
mkdir -p "$D"
cat > "$D/bpf-access.sh" <<'EOS'
#!/bin/bash
# Audio Art Monitor: permite a los administradores del Mac leer el tráfico de red (BPF).
# Quitar:  sudo launchctl bootout system/es.audio-art.bpf-access
#          sudo rm /Library/LaunchDaemons/es.audio-art.bpf-access.plist "/Library/Application Support/Audio Art/bpf-access.sh"
chgrp admin /dev/bpf* 2>/dev/null
chmod g+rw /dev/bpf* 2>/dev/null
exit 0
EOS
cat > /Library/LaunchDaemons/es.audio-art.bpf-access.plist <<'EOP'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>es.audio-art.bpf-access</string>
  <key>ProgramArguments</key><array><string>/bin/bash</string>
    <string>/Library/Application Support/Audio Art/bpf-access.sh</string></array>
  <key>RunAtLoad</key><true/>
  <key>StartInterval</key><integer>60</integer>
</dict></plist>
EOP
chown root:wheel "$D/bpf-access.sh" /Library/LaunchDaemons/es.audio-art.bpf-access.plist
chmod 755 "$D/bpf-access.sh"
chmod 644 /Library/LaunchDaemons/es.audio-art.bpf-access.plist
launchctl bootout system/es.audio-art.bpf-access 2>/dev/null || true
launchctl bootstrap system /Library/LaunchDaemons/es.audio-art.bpf-access.plist 2>/dev/null || \
  launchctl load -w /Library/LaunchDaemons/es.audio-art.bpf-access.plist
/bin/bash "$D/bpf-access.sh"
"""


def bpf_access_ok():
    """True si este usuario puede abrir algún /dev/bpf (o si no es un Mac)."""
    if sys.platform != "darwin":
        return True
    import glob
    devs = glob.glob("/dev/bpf*")
    return any(os.access(d, os.R_OK) for d in devs)


def install_bpf_access():
    """Pide la contraseña de administrador (diálogo de macOS) e instala el permiso. -> (ok, mensaje)"""
    if sys.platform != "darwin":
        return False, "solo hace falta en macOS"
    import tempfile
    fd, path = tempfile.mkstemp(prefix="aam-bpf-", suffix=".sh")
    with os.fdopen(fd, "w") as f:
        f.write(BPF_INSTALLER)
    script = ('do shell script "/bin/bash " & quoted form of "%s" with administrator privileges '
              'with prompt "%s necesita permiso para leer el reloj PTP y los anuncios de la red de audio '
              'directamente de la tarjeta de red (como Wireshark)."') % (path, APP_NAME)
    try:
        r = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=300)
    except (OSError, subprocess.SubprocessError) as e:
        return False, str(e)
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass
    if r.returncode != 0:
        msg = (r.stderr or r.stdout).strip()
        if "-128" in msg:
            msg = "cancelado"
        log.warning("permiso de captura: %s", msg)
        return False, msg
    ok = bpf_access_ok()
    log.info("permiso de captura instalado: %s", "ok" if ok else "sin efecto (¿el usuario no es administrador?)")
    return ok, "" if ok else "instalado, pero este usuario no es administrador del Mac"


def resource_dir():
    """Carpeta con Prometheus, Grafana, plugins y dashboards."""
    if os.environ.get("AAM_RESOURCES"):
        return Path(os.environ["AAM_RESOURCES"])
    if frozen() and sys.platform == "darwin":
        return Path(sys.executable).resolve().parent.parent / "Resources"
    if frozen():
        return Path(sys.executable).resolve().parent / "resources"
    return REPO_DIR / "build" / "runtime"


def detect_edition():
    """La edición la fija el empaquetado (resources/edition.json); AAM_EDITION la cambia para pruebas."""
    e = os.environ.get("AAM_EDITION", "")
    if not e:
        try:
            e = json.loads((resource_dir() / "edition.json").read_text(encoding="utf-8")).get("edition", "")
        except (OSError, ValueError):
            e = ""
    return e if e in EDITIONS else "full"


EDITION = detect_edition()
APP_NAME = EDITIONS[EDITION]["name"]
ORDER = EDITIONS[EDITION]["order"]
PORTS = EDITIONS[EDITION]["ports"]


def dashboards_dir():
    d = resource_dir() / "dashboards"
    return d if d.is_dir() else REPO_DIR / "dashboards"


def data_dir():
    if os.environ.get("AAM_DATA"):
        p = Path(os.environ["AAM_DATA"])
    elif sys.platform == "darwin":
        p = Path.home() / "Library" / "Application Support" / APP_NAME
    elif sys.platform.startswith("win"):
        p = Path(os.environ.get("APPDATA", Path.home())) / APP_NAME
    else:
        p = Path.home() / ".local" / "share" / APP_NAME.lower().replace(" ", "-")
    p.mkdir(parents=True, exist_ok=True)
    return p


def port_busy(port):
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.3)
        return s.connect_ex(("127.0.0.1", port)) == 0


def self_cmd(*args):
    if frozen():
        return [sys.executable, *args]
    return [sys.executable, str(APP_DIR / "audioart_monitor.py"), *args]


def exe(name):
    return name + (".exe" if sys.platform.startswith("win") else "")


def kill_tree(p):
    """Para un proceso y sus hijos. En Windows terminate() no avisa a los hijos (p. ej. los plugins de
    Grafana se quedarían abiertos), así que se usa taskkill /T."""
    if sys.platform.startswith("win"):
        subprocess.run(["taskkill", "/PID", str(p.pid), "/T", "/F"], capture_output=True,
                       creationflags=0x08000000)
    else:
        p.terminate()


class Proc:
    """Un proceso hijo con su registro y reinicio automático."""

    def __init__(self, sup, name):
        self.sup, self.name = sup, name
        self.p = None
        self.logf = None
        self.state = "parado"      # parado | arrancando | funcionando | esperando | error | no incluido | puerto ocupado
        self.detail = ""
        self.cmd = None
        self.env = None
        self.restarts = 0
        self.started = 0.0
        self.gen = 0               # cambia en cada start/stop: anula reintentos pendientes

    def start(self, cmd, env=None, detail="", retry=False):
        self.stop()
        if self.sup.stopping:
            return
        if not retry:
            self.restarts = 0
        port = PORTS.get(self.name)
        if port and port_busy(port):
            self.state, self.detail = "puerto ocupado", (
                "El puerto %d ya lo usa otro programa (¿la instalación antigua como servicio?)" % port)
            log.warning("%s: %s", self.name, self.detail)
            return
        self.cmd, self.env, self.detail, self.base_detail = cmd, env, detail, detail
        self.logf = open(self.sup.logs / (self.name + ".log"), "a", buffering=1)
        self.logf.write("\n==== %s arrancando: %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), " ".join(map(str, cmd))))
        kw = {}
        if sys.platform.startswith("win"):
            kw["creationflags"] = 0x08000000  # CREATE_NO_WINDOW
        else:
            kw["start_new_session"] = True
        try:
            self.p = subprocess.Popen(cmd, stdout=self.logf, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                      env={**os.environ, **(env or {}),
                                           "AAM_LOG_FILE": str(self.sup.logs / (self.name + ".log"))},
                                      cwd=str(self.sup.data), **kw)
        except OSError as e:
            self.state, self.detail = "error", str(e)
            log.error("%s: %s", self.name, e)
            return
        self.state, self.started = "arrancando", time.time()
        log.info("%s arrancado (pid %s)", self.name, self.p.pid)

    def stop(self, wait=5.0):
        self.gen += 1
        if self.p and self.p.poll() is None:
            kill_tree(self.p)
            try:
                self.p.wait(wait)
            except subprocess.TimeoutExpired:
                self.p.kill()
                self.p.wait(2)
        self.p = None
        if self.logf:
            self.logf.close()
            self.logf = None
        if self.state not in ("no incluido", "puerto ocupado"):
            self.state = "parado"

    def check(self):
        """Llamado cada 2 s: actualiza el estado y reinicia si se ha caído."""
        if not self.p:
            return
        rc = self.p.poll()
        if rc is None:
            port = PORTS.get(self.name)
            if self.state == "arrancando" and (not port or port_busy(port)):
                self.state = "funcionando"
            elif self.state == "arrancando" and time.time() - self.started > 60:
                self.state, self.detail = "error", "no responde en el puerto %s" % port
            return
        self.restarts += 1
        wait = min(30, 2 * self.restarts)
        self.state, self.detail = "error", "se ha parado (código %s); reintento en %d s" % (rc, wait)
        log.warning("%s: %s", self.name, self.detail)
        self.p = None
        if self.logf:
            self.logf.close()
            self.logf = None
        gen, cmd, env, detail = self.gen, self.cmd, self.env, getattr(self, 'base_detail', '')

        def later():
            time.sleep(wait)
            if not self.sup.stopping and self.p is None and self.gen == gen:
                self.start(cmd, env, detail, retry=True)
        threading.Thread(target=later, daemon=True).start()


class Supervisor:
    def __init__(self):
        self.res = resource_dir()
        self.data = data_dir()
        self.logs = self.data / "logs"
        self.logs.mkdir(exist_ok=True)
        self.settings = self.load_settings()
        self.procs = {n: Proc(self, n) for n in ORDER}
        self.adapters = []
        self.stopping = False
        self.netaudio = None

    # ------------------------------------------------------------------ ajustes
    def load_settings(self):
        f = self.data / "settings.json"
        s = {}
        if f.exists():
            try:
                s = json.loads(f.read_text(encoding="utf-8"))
            except ValueError:
                s = {}
        s.setdefault("grafana_admin_password", secrets.token_urlsafe(12))
        s.setdefault("iface", "auto")
        s.setdefault("subnet", "")
        s.setdefault("retention", "7d")
        s.setdefault("open_browser", True)
        f.write_text(json.dumps(s, indent=2), encoding="utf-8")
        return s

    # ------------------------------------------------------------------ configs
    def write_prometheus_config(self):
        iv = {"dante": "2s", "ravenna": "2s", "wireless": "1s"}
        jobs = [(n, PORTS[n], iv[n]) for n in ORDER if n in iv]
        lines = ["global:", "  scrape_interval: 5s", "  evaluation_interval: 5s", "scrape_configs:"]
        for job, port, iv in jobs:
            lines += ["  - job_name: %s" % job, "    scrape_interval: %s" % iv, "    scrape_timeout: %s" % iv,
                      "    static_configs:", "      - targets: ['127.0.0.1:%d']" % port]
        p = self.data / "prometheus.yml"
        p.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return p

    def write_dashboards(self, dest):
        """Copia los dashboards a la carpeta de datos con un botón arriba que dice la versión
        instalada ("Audio Art Monitor v0.1.4"), para que cada uno sepa qué versión tiene."""
        dest.mkdir(parents=True, exist_ok=True)
        for old in dest.glob("*.json"):
            old.unlink()
        link = {"title": "%s v%s" % (APP_NAME, VERSION), "type": "link", "icon": "info",
                "tooltip": "Versión instalada · ver versiones publicadas",
                "url": "https://github.com/audio-art/public/releases", "targetBlank": True}
        for f in sorted(dashboards_dir().glob("*.json")):
            try:
                d = json.loads(f.read_text(encoding="utf-8"))
                links = [x for x in d.get("links", []) if not str(x.get("title", "")).startswith(APP_NAME + " v")]
                d["links"] = [link] + links
                (dest / f.name).write_text(json.dumps(d, indent=2, ensure_ascii=False), encoding="utf-8")
            except (OSError, ValueError) as e:
                log.warning("dashboard %s: %s", f.name, e)
                shutil.copy2(f, dest / f.name)
        return dest

    def write_grafana_config(self):
        g = self.data / "grafana"
        dash = self.write_dashboards(g / "dashboards")
        prov = g / "provisioning"
        for sub in ("datasources", "dashboards", "plugins", "alerting", "notifiers"):
            (prov / sub).mkdir(parents=True, exist_ok=True)
        (g / "data").mkdir(parents=True, exist_ok=True)   # en Windows Grafana no la crea sola
        (prov / "datasources" / "prometheus.yml").write_text(
            "apiVersion: 1\n"
            "datasources:\n"
            "  - name: Prometheus\n"
            "    uid: prometheus\n"
            "    type: prometheus\n"
            "    access: proxy\n"
            "    url: http://127.0.0.1:%d\n"
            "    isDefault: true\n"
            "    editable: false\n"
            "    jsonData:\n"
            "      timeInterval: 1s\n" % PORTS["prometheus"], encoding="utf-8")
        (prov / "dashboards" / "audio-art.yml").write_text(
            "apiVersion: 1\n"
            "providers:\n"
            "  - name: audio-art\n"
            "    folder: Audio Art\n"
            "    type: file\n"
            "    disableDeletion: true\n"
            "    allowUiUpdates: true\n"
            "    updateIntervalSeconds: 30\n"
            "    options:\n"
            "      path: %s\n" % dash.as_posix(), encoding="utf-8")
        plugins = self.res / "grafana-plugins"
        home = dash / EDITIONS[EDITION]["home"]
        ini = g / "custom.ini"
        ini.write_text(f"""
[server]
http_addr = 127.0.0.1
http_port = {PORTS['grafana']}

[paths]
data = {(g / 'data').as_posix()}
logs = {(self.logs).as_posix()}
plugins = {(plugins if plugins.is_dir() else g / 'plugins').as_posix()}
provisioning = {prov.as_posix()}

[security]
admin_user = admin
admin_password = {self.settings['grafana_admin_password']}

[auth.anonymous]
enabled = true
org_name = Main Org.
org_role = Admin

[auth]
disable_login_form = false

[users]
default_theme = dark
default_language = es-ES

[dashboards]
default_home_dashboard_path = {home.as_posix()}

[analytics]
reporting_enabled = false
check_for_updates = false
check_for_plugin_updates = false
feedback_links_enabled = false

[news]
news_feed_enabled = false

[plugins]
preinstall_disabled = true
allow_loading_unsigned_plugins =

[log]
mode = console
level = warn
""", encoding="utf-8")
        return ini

    # ------------------------------------------------------------------ arranque
    def start_prometheus(self):
        binp = self.res / "prometheus" / exe("prometheus")
        if not binp.exists():
            self.procs["prometheus"].state, self.procs["prometheus"].detail = "no incluido", str(binp)
            return
        cfg = self.write_prometheus_config()
        self.procs["prometheus"].start([str(binp), "--config.file=" + str(cfg),
                                        "--storage.tsdb.path=" + str(self.data / "prometheus-data"),
                                        "--storage.tsdb.retention.time=" + self.settings["retention"],
                                        "--web.listen-address=127.0.0.1:%d" % PORTS["prometheus"]])

    def start_grafana(self):
        home = self.res / "grafana"
        binp = home / "bin" / exe("grafana")
        if not binp.exists():
            self.procs["grafana"].state, self.procs["grafana"].detail = "no incluido", str(binp)
            return
        ini = self.write_grafana_config()
        self.procs["grafana"].start([str(binp), "server", "--homepath", str(home), "--config", str(ini)],
                                    env={"GF_PLUGINS_PREINSTALL_DISABLED": "true"})

    def find_netaudio(self):
        """1) netaudio instalado por el usuario (pipx/pip, también netaudio.exe en Windows);
        2) si no, el netaudio que va dentro de la app ("internal")."""
        try:
            import dante_exporter
            c = dante_exporter.find_netaudio(None)
            if c:
                return c[0]
        except Exception as e:  # noqa
            log.warning("buscando netaudio: %s", e)
        import importlib.util
        if importlib.util.find_spec("netaudio") is not None:
            return "internal"
        return None

    def apply_adapters(self, found):
        if "dante" not in self.procs:      # edición Wireless: el monitor busca los equipos por su cuenta
            return
        ips = ",".join(ip for _, ip in found)
        names = ", ".join("%s %s" % x for x in found)
        if not found:
            for n in ("dante", "ravenna"):
                self.procs[n].stop()
                self.procs[n].state, self.procs[n].detail = "esperando", "Conecta un adaptador de red cableado con IP"
            log.info("sin adaptadores cableados con IP; Dante y RAVENNA esperando")
            return
        log.info("adaptadores: %s", names)
        dcmd = self_cmd("--run", "dante", "--interface-ip", ips)
        if self.netaudio:
            dcmd += ["--netaudio-cmd", self.netaudio]
        self.procs["dante"].start(dcmd, detail=names)
        self.procs["ravenna"].start(self_cmd("--run", "ravenna"), env={"BIND_IPS": ips}, detail=names)

    def start_all(self):
        self.netaudio = self.find_netaudio() if "dante" in self.procs else None
        log.info("%s %s · edición %s · recursos %s · datos %s · netaudio %s",
                 APP_NAME, VERSION, EDITION, self.res, self.data, self.netaudio or "no")
        self.start_prometheus()
        self.start_grafana()
        wcfg = self.data / "wireless-config.json"
        self.procs["wireless"].start(self_cmd("--run", "wireless", "-c", str(wcfg),
                                              "--port", str(PORTS["wireless"])))
        self.adapters = netifs.wired_ips(self.settings["iface"], self.settings["subnet"])
        self.apply_adapters(self.adapters)
        threading.Thread(target=self.watch, daemon=True).start()

    def watch(self):
        last_net = 0.0
        while not self.stopping:
            for p in self.procs.values():
                p.check()
            if time.time() - last_net >= 5:
                last_net = time.time()
                found = netifs.wired_ips(self.settings["iface"], self.settings["subnet"])
                if found != self.adapters:
                    self.adapters = found
                    self.apply_adapters(found)
            time.sleep(2)

    def stop_all(self):
        self.stopping = True
        # primero avisa a todos a la vez y luego espera (así no tarda la suma de todos)
        for n in reversed(ORDER):
            p = self.procs[n].p
            if p and p.poll() is None:
                kill_tree(p)
        for n in reversed(ORDER):
            self.procs[n].stop(wait=8.0)
        log.info("todo parado")

    # ------------------------------------------------------------------ estado
    def status(self):
        return {
            "version": VERSION,
            "app_name": APP_NAME,
            "edition": EDITION,
            "adapters": [{"iface": n, "ip": ip} for n, ip in self.adapters],
            "netaudio": self.netaudio,
            "grafana_url": "http://localhost:%d" % PORTS["grafana"],
            "grafana_admin_password": self.settings["grafana_admin_password"],
            "data_dir": str(self.data),
            "capture_needed": sys.platform == "darwin" and EDITION != "wireless",
            "capture_ok": bpf_access_ok(),
            "components": [{"id": n, "label": LABELS[n], "state": self.procs[n].state,
                            "detail": self.procs[n].detail, "port": PORTS[n]} for n in ORDER],
        }
