import json
DS = {"type": "prometheus", "uid": "${datasource}"}
pid = [0]
def nid():
    pid[0] += 1; return pid[0]

def tgt(expr, legend="", instant=False, fmt="time_series", ref="A"):
    t = {"datasource": DS, "expr": expr, "refId": ref, "legendFormat": legend}
    if instant: t.update({"instant": True, "range": False, "format": "table"})
    else: t["format"] = fmt
    return t

def stat(title, expr, x, w, unit="none", text_field=None, thresholds=None, mappings=None, desc=""):
    p = {"id": nid(), "type": "stat", "title": title, "description": desc, "datasource": DS,
         "gridPos": {"x": x, "y": 0, "w": w, "h": 4},
         "options": {"colorMode": "background", "graphMode": "none", "justifyMode": "center",
                     "textMode": "value", "wideLayout": True,
                     "reduceOptions": {"calcs": ["lastNotNull"], "values": False, "fields": ""}},
         "fieldConfig": {"defaults": {"unit": unit, "mappings": mappings or [],
                     "color": {"mode": "thresholds"},
                     "thresholds": {"mode": "absolute", "steps": thresholds or [{"color": "blue", "value": None}]}},
                     "overrides": []},
         "targets": [tgt(expr, instant=bool(text_field))]}
    if text_field:
        p["options"]["reduceOptions"]["fields"] = f"/^{text_field}$/"
        p["options"]["colorMode"] = "background"
    return p

def org(exclude, rename, order=None):
    ex = {k: True for k in exclude}
    o = {"id": "organize", "options": {"excludeByName": ex, "renameByName": rename,
                                        "indexByName": {k: i for i, k in enumerate(order or [])}}}
    return o

def table(title, expr, gp, exclude, rename, order, overrides, value_name="Value", desc=""):
    return {"id": nid(), "type": "table", "title": title, "description": desc, "datasource": DS,
            "gridPos": gp,
            "options": {"showHeader": True, "cellHeight": "sm", "footer": {"show": False}},
            "fieldConfig": {"defaults": {"custom": {"align": "auto", "filterable": True,
                                                    "cellOptions": {"type": "auto"}}}, "overrides": overrides},
            "targets": [tgt(expr, instant=True)],
            "transformations": [org(exclude, rename, order)]}

def color_text_override(field, mapping):
    return {"matcher": {"id": "byName", "options": field},
            "properties": [{"id": "custom.cellOptions", "value": {"type": "color-background", "mode": "basic"}},
                           {"id": "mappings", "value": [{"type": "value", "options": mapping}]}]}

ONOFF = {"1": {"text": "ONLINE", "color": "green", "index": 0},
         "0": {"text": "OFFLINE", "color": "red", "index": 1}}
ACTIVE = {"1": {"text": "ACTIVO", "color": "green", "index": 0},
          "0": {"text": "CADUCADO", "color": "orange", "index": 1}}
CLOCK = {"OK": {"text": "OK", "color": "green", "index": 0},
         "MISMATCH": {"text": "GM DISTINTO", "color": "red", "index": 1},
         "NO_GM": {"text": "SIN GM", "color": "red", "index": 2},
         "UNKNOWN": {"text": "?", "color": "text", "index": 3}}

BASE_EX = ["Time", "__name__", "job", "instance"]
panels = []
D = '{domain=~"$domain"}'
panels += [
    stat("Grandmaster PTP", f'ravenna_ptp_grandmaster_info{D}', 0, 6, text_field="gm_name",
         thresholds=[{"color": "green", "value": None}],
         desc="Equipo elegido como grandmaster por BMCA (nombre por mDNS o IP)."),
    stat("GM Clock ID", f'ravenna_ptp_grandmaster_info{D}', 6, 5, text_field="gm_id",
         thresholds=[{"color": "green", "value": None}]),
    stat("Grandmaster presente", f'min(ravenna_ptp_grandmaster_present{D})', 11, 3,
         mappings=[{"type": "value", "options": {"1": {"text": "SÍ", "color": "green"},
                                                  "0": {"text": "NO", "color": "red"}}}],
         thresholds=[{"color": "red", "value": None}, {"color": "green", "value": 1}]),
    stat("Equipos online", "aes67_devices_online", 14, 2),
    stat("Streams activos", "aes67_streams_active", 16, 2),
    stat("Streams con reloj incorrecto", "count(aes67_stream_clock_match == 0) or vector(0)", 18, 3,
         thresholds=[{"color": "green", "value": None}, {"color": "red", "value": 1}],
         desc="Streams cuyo SDP (a=ts-refclk) apunta a un grandmaster que no es el actual."),
    stat("Cambios de GM (24 h)", f"sum(increase(ravenna_ptp_grandmaster_changes_total{D}[24h])) or vector(0)", 21, 3,
         thresholds=[{"color": "green", "value": None}, {"color": "orange", "value": 1}]),
]
panels.append({
    "id": nid(), "type": "state-timeline", "title": "Histórico de grandmaster (líder PTP)", "datasource": DS,
    "gridPos": {"x": 0, "y": 4, "w": 12, "h": 7},
    "options": {"showValue": "never", "mergeValues": True, "rowHeight": 0.8,
                "legend": {"showLegend": False}, "tooltip": {"mode": "single"}},
    "fieldConfig": {"defaults": {"color": {"mode": "thresholds"},
                                 "thresholds": {"mode": "absolute", "steps": [{"color": "green", "value": None}]},
                                 "mappings": [{"type": "value", "options": {"1": {"text": "GM", "color": "green"}}}]},
                    "overrides": []},
    "targets": [tgt(f'ravenna_ptp_grandmaster_info{D}', "D{{domain}} · {{gm_name}} ({{gm_id}})")]})
panels.append(table("Relojes PTP que emiten Announce",
    f'ravenna_ptp_announce_source_info{D}', {"x": 12, "y": 4, "w": 12, "h": 7},
    BASE_EX + ["port", "gm_id"],
    {"domain": "Dominio", "clock_id": "Clock ID", "source_ip": "IP", "source_name": "Equipo",
     "priority1": "P1", "priority2": "P2", "clock_class": "Class", "steps_removed": "Saltos", "Value": "Estado"},
    ["domain", "source_name", "source_ip", "clock_id", "priority1", "clock_class", "priority2", "steps_removed", "Value"],
    [color_text_override("Estado", {"1": {"text": "ANUNCIANDO", "color": "green", "index": 0},
                                     "0": {"text": "SILENCIO", "color": "red", "index": 1}})],
    desc="Master y boundary clocks. P1/Class/P2 son los valores BMCA del grandmaster que anuncian."))
panels.append(table("Equipos RAVENNA / AES67", "aes67_device_info", {"x": 0, "y": 11, "w": 24, "h": 8},
    BASE_EX,
    {"name": "Equipo", "ip": "IP", "host": "Host mDNS", "source": "Descubierto por",
     "tx_streams": "Streams TX", "Value": "Estado"},
    ["Value", "name", "ip", "host", "tx_streams", "source"],
    [color_text_override("Estado", ONOFF),
     {"matcher": {"id": "byName", "options": "Estado"}, "properties": [{"id": "custom.width", "value": 110}]}]))
panels.append(table("Streams AES67 / RAVENNA", "aes67_stream_info", {"x": 0, "y": 19, "w": 24, "h": 10},
    BASE_EX + ["origin_ip"],
    {"name": "Stream", "sender": "Emisor", "mcast": "Multicast", "port": "Puerto", "encoding": "Formato",
     "rate": "Hz", "channels": "Canales", "ptime": "ptime ms", "ref_gm": "GM referenciado (SDP)",
     "ref_domain": "Dom", "clock": "Reloj", "discovery": "Vía", "Value": "Estado"},
    ["Value", "clock", "name", "sender", "mcast", "port", "channels", "encoding", "rate", "ptime",
     "ref_gm", "ref_domain", "discovery"],
    [color_text_override("Estado", ACTIVE), color_text_override("Reloj", CLOCK)],
    desc="Reloj: compara el a=ts-refclk del SDP con el grandmaster que manda ahora en ese dominio."))
panels.append({
    "id": nid(), "type": "timeseries", "title": "Edad del último Announce PTP", "datasource": DS,
    "gridPos": {"x": 0, "y": 29, "w": 12, "h": 7},
    "fieldConfig": {"defaults": {"unit": "s", "custom": {"lineWidth": 1, "fillOpacity": 0},
                                 "thresholds": {"mode": "absolute", "steps": [{"color": "green", "value": None}, {"color": "red", "value": 3}]},
                                 "color": {"mode": "palette-classic"}}, "overrides": []},
    "options": {"legend": {"displayMode": "list", "placement": "bottom"}, "tooltip": {"mode": "multi"}},
    "targets": [tgt(f'ravenna_ptp_announce_age_seconds{D}', "D{{domain}} {{source_ip}} {{clock_id}}")]})
panels.append({
    "id": nid(), "type": "timeseries", "title": "Actividad de descubrimiento (paquetes/s)", "datasource": DS,
    "gridPos": {"x": 12, "y": 29, "w": 12, "h": 7},
    "fieldConfig": {"defaults": {"unit": "pps", "custom": {"lineWidth": 1, "fillOpacity": 10},
                                 "color": {"mode": "palette-classic"}}, "overrides": []},
    "options": {"legend": {"displayMode": "list", "placement": "bottom"}, "tooltip": {"mode": "multi"}},
    "targets": [tgt("rate(ravenna_ptp_packets_total[1m])", "PTP {{version}}", ref="A"),
                tgt('rate(aes67_exporter_events_total{event=~"sap_packets|mdns_responses|rtsp_ok|rtsp_errors"}[1m])',
                    "{{event}}", ref="B")]})

dash = {
    "title": "RAVENNA / AES67 Monitor", "uid": "ravenna-aes67", "editable": True,
    "schemaVersion": 39, "version": 1, "refresh": "5s", "time": {"from": "now-1h", "to": "now"},
    "tags": ["aes67", "ravenna", "ptp"], "timezone": "browser", "graphTooltip": 1,
    "templating": {"list": [
        {"name": "datasource", "label": "Prometheus", "type": "datasource", "query": "prometheus",
         "current": {}, "hide": 0},
        {"name": "domain", "label": "Dominio PTP", "type": "query", "datasource": DS,
         "query": {"query": "label_values(ravenna_ptp_grandmaster_present, domain)", "refId": "q"},
         "definition": "label_values(ravenna_ptp_grandmaster_present, domain)",
         "refresh": 2, "includeAll": True, "multi": True, "allValue": ".*",
         "current": {"text": "All", "value": "$__all"}, "sort": 3}]},
    "panels": panels, "annotations": {"list": []},
}
json.dump(dash, open("/home/claude/ravenna-monitor/grafana/ravenna-aes67-dashboard.json", "w"),
          indent=2, ensure_ascii=False)
print("ok", len(panels), "panels")
