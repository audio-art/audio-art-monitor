"""Genera dashboards/home.json: página de inicio de Audio Art Monitor (banner, estado y accesos)."""
import base64
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
BRAND = HERE.parent / "wireless" / "grafana" / "brand"
GREEN, RED, ORANGE = "#64db1a", "#e5484d", "#f5a623"

banner = "data:image/jpeg;base64," + base64.b64encode((BRAND / "banner_small.jpg").read_bytes()).decode()
_id = [0]


def nid():
    _id[0] += 1
    return _id[0]


def up_stat(title, job, x, uid):
    return {
        "id": nid(), "type": "stat", "title": title,
        "gridPos": {"x": x, "y": 8, "w": 8, "h": 4},
        "datasource": {"type": "prometheus", "uid": "prometheus"},
        "links": [{"title": "Abrir " + title, "url": "/d/" + uid}],
        "targets": [{"refId": "A", "expr": 'max(up{job="%s"}) or vector(0)' % job, "instant": True}],
        "options": {"reduceOptions": {"calcs": ["lastNotNull"]}, "colorMode": "background",
                    "graphMode": "none", "textMode": "value", "justifyMode": "center"},
        "fieldConfig": {"defaults": {
            "mappings": [{"type": "value", "options": {
                "1": {"text": "Funcionando", "color": GREEN},
                "0": {"text": "Sin datos", "color": "#555555"}}}],
            "thresholds": {"mode": "absolute", "steps": [{"color": "#555555", "value": None},
                                                         {"color": GREEN, "value": 1}]}},
            "overrides": []},
    }


def button(title, sub, uid, x):
    return {
        "id": nid(), "type": "text", "title": "", "transparent": True,
        "gridPos": {"x": x, "y": 12, "w": 8, "h": 3},
        "options": {"mode": "html", "content":
                    '<a href="/d/%s" style="display:flex;flex-direction:column;justify-content:center;'
                    'align-items:center;height:100%%;background:#16181c;border:1px solid #2a2d33;'
                    'border-radius:8px;text-decoration:none">'
                    '<span style="color:%s;font-size:20px;font-weight:700">%s →</span>'
                    '<span style="color:#9a9a9a;font-size:13px;margin-top:4px">%s</span></a>'
                    % (uid, GREEN, title, sub)},
    }


panels = [
    {"id": nid(), "type": "text", "title": "", "transparent": True,
     "gridPos": {"x": 0, "y": 0, "w": 24, "h": 8},
     "options": {"mode": "html", "content":
                 '<a href="https://www.audio-art.es" target="_blank" style="display:block;height:100%;'
                 'text-decoration:none"><div style="height:100%;display:flex;flex-direction:column;'
                 'align-items:center;justify-content:center;background:#010001;border-radius:8px;'
                 'overflow:hidden;padding:4px 0 6px"><img src="' + banner + '" alt="Audio Art" '
                 'style="flex:1 1 auto;min-height:0;max-width:100%;object-fit:contain">'
                 '<div style="flex:0 0 auto;color:' + GREEN + ';font-size:17px;font-weight:700;'
                 'letter-spacing:2px;line-height:1.3">www.audio-art.es</div></div></a>'}},
    up_stat("Wireless", "wireless", 0, "audioart-wireless"),
    up_stat("Dante", "dante", 8, "dante-netaudio"),
    up_stat("RAVENNA / AES67", "ravenna", 16, "ravenna-aes67"),
    button("Wireless", "Shure · Sennheiser · Wisycom", "audioart-wireless", 0),
    button("Dante", "Equipos, reloj y suscripciones", "dante-netaudio", 8),
    button("RAVENNA / AES67", "PTP, equipos y streams", "ravenna-aes67", 16),
]

dash = {
    "uid": "audioart-home", "title": "Audio Art Monitor", "tags": ["audio-art"],
    "timezone": "browser", "refresh": "5s", "schemaVersion": 39, "version": 1,
    "time": {"from": "now-15m", "to": "now"}, "editable": True, "graphTooltip": 0,
    "links": [{"title": "audio-art.es", "type": "link", "url": "https://www.audio-art.es",
               "targetBlank": True, "icon": "external link"}],
    "templating": {"list": []}, "annotations": {"list": []},
    "panels": panels,
}
out = HERE / "home.json"
out.write_text(json.dumps(dash, ensure_ascii=False, indent=2), encoding="utf-8")
print("escrito", out)
