#!/usr/bin/env python3
"""
Genera grafana/wireless-monitor-dashboard.json (Grafana 10/11/12).

    python3 tools/build_dashboard.py

Las imágenes de marca (grafana/brand/) se incrustan en base64, así el dashboard
se ve igual desde cualquier ordenador sin servir ficheros aparte.
El panel circular usa el plugin "Business Charts" (volkovlabs-echarts-panel).
"""
import base64
import json
import os

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.join(HERE, "..")
BRAND = os.path.join(ROOT, "grafana", "brand")

GREEN = "#64db1a"        # verde Audio Art
LIME = "#c0ec24"         # verde lima de la antena
BLUE = "#3fa9f5"         # antena B (distinguible de A)
RED, ORANGE, YELLOW = "#e5484d", "#f5a623", "#f2cc0c"
DS = {"type": "prometheus", "uid": "${ds}"}
SEL = 'vendor=~"$vendor",device=~"$device"'
BY = "vendor,device,channel,name,kind,key"

_id = [0]


def nid():
    _id[0] += 1
    return _id[0]


def b64(name, mime):
    with open(os.path.join(BRAND, name), "rb") as f:
        return "data:%s;base64,%s" % (mime, base64.b64encode(f.read()).decode())


def target(expr, ref="A", legend="", instant=False, fmt="time_series"):
    t = {"datasource": DS, "expr": expr, "refId": ref, "legendFormat": legend,
         "range": not instant, "instant": instant, "format": fmt}
    if instant:
        t["format"] = "table"
    return t


GRAY_NODATA = "#4a4d55"      # sin transmisores: ni rojo ni verde


def stat(title, expr, x, y, w=4, h=3, unit="short", steps=None, decimals=0, desc="", text_mode="value",
         no_value="0"):
    return {
        "id": nid(), "type": "stat", "title": title, "description": desc, "datasource": DS,
        "gridPos": {"x": x, "y": y, "w": w, "h": h},
        "targets": [target(expr, instant=True)],
        "fieldConfig": {"defaults": {
            "unit": unit, "decimals": decimals,
            "color": {"mode": "thresholds"},
            "thresholds": {"mode": "absolute", "steps": steps or [{"color": GREEN, "value": None}]},
            "noValue": no_value}, "overrides": []},
        "options": {"reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False},
                    "colorMode": "background", "graphMode": "none", "textMode": text_mode,
                    "justifyMode": "center", "orientation": "auto", "wideLayout": True},
    }


# --------------------------------------------------------------------------
# Panel circular (Business Charts / Apache ECharts)
# --------------------------------------------------------------------------
POLAR_JS = r"""
// RF circular: una vuelta = el rango de tiempo elegido en Grafana.
// Radio = nivel RF (dBm). Anillo exterior = calidad del enlace.
const rv = (s) => context.grafana.replaceVariables(s);
const from = Number(rv('$__from')), to = Number(rv('$__to'));
const RMIN = -100, RTOP = -20, RAX = -12, RING = -15;
const COLORS = { A: '%(green)s', B: '%(blue)s', C: '%(lime)s', D: '#b98cff', in_use: '%(green)s' };
const arr = (v) => (v && v.toArray ? v.toArray() : (v || []));
const out = [];
let last = null;
for (const s of context.panel.data.series) {
  const tf = s.fields.find((f) => f.type === 'time');
  const vf = s.fields.find((f) => f.type === 'number');
  if (!tf || !vf) continue;
  const ts = arr(tf.values), vs = arr(vf.values);
  if (s.refId === 'Q') {
    out.push({ type: 'scatter', coordinateSystem: 'polar', name: 'Calidad', symbolSize: 5,
      data: ts.map((t, i) => [RING, t, vs[i]]),
      itemStyle: { color: (p) => { const q = p.value[2];
        return q == null ? '#444' : q >= 0.7 ? '%(green)s' : q >= 0.4 ? '%(orange)s' : '%(red)s'; } } });
    continue;
  }
  const ant = (vf.labels && vf.labels.antenna) || 'RF';
  const col = COLORS[ant] || '%(green)s';
  const n = vs.length ? vs[vs.length - 1] : null;
  if (n != null) last = last == null ? n : Math.max(last, n);
  out.push({ type: 'line', coordinateSystem: 'polar', name: 'Antena ' + ant, showSymbol: false,
    lineStyle: { width: 2, color: col }, itemStyle: { color: col }, areaStyle: { opacity: 0.08, color: col },
    data: ts.map((t, i) => [vs[i] == null ? null : Math.max(RMIN, Math.min(RTOP, vs[i])), t]) });
}
const hhmm = (v) => { const d = new Date(v);
  return String(d.getHours()).padStart(2, '0') + ':' + String(d.getMinutes()).padStart(2, '0'); };
const lc = last == null ? '#888' : last >= -75 ? '%(green)s' : last >= -85 ? '%(orange)s' : '%(red)s';
return {
  backgroundColor: 'transparent', animation: false,
  title: { text: last == null ? 'sin señal' : last.toFixed(0) + '\ndBm', left: 'center', top: '41%%',
           textStyle: { color: lc, fontSize: 13, fontWeight: 'bold' } },
  legend: { bottom: 0, itemHeight: 8, textStyle: { color: '#bbb', fontSize: 10 },
            data: out.map((s) => s.name) },
  tooltip: { trigger: 'item', formatter: (p) => p.seriesName + '<br/>' + new Date(p.value[1]).toLocaleTimeString()
    + '<br/><b>' + (p.seriesName === 'Calidad' ? Math.round(p.value[2] * 100) + ' %%' : p.value[0] + ' dBm') + '</b>' },
  polar: { radius: ['32%%', '80%%'], center: ['50%%', '47%%'] },
  angleAxis: { type: 'value', min: from, max: to, startAngle: 90, clockwise: true, splitNumber: 4,
    axisLabel: { color: '#8a8a8a', fontSize: 9, formatter: hhmm },
    axisLine: { lineStyle: { color: '#2f2f2f' } }, axisTick: { show: false },
    splitLine: { show: true, lineStyle: { color: '#232323' } } },
  radiusAxis: { type: 'value', min: RMIN, max: RAX, interval: 20, axisLine: { show: false },
    axisLabel: { color: '#6f6f6f', fontSize: 8, formatter: (v) => (v <= RTOP ? v : '') },
    splitLine: { lineStyle: { color: '#262626' } } },
  series: out,
};
""" % {"green": GREEN, "blue": BLUE, "lime": LIME, "orange": ORANGE, "red": RED}


def polar_panel(x, y, w=4, h=9):
    return {
        "id": nid(), "type": "volkovlabs-echarts-panel", "title": "${canal:text}",
        "description": "Una vuelta completa = rango de tiempo seleccionado. Centro = -100 dBm, borde = -20 dBm. "
                       "Anillo exterior: calidad del enlace (verde ≥70 %, naranja ≥40 %, rojo <40 %).",
        "datasource": DS, "repeat": "canal", "repeatDirection": "h", "maxPerRow": 6,
        "gridPos": {"x": x, "y": y, "w": w, "h": h},
        "targets": [
            target('wireless_rf_level_dbm{key="$canal"}', "A", "{{antenna}}"),
            target('wireless_link_quality_ratio{key="$canal"}', "Q", "calidad"),
        ],
        "options": {"renderer": "canvas", "map": "none", "editorMode": "code", "editor": {"format": "auto"},
                    "getOption": POLAR_JS.strip(), "baidu": {"key": "", "callback": "bmapReady"},
                    "gaode": {"key": "", "plugin": "AMap.Scale,AMap.ToolBar"},
                    "google": {"key": "", "callback": "gmapReady"},
                    "themeEditor": {"name": "default", "config": "{}"}},
        "fieldConfig": {"defaults": {}, "overrides": []},
    }


# --------------------------------------------------------------------------
def build():
    panels = []
    y = 0
    banner = b64("banner_small.jpg", "image/jpeg")
    panels.append({
        "id": nid(), "type": "text", "title": "", "transparent": True,
        "gridPos": {"x": 0, "y": y, "w": 10, "h": 8},
        "options": {"mode": "html", "content":
                    '<a href="https://www.audio-art.es" target="_blank" style="display:block;height:100%%;text-decoration:none">'
                    '<div style="height:100%%;display:flex;flex-direction:column;align-items:center;justify-content:center;'
                    'background:#010001;border-radius:6px;overflow:hidden;padding:4px 0 6px">'
                    '<img src="%s" alt="Audio Art" style="flex:1 1 auto;min-height:0;max-width:100%%;object-fit:contain">'
                    '<div style="flex:0 0 auto;color:%s;font-size:17px;font-weight:700;letter-spacing:2px;'
                    'line-height:1.3">www.audio-art.es</div></div></a>'
                    % (banner, GREEN)},
    })
    alarm_count = ('count(%s) or vector(0)' % "ALARMS")
    stats = [
        ("Equipos conectados", 'sum(wireless_up{%s})' % SEL, [{"color": "#555", "value": None}, {"color": GREEN, "value": 1}], "short", ""),
        ("Equipos sin conexión", 'count(wireless_up{%s} == 0) or vector(0)' % SEL,
         [{"color": GREEN, "value": None}, {"color": RED, "value": 1}], "short", ""),
        ("Canales con transmisor", 'count(wireless_tx_present{%s} == 1) or vector(0)' % SEL,
         [{"color": "#555", "value": None}, {"color": GREEN, "value": 1}], "short", ""),
        ("Alarmas activas", alarm_count, [{"color": GREEN, "value": None}, {"color": RED, "value": 1}], "short", ""),
        # en % (todos los equipos dan porcentaje; los minutos solo con batería recargable)
        ("Batería mínima", 'min(wireless_tx_battery_percent{%s})' % SEL,
         [{"color": GRAY_NODATA, "value": None}, {"color": RED, "value": 0}, {"color": ORANGE, "value": 20},
          {"color": GREEN, "value": 40}], "percent", "—"),
        ("Peor RF (canales activos)",
         'min(max by (%s) (wireless_rf_level_dbm{%s}) unless on (key) (wireless_tx_present == 0))' % (BY, SEL),
         [{"color": GRAY_NODATA, "value": None}, {"color": RED, "value": -1000}, {"color": ORANGE, "value": -85},
          {"color": GREEN, "value": -75}], "dBm", "—"),
    ]
    xs, ws = (10, 15, 20), (5, 5, 4)
    for i, (t, e, st, unit, d) in enumerate(stats):
        panels.append(stat(t, e, xs[i % 3], y + (i // 3) * 3, w=ws[i % 3], h=3, unit=unit, steps=st,
                           no_value=d or "0"))
    # fila de texto con leyenda bajo las stats
    panels.append({"id": nid(), "type": "text", "title": "", "transparent": True,
                   "gridPos": {"x": 10, "y": y + 6, "w": 14, "h": 2},
                   "options": {"mode": "html", "content":
                               '<div style="height:100%%;display:flex;align-items:center;justify-content:flex-end;color:#8a8a8a;font-size:13px;line-height:1.4;'
                               'white-space:nowrap;overflow:hidden;text-overflow:ellipsis">'
                               '<span><span style="color:%s">●</span> Shure · Sennheiser · Wisycom — Wireless Monitor · '
                               '<a href="https://www.audio-art.es" target="_blank" style="color:%s">www.audio-art.es</a>'
                               '</span></div>' % (GREEN, GREEN)}})
    y += 8

    # ---------------------------------------------------------------- alarmas
    alarms = " or ".join([
        'label_replace(wireless_up{%s} == 0, "alarma", "Equipo sin conexión", "", "")' % SEL,
        'label_replace(wireless_tx_battery_minutes{%s} < 30, "alarma", "Batería < 30 min", "", "")' % SEL,
        'label_replace(wireless_tx_battery_percent{%s} < 20, "alarma", "Batería < 20 %%", "", "")' % SEL,
        'label_replace((max by (%s) (wireless_rf_level_dbm{%s}) < -85) unless on (key) (wireless_tx_present == 0), '
        '"alarma", "RF baja (< -85 dBm)", "", "")' % (BY, SEL),
        'label_replace((wireless_link_quality_ratio{%s} < 0.4) unless on (key) (wireless_tx_present == 0), '
        '"alarma", "Calidad de enlace baja", "", "")' % SEL,
        'label_replace(wireless_interference{%s} == 1, "alarma", "Interferencia", "", "")' % SEL,
        'label_replace(wireless_encryption_error{%s} == 1, "alarma", "Error de cifrado", "", "")' % SEL,
        'label_replace(wireless_warning{%s} == 1, "alarma", "$1", "warning", "(.*)")' % SEL,
    ])
    for p in panels:
        for t in p.get("targets", []):
            t["expr"] = t["expr"].replace("ALARMS", alarms)
    panels.append({
        "id": nid(), "type": "table", "title": "Alarmas activas", "datasource": DS,
        "gridPos": {"x": 0, "y": y, "w": 9, "h": 9},
        "targets": [target(alarms, instant=True)],
        "transformations": [{"id": "organize", "options": {
            "excludeByName": {"Time": True, "Value": True, "__name__": True, "kind": True, "model": True,
                              "key": True, "type": True, "warning": True, "antenna": True, "host": True},
            "indexByName": {"alarma": 0, "name": 1, "device": 2, "channel": 3, "vendor": 4},
            "renameByName": {"alarma": "Alarma", "name": "Nombre", "device": "Equipo",
                             "channel": "Canal", "vendor": "Marca"}}}],
        "fieldConfig": {"defaults": {"custom": {"align": "left"}, "noValue": "Sin alarmas"},
                        "overrides": [{"matcher": {"id": "byName", "options": "Alarma"},
                                       "properties": [{"id": "custom.cellOptions",
                                                       "value": {"type": "color-text"}},
                                                      {"id": "color", "value": {"mode": "fixed", "fixedColor": RED}}]}]},
        "options": {"showHeader": True, "cellHeight": "sm", "footer": {"show": False}},
    })

    # ------------------------------------------------------- tabla de canales
    def q(expr, ref):
        return target(expr, ref, instant=True)
    rx = 'kind="rx",%s' % SEL
    chan_targets = [
        q('max by (%s) (wireless_frequency_hz{%s}) / 1e6' % (BY, rx), "F"),
        q('max by (%s) (wireless_rf_level_dbm{%s})' % (BY, rx), "RF"),
        q('max by (%s) (wireless_link_quality_ratio{%s}) * 100' % (BY, rx), "QL"),
        q('max by (%s) (wireless_audio_level_dbfs{%s,type="peak"})' % (BY, rx), "AU"),
        q('max by (%s) (wireless_audio_level_percent{%s,type="peak"})' % (BY, rx), "AP"),
        q('max by (%s) (wireless_tx_battery_percent{%s})' % (BY, rx), "BP"),
        q('max by (%s) (wireless_tx_battery_minutes{%s})' % (BY, rx), "BM"),
        q('max by (%s) (wireless_tx_present{%s})' % (BY, rx), "TX"),
        q('max by (%s) (wireless_tx_muted{%s})' % (BY, rx), "MU"),
    ]
    names = {"Value #F": "Frec. (MHz)", "Value #RF": "RF (dBm)", "Value #QL": "Calidad (%)",
             "Value #AU": "Audio (dBFS)", "Value #AP": "Audio (%)", "Value #BP": "Batería (%)",
             "Value #BM": "Batería (min)", "Value #TX": "TX", "Value #MU": "Mute TX"}

    def ovr(name, props):
        return {"matcher": {"id": "byName", "options": name}, "properties": props}

    def thr(steps):
        return {"id": "thresholds", "value": {"mode": "absolute", "steps": steps}}
    bg = {"id": "custom.cellOptions", "value": {"type": "color-background", "mode": "basic"}}
    gauge = {"id": "custom.cellOptions", "value": {"type": "gauge", "mode": "basic", "valueDisplayMode": "text"}}
    panels.append({
        "id": nid(), "type": "table", "title": "Receptores - estado de canales", "datasource": DS,
        "gridPos": {"x": 9, "y": y, "w": 15, "h": 9},
        "targets": chan_targets,
        "transformations": [
            {"id": "merge", "options": {}},
            {"id": "organize", "options": {
                "excludeByName": {"Time": True, "kind": True, "key": True},
                "indexByName": {"name": 0, "device": 1, "channel": 2, "vendor": 3, "Value #F": 4, "Value #RF": 5,
                                "Value #QL": 6, "Value #AU": 7, "Value #AP": 8, "Value #BP": 9, "Value #BM": 10,
                                "Value #TX": 11, "Value #MU": 12},
                "renameByName": dict(names, name="Nombre", device="Equipo", channel="Canal", vendor="Marca")}},
            {"id": "sortBy", "options": {"sort": [{"field": "Equipo"}]}},
        ],
        "fieldConfig": {"defaults": {"custom": {"align": "center", "filterable": True}, "noValue": "—"},
                        "overrides": [
            ovr("Nombre", [{"id": "custom.align", "value": "left"}, {"id": "custom.width", "value": 120}]),
            ovr("Frec. (MHz)", [{"id": "decimals", "value": 3}]),
            ovr("RF (dBm)", [bg, {"id": "decimals", "value": 0},
                              thr([{"color": RED, "value": None}, {"color": ORANGE, "value": -85},
                                   {"color": GREEN, "value": -75}])]),
            ovr("Calidad (%)", [gauge, {"id": "min", "value": 0}, {"id": "max", "value": 100},
                                 thr([{"color": RED, "value": None}, {"color": ORANGE, "value": 40},
                                      {"color": GREEN, "value": 70}])]),
            ovr("Audio (dBFS)", [{"id": "decimals", "value": 0}, gauge, {"id": "min", "value": -60},
                                  {"id": "max", "value": 0},
                                  thr([{"color": GREEN, "value": None}, {"color": YELLOW, "value": -12},
                                       {"color": RED, "value": -3}])]),
            ovr("Audio (%)", [{"id": "decimals", "value": 0}]),
            ovr("Batería (%)", [bg, {"id": "decimals", "value": 0},
                                 thr([{"color": GRAY_NODATA, "value": None}, {"color": RED, "value": 0},
                                      {"color": ORANGE, "value": 20}, {"color": GREEN, "value": 40}])]),
            ovr("Batería (min)", [bg, {"id": "unit", "value": "m"},
                                   thr([{"color": GRAY_NODATA, "value": None}, {"color": RED, "value": 0},
                                        {"color": ORANGE, "value": 30}, {"color": GREEN, "value": 60}])]),
            ovr("TX", [bg, {"id": "mappings", "value": [{"type": "value", "options": {
                "0": {"text": "SIN TX", "color": "#555"}, "1": {"text": "OK", "color": GREEN}}}]}]),
            ovr("Mute TX", [{"id": "mappings", "value": [{"type": "value", "options": {
                "0": {"text": "—"}, "1": {"text": "MUTE", "color": ORANGE}}}]},
                            {"id": "custom.cellOptions", "value": {"type": "color-text"}}]),
        ]},
        "options": {"showHeader": True, "cellHeight": "sm", "footer": {"show": False}},
    })
    y += 9

    # --------------------------------------------------------------- IEM
    iem = 'kind="iem",%s' % SEL
    panels.append({
        "id": nid(), "type": "table", "title": "Transmisores IEM (in-ear)", "datasource": DS,
        "gridPos": {"x": 0, "y": y, "w": 24, "h": 6},
        "targets": [
            q('max by (%s) (wireless_frequency_hz{%s}) / 1e6' % (BY, iem), "F"),
            q('max by (%s) (wireless_rf_muted{%s})' % (BY, iem), "RM"),
            q('max by (%s) (wireless_tx_rf_power_mw{%s})' % (BY, iem), "PW"),
            q('max by (%s,side) (wireless_audio_level_percent{%s,side="L"})' % (BY, iem), "L"),
            q('max by (%s,side) (wireless_audio_level_percent{%s,side="R"})' % (BY, iem), "R"),
            q('max by (%s) (wireless_audio_level_dbfs{%s})' % (BY, iem), "DB"),
        ],
        "transformations": [
            {"id": "merge", "options": {}},
            {"id": "organize", "options": {
                "excludeByName": {"Time": True, "kind": True, "key": True, "side": True},
                "renameByName": {"name": "Nombre", "device": "Equipo", "channel": "Canal", "vendor": "Marca",
                                 "Value #F": "Frec. (MHz)", "Value #RM": "RF", "Value #PW": "Potencia (mW)",
                                 "Value #L": "Audio L (%)", "Value #R": "Audio R (%)", "Value #DB": "Audio (dBFS)"}}},
        ],
        "fieldConfig": {"defaults": {"custom": {"align": "center"}, "noValue": "—"}, "overrides": [
            ovr("Frec. (MHz)", [{"id": "decimals", "value": 3}]),
            ovr("RF", [bg, {"id": "mappings", "value": [{"type": "value", "options": {
                "0": {"text": "EMITIENDO", "color": GREEN}, "1": {"text": "RF MUTE", "color": RED}}}]}]),
            ovr("Audio L (%)", [gauge, {"id": "min", "value": 0}, {"id": "max", "value": 100},
                                 thr([{"color": GREEN, "value": None}, {"color": YELLOW, "value": 80},
                                      {"color": RED, "value": 95}])]),
            ovr("Audio R (%)", [gauge, {"id": "min", "value": 0}, {"id": "max", "value": 100},
                                 thr([{"color": GREEN, "value": None}, {"color": YELLOW, "value": 80},
                                      {"color": RED, "value": 95}])]),
        ]},
        "options": {"showHeader": True, "cellHeight": "sm", "footer": {"show": False}},
    })
    y += 6

    # ------------------------------------------------------ RF circular
    panels.append({"id": nid(), "type": "row",
                   "title": "RF circular por canal  ·  elige arriba «Ver equipo» / «Ver canal» para centrarte en unos pocos",
                   "collapsed": False, "gridPos": {"x": 0, "y": y, "w": 24, "h": 1}, "panels": []})
    y += 1
    panels.append(polar_panel(0, y))
    y += 9

    # ------------------------------------------------- detalle por canal
    panels.append({"id": nid(), "type": "row", "title": "Detalle · ${canal:text}", "repeat": "canal",
                   "collapsed": False, "gridPos": {"x": 0, "y": y, "w": 24, "h": 1}, "panels": []})
    y += 1
    panels.append({
        "id": nid(), "type": "timeseries", "title": "RF por antena · ${canal:text}", "datasource": DS,
        "gridPos": {"x": 0, "y": y, "w": 12, "h": 8},
        "targets": [target('wireless_rf_level_dbm{key="$canal"}', "A", "Antena {{antenna}}")],
        "fieldConfig": {"defaults": {
            "unit": "dBm", "min": -110, "max": -20, "decimals": 0,
            "custom": {"lineWidth": 2, "fillOpacity": 8, "showPoints": "never", "spanNulls": False,
                       "thresholdsStyle": {"mode": "area"}},
            "thresholds": {"mode": "absolute", "steps": [{"color": "rgba(229,72,77,0.10)", "value": None},
                                                         {"color": "rgba(245,166,35,0.07)", "value": -85},
                                                         {"color": "transparent", "value": -75}]},
            "color": {"mode": "palette-classic"}},
            "overrides": [ovr("Antena A", [{"id": "color", "value": {"mode": "fixed", "fixedColor": GREEN}}]),
                          ovr("Antena B", [{"id": "color", "value": {"mode": "fixed", "fixedColor": BLUE}}]),
                          ovr("Antena in_use", [{"id": "color", "value": {"mode": "fixed", "fixedColor": GREEN}},
                                                {"id": "displayName", "value": "RF (antena en uso)"}])]},
        "options": {"legend": {"displayMode": "list", "placement": "bottom"},
                    "tooltip": {"mode": "multi", "sort": "desc"}},
    })
    panels.append({
        "id": nid(), "type": "timeseries", "title": "Calidad y audio", "datasource": DS,
        "gridPos": {"x": 12, "y": y, "w": 6, "h": 8},
        "targets": [target('wireless_link_quality_ratio{key="$canal"} * 100', "A", "Calidad %"),
                    target('wireless_audio_level_dbfs{key="$canal",type="peak"} + 100', "B", "Audio (dBFS+100)"),
                    target('wireless_audio_level_percent{key="$canal",type="peak"}', "C", "Audio %")],
        "description": "Una sola escala 0-100: calidad en %, audio en dBFS desplazado +100 (100 = 0 dBFS).",
        "fieldConfig": {"defaults": {"min": 0, "max": 100, "custom": {"lineWidth": 1, "fillOpacity": 5,
                                                                       "showPoints": "never"}},
                        "overrides": [ovr("Calidad %", [{"id": "color", "value": {"mode": "fixed", "fixedColor": LIME}}])]},
        "options": {"legend": {"displayMode": "list", "placement": "bottom"}, "tooltip": {"mode": "multi"}},
    })
    panels.append(stat("Batería (min)", 'wireless_tx_battery_minutes{key="$canal"}', 18, y, w=3, h=4, unit="m",
                       steps=[{"color": GRAY_NODATA, "value": None}, {"color": RED, "value": 0}, {"color": ORANGE, "value": 30},
                              {"color": GREEN, "value": 60}], no_value="—"))
    panels.append(stat("Batería (%)", 'wireless_tx_battery_percent{key="$canal"}', 21, y, w=3, h=4, unit="percent",
                       steps=[{"color": GRAY_NODATA, "value": None}, {"color": RED, "value": 0}, {"color": ORANGE, "value": 20},
                              {"color": GREEN, "value": 40}], no_value="—"))
    panels.append(stat("Frecuencia", 'wireless_frequency_hz{key="$canal"}', 18, y + 4, w=3, h=4, unit="hertz",
                       decimals=3, steps=[{"color": "#2b2b2b", "value": None}]))
    p = stat("Transmisor", 'wireless_tx_present{key="$canal"}', 21, y + 4, w=3, h=4,
             steps=[{"color": "#555", "value": None}, {"color": GREEN, "value": 1}])
    p["fieldConfig"]["defaults"]["mappings"] = [{"type": "value", "options": {"0": {"text": "SIN TX"}, "1": {"text": "OK"}}}]
    p["fieldConfig"]["defaults"]["noValue"] = "?"
    panels.append(p)

    # ------------------------------------------------- detalle por IEM
    y += 8
    panels.append({"id": nid(), "type": "row", "title": "IEM · ${iem:text}", "repeat": "iem",
                   "collapsed": False, "gridPos": {"x": 0, "y": y, "w": 24, "h": 1}, "panels": []})
    y += 1
    panels.append({
        "id": nid(), "type": "timeseries", "title": "Audio · ${iem:text}", "datasource": DS,
        "gridPos": {"x": 0, "y": y, "w": 15, "h": 7},
        "targets": [target('wireless_audio_level_percent{key="$iem"}', "A", "Audio {{side}} %"),
                    target('wireless_audio_level_dbfs{key="$iem"} + 100', "B", "Audio (dBFS+100)")],
        "description": "Nivel de audio que envía el transmisor IEM (0-100; el dBFS desplazado +100).",
        "fieldConfig": {"defaults": {"min": 0, "max": 100, "custom": {"lineWidth": 1, "fillOpacity": 8,
                                                                       "showPoints": "never"}}, "overrides": []},
        "options": {"legend": {"displayMode": "list", "placement": "bottom"}, "tooltip": {"mode": "multi"}},
    })
    p = stat("RF", 'wireless_rf_muted{key="$iem"}', 15, y, w=3, h=7,
             steps=[{"color": GREEN, "value": None}, {"color": RED, "value": 1}])
    p["fieldConfig"]["defaults"]["mappings"] = [{"type": "value", "options": {"0": {"text": "EMITIENDO"},
                                                                              "1": {"text": "RF MUTE"}}}]
    p["fieldConfig"]["defaults"]["noValue"] = "—"
    panels.append(p)
    panels.append(stat("Potencia", 'wireless_tx_rf_power_mw{key="$iem"}', 18, y, w=3, h=7, unit="mwatt",
                       steps=[{"color": "#2b2b2b", "value": None}], no_value="—"))
    panels.append(stat("Frecuencia", 'wireless_frequency_hz{key="$iem"}', 21, y, w=3, h=7, unit="hertz",
                       decimals=3, steps=[{"color": "#2b2b2b", "value": None}], no_value="—"))

    # Las filas IEM van plegadas (se abren con un clic): si no hay IEM no ocupan sitio
    iem_row = next(q for q in panels if q.get("repeat") == "iem")
    i = panels.index(iem_row)
    iem_row["panels"], iem_row["collapsed"] = panels[i + 1:], True
    del panels[i + 1:]

    for p in panels + iem_row["panels"]:   # el texto de las stats va arriba a la izquierda, limpio
        if p["type"] == "stat":
            p["options"]["text"] = {"titleSize": 12}

    # Foco: «Ver equipo» / «Ver canal» / «Ver IEM» solo afectan a las gráficas circulares y a los detalles;
    # los contadores, alarmas y tablas de arriba siguen mostrando todo (visión general).
    FOCO = SEL + ',device=~"$fdev"'
    canal_query = 'wireless_channel_key{kind="rx",%s}' % FOCO
    iem_query = 'wireless_channel_key{kind="iem",%s}' % FOCO
    dash = {
        "__requires": [
            {"type": "grafana", "id": "grafana", "name": "Grafana", "version": "10.4.0"},
            {"type": "datasource", "id": "prometheus", "name": "Prometheus", "version": "1.0.0"},
            {"type": "panel", "id": "volkovlabs-echarts-panel", "name": "Business Charts", "version": "6.0.0"},
        ],
        "title": "Wireless Monitor · Audio Art",
        "uid": "audioart-wireless",
        "tags": ["wireless", "rf", "shure", "sennheiser", "wisycom", "audio-art"],
        "timezone": "browser", "editable": True, "graphTooltip": 1, "refresh": "5s",
        "time": {"from": "now-15m", "to": "now"},
        "timepicker": {"refresh_intervals": ["1s", "2s", "5s", "10s", "30s", "1m"]},
        "schemaVersion": 39, "version": 1, "fiscalYearStartMonth": 0, "liveNow": False,
        "links": [{"title": "audio-art.es", "type": "link", "url": "https://www.audio-art.es",
                   "targetBlank": True, "icon": "external link"}],
        "templating": {"list": [
            {"name": "ds", "label": "Prometheus", "type": "datasource", "query": "prometheus",
             "current": {}, "hide": 0, "refresh": 1},
            {"name": "vendor", "label": "Marca", "type": "query", "datasource": DS,
             "query": {"query": "label_values(wireless_up, vendor)", "refId": "V"},
             "definition": "label_values(wireless_up, vendor)",
             "multi": True, "includeAll": True, "current": {"text": "All", "value": "$__all"},
             "refresh": 2, "sort": 1},
            {"name": "device", "label": "Equipo", "type": "query", "datasource": DS,
             "query": {"query": 'label_values(wireless_up{vendor=~"$vendor"}, device)', "refId": "D"},
             "definition": 'label_values(wireless_up{vendor=~"$vendor"}, device)',
             "multi": True, "includeAll": True, "current": {"text": "All", "value": "$__all"},
             "refresh": 2, "sort": 1},
            {"name": "fdev", "label": "Ver equipo", "type": "query", "datasource": DS,
             "description": "Gráficas circulares y detalles solo de estos equipos (lo de arriba sigue viéndolo todo)",
             "query": {"query": 'label_values(wireless_up{%s}, device)' % SEL, "refId": "F"},
             "definition": 'label_values(wireless_up{%s}, device)' % SEL,
             "multi": True, "includeAll": True, "current": {"text": "All", "value": "$__all"},
             "refresh": 2, "sort": 1},
            {"name": "canal", "label": "Ver canal", "type": "query", "datasource": DS,
             "description": "Canales de receptor con gráfica circular y detalle",
             "query": {"query": "query_result(%s)" % canal_query, "refId": "C"},
             "definition": "query_result(%s)" % canal_query,
             "regex": '/key="(?<value>[^"]+)",\\s*kind="[^"]*",\\s*label="(?<text>[^"]+)"/',
             "multi": True, "includeAll": True, "current": {"text": "All", "value": "$__all"},
             "refresh": 2, "sort": 1},
            {"name": "iem", "label": "Ver IEM", "type": "query", "datasource": DS,
             "description": "Transmisores IEM con detalle",
             "query": {"query": "query_result(%s)" % iem_query, "refId": "I"},
             "definition": "query_result(%s)" % iem_query,
             "regex": '/key="(?<value>[^"]+)",\\s*kind="[^"]*",\\s*label="(?<text>[^"]+)"/',
             "multi": True, "includeAll": True, "current": {"text": "All", "value": "$__all"},
             "refresh": 2, "sort": 1},
        ]},
        "annotations": {"list": []},
        "panels": panels,
    }
    out = os.path.join(ROOT, "grafana", "wireless-monitor-dashboard.json")
    with open(out, "w") as f:
        json.dump(dash, f, indent=2, ensure_ascii=False)
    print("escrito", out, "(%d KB, %d paneles)" % (os.path.getsize(out) // 1024, len(panels)))


if __name__ == "__main__":
    build()
