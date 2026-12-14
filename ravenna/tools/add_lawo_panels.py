#!/usr/bin/env python3
"""
Añade (o actualiza) la sección "Equipos Lawo (Ember+)" en los dashboards RAVENNA:
    python3 ravenna/tools/add_lawo_panels.py dashboards/ravenna.json ravenna/grafana/ravenna-aes67-dashboard.json
Es idempotente: los paneles con id >= 100 se reemplazan.
"""
import json
import sys

DS = {"type": "prometheus", "uid": "${datasource}"}
BASE_EX = ["Time", "__name__", "job", "instance"]


def tgt(expr, ref="A"):
    return {"datasource": DS, "expr": expr, "refId": ref, "instant": True, "range": False, "format": "table"}


def color_map(field, mapping, width=None):
    props = [{"id": "custom.cellOptions", "value": {"type": "color-background", "mode": "basic"}},
             {"id": "mappings", "value": [{"type": "value", "options": mapping}]}]
    if width:
        props.append({"id": "custom.width", "value": width})
    return {"matcher": {"id": "byName", "options": field}, "properties": props}


def table(pid, title, targets, gp, exclude, rename, order, overrides, desc="", extra_tr=None):
    tr = (extra_tr or []) + [{"id": "organize", "options": {
        "excludeByName": {k: True for k in exclude}, "renameByName": rename,
        "indexByName": {k: i for i, k in enumerate(order)}}}]
    return {"id": pid, "type": "table", "title": title, "description": desc, "datasource": DS, "gridPos": gp,
            "options": {"showHeader": True, "cellHeight": "sm", "footer": {"show": False}},
            "fieldConfig": {"defaults": {"custom": {"align": "auto", "filterable": True,
                                                    "cellOptions": {"type": "auto"}}}, "overrides": overrides},
            "targets": targets, "transformations": tr}


def lawo_panels(y):
    ok = {"1": {"text": "OK", "color": "green", "index": 0}, "0": {"text": "MAL", "color": "red", "index": 1},
          "-1": {"text": "?", "color": "text", "index": 2}}
    up = {"1": {"text": "CONECTADO", "color": "green", "index": 0},
          "0": {"text": "SIN CONEXIÓN", "color": "red", "index": 1}}
    link = {"1": {"text": "UP", "color": "green", "index": 0}, "0": {"text": "DOWN", "color": "red", "index": 1}}
    sev = {"1": {"text": "AVISO", "color": "orange", "index": 0}, "2": {"text": "ERROR", "color": "red", "index": 1},
           "3": {"text": "CRÍTICO", "color": "dark-red", "index": 2}}
    pstate = {"6": {"text": "MASTER", "color": "green", "index": 0}, "9": {"text": "SLAVE", "color": "green", "index": 1},
              "7": {"text": "PASSIVE", "color": "blue", "index": 2}, "3": {"text": "DISABLED", "color": "text", "index": 3},
              "4": {"text": "LISTENING", "color": "orange", "index": 4}, "8": {"text": "UNCALIBRATED", "color": "orange", "index": 5},
              "2": {"text": "FAULTY", "color": "red", "index": 6}, "1": {"text": "INITIALIZING", "color": "orange", "index": 7},
              "5": {"text": "PRE_MASTER", "color": "orange", "index": 8}}
    P = []
    P.append({"id": 100, "type": "row", "title": "Equipos Lawo (Ember+)", "collapsed": False,
              "gridPos": {"x": 0, "y": y, "w": 24, "h": 1}, "panels": []})
    y += 1
    P.append(table(101, "Equipos Lawo", [tgt("lawo_device_info")], {"x": 0, "y": y, "w": 24, "h": 5},
                   BASE_EX + ["ip"],
                   {"name": "Equipo", "product": "Modelo", "version": "Versión", "serial": "Nº serie",
                    "ips": "IPs", "port": "Ember+", "Value": "Estado"},
                   ["Value", "name", "product", "version", "ips", "port", "serial"],
                   [color_map("Estado", up, 130)],
                   desc="Cores Lawo encontrados por Ember+ (TCP 9000/9001) en la red del adaptador. Solo lectura."))
    y += 5
    P.append(table(102, "Sincronización PTP por equipo",
                   [tgt("lawo_ptp_sync", "A"), tgt("lawo_ptp_offset_seconds * 1e6", "B")],
                   {"x": 0, "y": y, "w": 12, "h": 6}, BASE_EX,
                   {"device": "Equipo", "mode": "Modo", "gm_name": "Grandmaster", "gm_id": "GM Clock ID",
                    "detail": "Detalle", "Value #A": "PTP", "Value #B": "Desviación µs"},
                   ["Value #A", "device", "mode", "gm_name", "Value #B", "detail", "gm_id"],
                   [color_map("PTP", ok, 70),
                    {"matcher": {"id": "byName", "options": "Desviación µs"},
                     "properties": [{"id": "decimals", "value": 3}]}],
                   desc="PTP según cada equipo. MAL = no sincronizado o enganchado a un grandmaster distinto "
                        "del que manda en la red.",
                   extra_tr=[{"id": "merge", "options": {}}]))
    P.append(table(103, "PTP por puerto", [tgt('lawo_ptp_port_state{state!="DISABLED"}')],
                   {"x": 12, "y": y, "w": 12, "h": 6}, BASE_EX,
                   {"device": "Equipo", "port": "Puerto", "gm_id": "Grandmaster", "master_ip": "Maestro (IP)",
                    "state": "Estado (texto)", "Value": "Estado"},
                   ["Value", "device", "port", "master_ip", "gm_id"],
                   [color_map("Estado", pstate, 120),
                    {"matcher": {"id": "byName", "options": "Estado (texto)"},
                     "properties": [{"id": "custom.hidden", "value": True}]}]))
    y += 6
    P.append(table(104, "Enlaces de red (Lawo)", [tgt('lawo_link_up{ip!=""}')],
                   {"x": 0, "y": y, "w": 14, "h": 8}, BASE_EX,
                   {"device": "Equipo", "iface": "Puerto", "ip": "IP", "speed": "Mbit/s", "switch": "Switch",
                    "switch_port": "Puerto switch", "vlan": "VLAN", "Value": "Enlace"},
                   ["Value", "device", "iface", "ip", "speed", "switch", "switch_port", "vlan"],
                   [color_map("Enlace", link, 80)],
                   desc="Enlace y vecino LLDP (switch y puerto) de cada puerto del core."))
    P.append(table(105, "Alarmas de equipos Lawo", [tgt("lawo_alarm")],
                   {"x": 14, "y": y, "w": 10, "h": 8}, BASE_EX,
                   {"device": "Equipo", "alarm": "Alarma", "detail": "Detalle", "Value": "Nivel"},
                   ["Value", "device", "alarm", "detail"],
                   [color_map("Nivel", sev, 90)],
                   desc="Alarmas activas o memorizadas que informa el propio equipo (system/alarm)."))
    return P


def main(paths):
    for path in paths:
        d = json.load(open(path))
        panels = [p for p in d["panels"] if p.get("id", 0) < 100]
        bottom = max(p["gridPos"]["y"] + p["gridPos"]["h"] for p in panels)
        d["panels"] = panels + lawo_panels(bottom)
        d["version"] = d.get("version", 1) + 1
        json.dump(d, open(path, "w"), indent=2, ensure_ascii=False)
        print("actualizado", path, "(%d paneles)" % len(d["panels"]))


if __name__ == "__main__":
    main(sys.argv[1:])
