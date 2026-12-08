#!/usr/bin/env python3
"""
Aplica la imagen de Audio Art (banner, colores, enlace a la web) a cualquier
dashboard de Grafana: Dante, RAVENNA/AES67, etc.

Dos formas de usarlo:

  1) Dashboard guardado en un fichero (p.ej. el de Dante, que Grafana carga solo):
       python3 tools/aplicar_marca.py --file ~/dante-monitor-mac/grafana/dashboards/dante-red-audio.json

  2) Dashboard importado a mano en Grafana (p.ej. el de RAVENNA), por la API:
       python3 tools/aplicar_marca.py --grafana http://localhost:3000 --user admin --password admin \
               --title "RAVENNA"

Hace copia de seguridad (.antes-marca.json) y se puede ejecutar varias veces:
si el dashboard ya tiene la cabecera, la sustituye en vez de añadir otra.
"""
import argparse
import base64
import json
import os
import shutil
import sys
import urllib.error
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
BRAND = os.path.join(HERE, "..", "grafana", "brand")
MARK = "audioart-header"
HEADER_H = 5

GREEN, LIME, RED, ORANGE, YELLOW = "#64db1a", "#c0ec24", "#e5484d", "#f5a623", "#f2cc0c"
COLOR_MAP = {
    "green": GREEN, "semi-dark-green": GREEN, "dark-green": "#4fb012", "light-green": LIME,
    "super-light-green": LIME, "#73bf69": GREEN, "#56a64b": GREEN, "#37872d": "#4fb012",
    "#96d98d": LIME, "#299c46": GREEN, "#7eb26d": GREEN,
    "red": RED, "semi-dark-red": RED, "dark-red": "#c4161c", "#f2495c": RED, "#e02f44": RED,
    "#c4162a": "#c4161c", "#d44a3a": RED,
    "orange": ORANGE, "semi-dark-orange": ORANGE, "#ff9830": ORANGE, "#fa6400": ORANGE,
    "yellow": YELLOW, "#fade2a": YELLOW,
}


def b64(name, mime):
    with open(os.path.join(BRAND, name), "rb") as f:
        return "data:%s;base64,%s" % (mime, base64.b64encode(f.read()).decode())


def header_panel(title, subtitle):
    banner = b64("banner_small.jpg", "image/jpeg")
    html = (
        '<!-- %s -->'
        '<div style="height:100%%;display:flex;align-items:center;gap:28px;background:#010001;'
        'border-radius:6px;overflow:hidden;padding:0 24px">'
        '<img src="%s" alt="Audio Art" style="height:100%%;max-height:150px;object-fit:contain">'
        '<div><div style="color:%s;font-size:30px;font-weight:700;letter-spacing:1px">%s</div>'
        '<div style="color:#bdbdbd;font-size:14px;margin-top:6px">%s</div>'
        '<div style="color:#7a7a7a;font-size:12px;margin-top:4px">Audio Art · Broadcast Audio Solutions · '
        '<a href="https://www.audio-art.es" target="_blank" style="color:%s">audio-art.es</a></div></div></div>'
    ) % (MARK, banner, GREEN, title, subtitle, LIME)
    return {"id": 9000, "type": "text", "title": "", "transparent": True,
            "gridPos": {"x": 0, "y": 0, "w": 24, "h": HEADER_H},
            "options": {"mode": "html", "content": html}}


def is_header(p):
    return p.get("type") == "text" and MARK in json.dumps(p.get("options", {}))


def recolor(obj):
    n = 0
    if isinstance(obj, dict):
        for k, v in list(obj.items()):
            if k in ("color", "fixedColor") and isinstance(v, str) and v.lower() in COLOR_MAP:
                obj[k] = COLOR_MAP[v.lower()]
                n += 1
            else:
                n += recolor(v)
    elif isinstance(obj, list):
        for v in obj:
            n += recolor(v)
    return n


def brand(dash, title=None, subtitle=None):
    panels = dash.setdefault("panels", [])
    had = any(is_header(p) for p in panels)
    panels[:] = [p for p in panels if not is_header(p)]
    if not had:                                   # bajar todo para dejar sitio a la cabecera
        for p in panels:
            p.setdefault("gridPos", {})["y"] = p.get("gridPos", {}).get("y", 0) + HEADER_H
            for sub in p.get("panels", []):       # paneles dentro de filas plegadas
                sub.setdefault("gridPos", {})["y"] = sub.get("gridPos", {}).get("y", 0) + HEADER_H
    t = (title or dash.get("title", "Monitor")).replace(" · Audio Art", "")
    hp = header_panel(t, subtitle or "Monitorización en tiempo real")
    ids = [p.get("id", 0) for p in panels] + [s.get("id", 0) for p in panels for s in p.get("panels", [])]
    hp["id"] = max(ids + [0]) + 1
    panels.insert(0, hp)
    n = recolor(panels)
    if not dash["title"].endswith("Audio Art"):
        dash["title"] = dash["title"] + " · Audio Art"
    links = dash.setdefault("links", [])
    if not any("audio-art.es" in (l.get("url") or "") for l in links):
        links.append({"title": "audio-art.es", "type": "link", "url": "https://www.audio-art.es",
                      "targetBlank": True, "icon": "external link"})
    tags = dash.setdefault("tags", [])
    if "audio-art" not in tags:
        tags.append("audio-art")
    dash["style"] = "dark"
    return n, had


def api(base, user, pw, path, body=None):
    req = urllib.request.Request(base.rstrip("/") + path, data=json.dumps(body).encode() if body else None,
                                 headers={"Content-Type": "application/json", "Accept": "application/json"})
    req.add_header("Authorization", "Basic " + base64.b64encode(("%s:%s" % (user, pw)).encode()).decode())
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read().decode())


def main():
    ap = argparse.ArgumentParser(description="Aplica la marca Audio Art a dashboards de Grafana")
    ap.add_argument("--file", action="append", help="fichero JSON del dashboard (repetible)")
    ap.add_argument("--grafana", help="URL de Grafana, p.ej. http://localhost:3000")
    ap.add_argument("--user", default="admin")
    ap.add_argument("--password", default="admin")
    ap.add_argument("--title", action="append", help="texto que contiene el título del dashboard (repetible)")
    ap.add_argument("--subtitle", help="subtítulo de la cabecera")
    a = ap.parse_args()
    if not a.file and not a.grafana:
        ap.print_help()
        sys.exit(1)

    for f in a.file or []:
        f = os.path.expanduser(f)
        with open(f) as fh:
            data = json.load(fh)
        dash = data.get("dashboard", data)
        shutil.copy(f, f.replace(".json", "") + ".antes-marca.json")
        n, had = brand(dash, subtitle=a.subtitle)
        with open(f, "w") as fh:
            json.dump(data, fh, indent=2, ensure_ascii=False)
        print("OK  %s  ->  \"%s\"  (%d colores cambiados%s)" % (f, dash["title"], n, ", cabecera actualizada" if had else ""))

    if a.grafana:
        for q in a.title or [""]:
            hits = api(a.grafana, a.user, a.password, "/api/search?type=dash-db&query=" + urllib.parse.quote(q))
            if not hits:
                print("No encuentro ningún dashboard con \"%s\"" % q)
            for h in hits:
                if h.get("uid") == "audioart-wireless":
                    continue
                full = api(a.grafana, a.user, a.password, "/api/dashboards/uid/" + h["uid"])
                dash, meta = full["dashboard"], full.get("meta", {})
                if meta.get("provisioned") and not meta.get("canSave", True):
                    print("SALTO %s: está cargado desde un fichero; usa --file %s" % (h["title"], meta.get("provisionedExternalId", "")))
                    continue
                os.makedirs("copias-dashboards", exist_ok=True)
                with open(os.path.join("copias-dashboards", h["uid"] + ".antes-marca.json"), "w") as fh:
                    json.dump(full, fh, indent=2, ensure_ascii=False)
                n, had = brand(dash, subtitle=a.subtitle)
                body = {"dashboard": dash, "overwrite": True, "message": "Marca Audio Art"}
                if meta.get("folderUid"):
                    body["folderUid"] = meta["folderUid"]
                try:
                    api(a.grafana, a.user, a.password, "/api/dashboards/db", body)
                    print("OK  %s  ->  \"%s\"  (%d colores cambiados)" % (h["title"], dash["title"], n))
                except urllib.error.HTTPError as e:
                    print("ERROR guardando %s: %s %s" % (h["title"], e.code, e.read().decode()[:200]))


if __name__ == "__main__":
    main()
