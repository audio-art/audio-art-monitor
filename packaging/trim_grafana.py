"""Aligera Grafana para empaquetarla: quita mapas de depuración, tests, documentación y los
plugins incluidos que la app no usa (se conserva el de Prometheus, que es imprescindible).

    python3 packaging/trim_grafana.py RUTA/grafana
"""
import json
import os
import shutil
import sys
from pathlib import Path

KEEP_PLUGINS = {"prometheus", "grafana-prometheus-datasource", "canvas"}


def size(p):
    return sum(f.stat().st_size for f in Path(p).rglob("*") if f.is_file()) / 1048576


def main():
    g = Path(sys.argv[1])
    extra = [Path(x) for x in sys.argv[2:]]
    print("Grafana antes: %.0f MB" % size(g))
    # Mapas de depuración solo de la interfaz de Grafana (public/). Los plugins NO se tocan:
    # su firma incluye todos sus archivos, .map incluidos, y Grafana rechaza un plugin modificado.
    for f in (g / "public").rglob("*.map"):
        f.unlink()
    for sub in ("public/test", "docs", "packaging", "storybook", "scripts"):
        shutil.rmtree(g / sub, ignore_errors=True)
    bundled = g / "data" / "plugins-bundled"
    if bundled.is_dir():
        for dp, dn, fn in os.walk(bundled, topdown=True):
            if "plugin.json" in fn:
                try:
                    pid = json.load(open(os.path.join(dp, "plugin.json"), encoding="utf-8")).get("id")
                except Exception:  # noqa
                    pid = None
                if pid in KEEP_PLUGINS:
                    print("  conservo plugin", pid)
                else:
                    shutil.rmtree(dp)
                dn[:] = []
        if not any((bundled / k).is_dir() for k in KEEP_PLUGINS):
            sys.exit("ERROR: no encuentro el plugin de Prometheus en %s" % bundled)
    # solo se usa bin/grafana(.exe); grafana-cli y grafana-server son copias grandes del mismo programa
    for name in ("grafana-cli", "grafana-server", "grafana-cli.exe", "grafana-server.exe"):
        f = g / "bin" / name
        if f.is_file() and not f.is_symlink() and f.stat().st_size > 1_000_000:
            f.unlink()
    print("Grafana después: %.0f MB" % size(g))


if __name__ == "__main__":
    main()
