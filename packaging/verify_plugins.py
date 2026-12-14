"""Comprueba que los plugins de Grafana están completos (todos los archivos de su firma, MANIFEST.txt).

Si falta o cambia un solo archivo, Grafana rechaza el plugin ("modified signature") y el panel sale
con "Plugin ... not found". Mejor que falle el build que publicar una app con el gráfico roto.

    python3 packaging/verify_plugins.py RUTA/grafana-plugins
"""
import hashlib
import json
import re
import sys
from pathlib import Path


def manifest_files(manifest):
    text = manifest.read_text(encoding="utf-8", errors="replace")
    m = re.search(r"\{.*\}", text, re.S)          # JSON dentro del mensaje firmado (PGP)
    if not m:
        raise ValueError("MANIFEST.txt sin JSON")
    return json.loads(m.group(0)).get("files", {})


def check(plugin_dir):
    man = plugin_dir / "MANIFEST.txt"
    if not man.is_file():
        return ["sin MANIFEST.txt (plugin sin firmar)"]
    bad = []
    for rel, sha in manifest_files(man).items():
        f = plugin_dir / rel
        if not f.is_file():
            bad.append("falta " + rel)
        elif hashlib.sha256(f.read_bytes()).hexdigest() != sha:
            bad.append("cambiado " + rel)
    return bad


def main():
    root = Path(sys.argv[1])
    errors = 0
    for d in sorted(p for p in root.iterdir() if p.is_dir()):
        bad = check(d)
        if bad:
            errors += 1
            print("ERROR plugin %s incompleto: %s%s" % (d.name, ", ".join(bad[:5]),
                                                       " (+%d)" % (len(bad) - 5) if len(bad) > 5 else ""))
        else:
            print("  plugin %s: firma completa" % d.name)
    if errors:
        sys.exit("Plugins de Grafana incompletos: vuelve a descargarlos (REFRESH_RUNTIME=1)")


if __name__ == "__main__":
    main()
