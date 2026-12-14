"""Audio Art Monitor: app que arranca los monitores Dante, RAVENNA y Wireless con Prometheus y Grafana.

    python3 app/audioart_monitor.py              -> abre la app (icono en la barra de menús del Mac)
    python3 app/audioart_monitor.py --headless   -> sin icono (Ctrl+C para cerrar)
    ... --run dante|ravenna|wireless [args]       -> uso interno: ejecuta un exportador
    ... --run netaudio [args]                     -> uso interno: netaudio incluido en la app
"""
import base64
import json
import logging
import os
import signal
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
for sub in ("dante", "ravenna/exporter", "wireless/exporter", "app"):
    p = str(REPO / sub)
    if p not in sys.path:
        sys.path.insert(0, p)


def hide_consoles_on_windows():
    """En Windows, que ping/netaudio/powershell lanzados desde la app no abran ventanas de consola."""
    if not sys.platform.startswith("win"):
        return
    import subprocess
    orig = subprocess.Popen.__init__

    def init(self, *a, **kw):
        kw["creationflags"] = kw.get("creationflags", 0) | 0x08000000  # CREATE_NO_WINDOW
        orig(self, *a, **kw)
    subprocess.Popen.__init__ = init


# ---------------------------------------------------------------- exportadores (procesos hijos)
def run_netaudio_cli(argv):
    """Ejecuta el netaudio incluido en la app como si fuera su comando de consola.
    Nunca deja escapar una excepción: en la app sin consola eso abriría un diálogo de error
    que se queda esperando y bloquea al exportador."""
    # Sin consola (app de Windows) no hay stdout/stderr: la salida JSON va al fichero que pide el exportador.
    if sys.stdout is None:
        out = os.environ.get("AAM_STDOUT_FILE") or os.devnull
        sys.stdout = open(out, "w", encoding="utf-8", errors="replace")
    if sys.stderr is None:
        log_file = os.environ.get("AAM_LOG_FILE")
        sys.stderr = open(log_file, "a", encoding="utf-8", errors="replace") if log_file else open(os.devnull, "w")
    os.environ.setdefault("NETAUDIO_NO_COLOR", "1")
    sys.argv = ["netaudio", *argv]
    rc = 0
    try:
        func = None
        try:
            from importlib.metadata import entry_points
            eps = entry_points()
            eps = eps.select(group="console_scripts") if hasattr(eps, "select") else eps.get("console_scripts", [])
            func = next((ep.load() for ep in eps if ep.name == "netaudio"), None)
        except Exception:  # noqa
            func = None
        if func is None:
            try:
                from netaudio.cli import main as func      # netaudio 0.6
            except ImportError:
                import netaudio
                func = getattr(netaudio, "main", None) or getattr(netaudio, "cli", None)
        if func is None:
            import runpy
            runpy.run_module("netaudio", run_name="__main__")
        else:
            r = func()
            rc = r if isinstance(r, int) else 0
    except SystemExit as e:
        rc = e.code if isinstance(e.code, int) else (0 if e.code is None else 1)
    except BaseException:  # noqa
        import traceback
        traceback.print_exc()
        rc = 1
    for st in (sys.stdout, sys.stderr):
        try:
            st.flush()
        except Exception:  # noqa
            pass
    return rc


def run_component(name, argv):
    hide_consoles_on_windows()
    if name == "netaudio":
        return sys.exit(run_netaudio_cli(argv))
    # En la app de Windows (sin consola) stdout/stderr no existen: se escriben en el registro del componente
    if (sys.stdout is None or sys.stderr is None) and os.environ.get("AAM_LOG_FILE"):
        f = open(os.environ["AAM_LOG_FILE"], "a", buffering=1, encoding="utf-8", errors="replace")
        sys.stdout = sys.stdout or f
        sys.stderr = sys.stderr or f
    for st in (sys.stdout, sys.stderr):      # registros en UTF-8 también en Windows
        try:
            st.reconfigure(encoding="utf-8", errors="replace", line_buffering=True)
        except (AttributeError, ValueError):
            pass
    if name == "dante":
        sys.argv = ["dante_exporter", *argv]
        import dante_exporter
        dante_exporter.main()
    elif name == "ravenna":
        sys.argv = ["ravenna_exporter", *argv]
        import ravenna_exporter
        ravenna_exporter.main()
    elif name == "wireless":
        sys.argv = ["wireless_exporter", *argv]
        import wireless_exporter
        wireless_exporter.main()
    else:
        sys.exit("componente desconocido: " + name)


# ---------------------------------------------------------------- panel de control web
def dashboards():
    """(título, ruta) de los dashboards. El primero es el que abre «Abrir dashboards»."""
    import supervisor
    if supervisor.EDITION == "wireless":
        return [("Monitor Wireless", "/d/audioart-wireless")]
    return [("Inicio", "/"), ("Wireless", "/d/audioart-wireless"),
            ("Dante", "/d/dante-netaudio"), ("RAVENNA / AES67", "/d/ravenna-aes67")]


def brand_file(name):
    import supervisor
    for d in (supervisor.resource_dir() / "brand", REPO / "wireless" / "grafana" / "brand"):
        if (d / name).exists():
            return d / name
    return None


def control_html(sup):
    logo = brand_file("banner_small.jpg")
    logo_src = ("data:image/jpeg;base64," + base64.b64encode(logo.read_bytes()).decode()) if logo else ""
    g = "http://localhost:%d" % __import__("supervisor").PORTS["grafana"]
    links = "".join('<a class="btn" href="%s%s" target="_blank">%s</a>' % (g, u, t) for t, u in dashboards())
    html = """<!doctype html><html lang="es"><head><meta charset="utf-8">
<title>Audio Art Monitor</title><meta name="viewport" content="width=device-width,initial-scale=1">
<style>
body{margin:0;background:#0b0c0e;color:#e6e6e6;font:15px -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif}
.wrap{max-width:820px;margin:0 auto;padding:24px}
img{width:100%%;border-radius:8px;display:block;background:#010001}
h1{font-size:20px;margin:22px 0 6px}
.web{color:#64db1a;text-decoration:none;font-weight:600;letter-spacing:1px}
.btns{display:flex;flex-wrap:wrap;gap:10px;margin:18px 0}
.btn{background:#64db1a;color:#0b0c0e;padding:10px 16px;border-radius:6px;text-decoration:none;font-weight:700}
.btn.sec{background:#24262b;color:#e6e6e6;border:1px solid #3a3d44;cursor:pointer;font:inherit}
.btn.quit{background:#e5484d;color:#fff;border:0;cursor:pointer;font:inherit;font-weight:700}
table{width:100%%;border-collapse:collapse;margin-top:8px}
td{padding:9px 8px;border-bottom:1px solid #22252a;vertical-align:top}
.st{font-weight:700;white-space:nowrap}
.ok{color:#64db1a}.warn{color:#f5a623}.bad{color:#e5484d}.off{color:#8a8a8a}
.small{color:#8a8a8a;font-size:13px}
code{background:#1b1d21;padding:1px 5px;border-radius:4px}
</style></head><body><div class="wrap">
<img src="%s" alt="Audio Art">
<h1>Audio Art Monitor <span class="small" id="ver"></span></h1>
<a class="web" href="https://www.audio-art.es" target="_blank">www.audio-art.es</a>
<div class="btns">%s</div>
<div id="cap" style="display:none;background:#2a2112;border:1px solid #f5a623;border-radius:8px;padding:12px 14px;margin:10px 0">
<b class="warn">Falta el permiso de captura de red</b><br>
<span class="small">El monitor RAVENNA lee el reloj PTP y los anuncios de la red de audio directamente de la tarjeta
(como Wireshark). Sin este permiso, en algunos Macs no ve el grandmaster ni los equipos. Se concede una sola vez
con tu contraseña.</span><br>
<button class="btn" style="margin-top:10px;border:0;cursor:pointer;font:inherit;font-weight:700" onclick="permiso(this)">Dar permiso de captura</button>
<span id="capmsg" class="small"></span></div>
<table id="t"></table>
<p id="ad" class="small"></p>
<p class="small" id="extra"></p>
<div class="btns"><button class="btn sec" onclick="fetch('/api/logs',{method:'POST'})">Abrir carpeta de registros</button>
<button class="btn quit" onclick="salir()">Cerrar Audio Art Monitor</button></div>
</div>
<script>
const cls={"funcionando":"ok","arrancando":"warn","esperando":"warn","parado":"off","no incluido":"bad","error":"bad","puerto ocupado":"bad"};
function esc(s){return String(s||"").replace(/[&<>]/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;"}[c]))}
async function upd(){
  try{
    const s=await (await fetch('/api/status')).json();
    document.getElementById('ver').textContent='v'+s.version;
    document.getElementById('t').innerHTML=s.components.map(c=>
      `<tr><td>${esc(c.label)}<br><span class="small">puerto ${c.port}</span></td>`+
      `<td class="st ${cls[c.state]||''}">${esc(c.state)}</td><td class="small">${esc(c.detail)}</td></tr>`).join('');
    document.getElementById('ad').innerHTML=s.edition==='wireless'?'Los equipos inalámbricos se buscan solos en todas las redes cableadas.':'Adaptadores de red cableados: '+
      (s.adapters.length?s.adapters.map(a=>`<code>${esc(a.iface)} ${esc(a.ip)}</code>`).join(' '):'ninguno (conecta uno con IP)')+
      '<br>netaudio: '+(s.netaudio==='internal'?'incluido en la app':(s.netaudio?esc(s.netaudio):'no disponible (sin canales, suscripciones ni ancho de banda)'));
    document.getElementById('cap').style.display=(s.capture_needed&&!s.capture_ok)?'block':'none';
    document.getElementById('extra').innerHTML='Para editar dashboards en Grafana: usuario <code>admin</code>, contraseña <code>'+
      esc(s.grafana_admin_password)+'</code>. Datos y registros en <code>'+esc(s.data_dir)+'</code>.';
  }catch(e){document.getElementById('t').innerHTML='<tr><td class="bad">Audio Art Monitor está cerrado.</td></tr>'}
}
async function permiso(b){b.disabled=true;document.getElementById('capmsg').textContent=' Esperando a la contraseña…';
  try{const r=await (await fetch('/api/bpf',{method:'POST'})).json();
    document.getElementById('capmsg').textContent=r.ok?' Listo: el monitor RAVENNA lo usará en unos segundos.':' No se pudo: '+r.msg;
  }catch(e){document.getElementById('capmsg').textContent=' Error: '+e}
  b.disabled=false;upd()}
async function salir(){if(confirm('¿Cerrar Audio Art Monitor? Se para toda la monitorización.')){
  await fetch('/api/quit',{method:'POST'}).catch(()=>{});document.body.innerHTML='<div class="wrap"><h1>Audio Art Monitor cerrado.</h1></div>'}}
upd();setInterval(upd,2000);
</script></body></html>""" % (logo_src, links)
    return html.replace("Audio Art Monitor", __import__("supervisor").APP_NAME)


def open_path(p):
    import subprocess
    if sys.platform == "darwin":
        subprocess.Popen(["open", str(p)])
    elif sys.platform.startswith("win"):
        os.startfile(str(p))  # noqa
    else:
        subprocess.Popen(["xdg-open", str(p)])


def start_control_server(sup, quit_cb):
    import supervisor

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def send(self, code, body, ctype="application/json"):
            b = body.encode() if isinstance(body, str) else body
            self.send_response(code)
            self.send_header("Content-Type", ctype + "; charset=utf-8")
            self.send_header("Content-Length", str(len(b)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(b)

        def do_GET(self):
            if self.path == "/api/status":
                self.send(200, json.dumps(sup.status()))
            elif self.path in ("/", "/index.html"):
                self.send(200, control_html(sup), "text/html")
            else:
                self.send(404, "{}")

        def do_POST(self):
            # Solo peticiones de la propia página (evita que otra web cierre la app)
            origin = self.headers.get("Origin", "")
            if origin and not origin.startswith(("http://localhost:%d" % supervisor.PORTS["control"],
                                                 "http://127.0.0.1:%d" % supervisor.PORTS["control"])):
                return self.send(403, "{}")
            if self.path == "/api/quit":
                self.send(200, "{}")
                threading.Thread(target=quit_cb, daemon=True).start()
            elif self.path == "/api/bpf":
                ok, msg = supervisor.install_bpf_access()
                self.send(200, json.dumps({"ok": ok, "msg": msg}))
            elif self.path == "/api/logs":
                open_path(sup.logs)
                self.send(200, "{}")
            else:
                self.send(404, "{}")

    srv = ThreadingHTTPServer(("127.0.0.1", supervisor.PORTS["control"]), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def open_when_ready(url, port, timeout=120):
    import supervisor
    t0 = time.time()
    while time.time() - t0 < timeout:
        if supervisor.port_busy(port):
            time.sleep(1.5)
            webbrowser.open(url)
            return
        time.sleep(1)


# ---------------------------------------------------------------- barra de menús (macOS)
def run_menubar(sup, quit_cb, control_url, grafana_url):
    import rumps
    import supervisor

    icon = brand_file("menubar.png") or brand_file("fav32.png")

    class MenuApp(rumps.App):
        def __init__(self):
            super().__init__(supervisor.APP_NAME, title=None if icon else "AA",
                             icon=str(icon) if icon else None, template=False, quit_button=None)
            self.status_item = rumps.MenuItem("Arrancando…")
            dash = dashboards()
            items = [rumps.MenuItem("Abrir dashboards", callback=lambda _: webbrowser.open(grafana_url + dash[0][1]))]
            for t, u in dash[1:]:
                items.append(rumps.MenuItem("   " + t, callback=lambda _, u=u: webbrowser.open(grafana_url + u)))
            items += [None, self.status_item,
                      rumps.MenuItem("Estado de los monitores…", callback=lambda _: webbrowser.open(control_url)),
                      rumps.MenuItem("Carpeta de registros", callback=lambda _: open_path(sup.logs)),
                      rumps.MenuItem("Dar permiso de captura de red…", callback=self.permiso),
                      None,
                      rumps.MenuItem("Visitar www.audio-art.es",
                                     callback=lambda _: webbrowser.open("https://www.audio-art.es")),
                      rumps.MenuItem("Salir de " + supervisor.APP_NAME, callback=self.salir, key="q")]
            self.menu = items
            self._timer = rumps.Timer(self.refresh, 3)
            self._timer.start()

        def refresh(self, _):
            comps = sup.status()["components"]
            ok = sum(1 for c in comps if c["state"] == "funcionando")
            bad = [c["label"] for c in comps if c["state"] in ("error", "puerto ocupado", "no incluido")]
            self.status_item.title = ("● %d de %d funcionando" % (ok, len(comps))) + (
                "  ·  revisar: " + ", ".join(bad) if bad else "")

        def permiso(self, _):
            def go():
                ok, msg = supervisor.install_bpf_access()
                rumps.notification(supervisor.APP_NAME, "Permiso de captura de red",
                                   "Concedido. El monitor RAVENNA lo usará en unos segundos." if ok else "No se pudo: " + msg)
            threading.Thread(target=go, daemon=True).start()

        def salir(self, _):
            quit_cb(exit_process=False)
            rumps.quit_application()

    MenuApp().run()


# ---------------------------------------------------------------- bandeja del sistema (Windows)
def run_tray(sup, quit_cb, control_url, grafana_url):
    import pystray
    import supervisor
    from PIL import Image

    icon_file = brand_file("icon_256.png") or brand_file("fav32.png")
    image = Image.open(icon_file) if icon_file else Image.new("RGB", (64, 64), (100, 219, 26))

    def status_text(_item=None):
        comps = sup.status()["components"]
        ok = sum(1 for c in comps if c["state"] == "funcionando")
        return "● %d de %d funcionando" % (ok, len(comps))

    def opener(url):
        return lambda icon, item: webbrowser.open(url)

    def salir(icon, item):
        icon.visible = False
        quit_cb(exit_process=False)
        icon.stop()

    dash = dashboards()
    items = [pystray.MenuItem("Abrir dashboards", opener(grafana_url + dash[0][1]), default=True)]
    items += [pystray.MenuItem("   " + t, opener(grafana_url + u)) for t, u in dash[1:]]
    items += [pystray.Menu.SEPARATOR,
              pystray.MenuItem(status_text, None, enabled=False),
              pystray.MenuItem("Estado de los monitores…", opener(control_url)),
              pystray.MenuItem("Carpeta de registros", lambda icon, item: open_path(sup.logs)),
              pystray.Menu.SEPARATOR,
              pystray.MenuItem("Visitar www.audio-art.es", opener("https://www.audio-art.es")),
              pystray.MenuItem("Salir de " + supervisor.APP_NAME, salir)]
    icon = pystray.Icon(supervisor.APP_NAME.replace(" ", ""), image, supervisor.APP_NAME, pystray.Menu(*items))

    def refresher():
        while icon.visible or not sup.stopping:
            time.sleep(3)
            try:
                icon.update_menu()
            except Exception:  # noqa
                pass
    threading.Thread(target=refresher, daemon=True).start()
    icon.run()


# ---------------------------------------------------------------- principal
def main():
    if len(sys.argv) > 2 and sys.argv[1] == "--run":
        return run_component(sys.argv[2], sys.argv[3:])

    import supervisor
    headless = "--headless" in sys.argv
    control_url = "http://localhost:%d/" % supervisor.PORTS["control"]
    grafana_url = "http://localhost:%d" % supervisor.PORTS["grafana"]

    hide_consoles_on_windows()
    if supervisor.port_busy(supervisor.PORTS["control"]):
        # Ya está abierta: muestra el panel y sal.
        webbrowser.open(control_url)
        return

    sup = supervisor.Supervisor()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
                        handlers=[logging.FileHandler(sup.logs / "app.log", encoding="utf-8"), logging.StreamHandler()])
    done = threading.Event()
    lock = threading.Lock()

    def quit_cb(exit_process=True):
        if not lock.acquire(blocking=False):
            return
        sup.stop_all()
        done.set()
        if exit_process:
            os._exit(0)

    signal.signal(signal.SIGTERM, lambda *_: quit_cb())
    signal.signal(signal.SIGINT, lambda *_: quit_cb())
    start_control_server(sup, quit_cb)
    sup.start_all()
    if sup.settings.get("open_browser", True):
        threading.Thread(target=open_when_ready, args=(grafana_url + dashboards()[0][1], supervisor.PORTS["grafana"]),
                         daemon=True).start()

    if not headless and sys.platform == "darwin":
        try:
            run_menubar(sup, quit_cb, control_url, grafana_url)
            quit_cb()
            return
        except ImportError:
            logging.warning("rumps no disponible: sin icono en la barra de menús")
    if not headless and sys.platform.startswith("win"):
        try:
            run_tray(sup, quit_cb, control_url, grafana_url)
            quit_cb()
            return
        except ImportError:
            logging.warning("pystray no disponible: sin icono en la bandeja")
    if not headless:
        webbrowser.open(control_url)
    while not done.is_set():
        time.sleep(1)


if __name__ == "__main__":
    main()
