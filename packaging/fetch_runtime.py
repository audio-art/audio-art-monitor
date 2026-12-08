"""Descarga Prometheus, Grafana (OSS) y el plugin de gráficos para empaquetarlos en la app.

    python3 packaging/fetch_runtime.py --os darwin --arch amd64 --out build/runtime

Se ejecuta en GitHub Actions (o en un Mac con internet). Deja:
    OUT/prometheus/prometheus
    OUT/grafana/{bin,conf,public,...}
    OUT/grafana-plugins/volkovlabs-echarts-panel/
"""
import argparse
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import urllib.request
import zipfile
from pathlib import Path

UA = {"User-Agent": "audio-art-monitor-build"}
PLUGINS = ["volkovlabs-echarts-panel"]


def get(url, binary=False):
    print("  GET", url, flush=True)
    req = urllib.request.Request(url, headers=UA)
    tok = os.environ.get("GITHUB_TOKEN")
    if tok and "api.github.com" in url:
        req.add_header("Authorization", "Bearer " + tok)
    with urllib.request.urlopen(req, timeout=300) as r:
        data = r.read()
    return data if binary else data.decode()


def extract_tgz(data, dest):
    """Descomprime .tar.gz o .zip (Windows)."""
    dest.mkdir(parents=True, exist_ok=True)
    if data[:2] == b"PK":
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            z.extractall(dest)
    else:
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as t:
            t.extractall(dest)
    kids = [p for p in dest.iterdir()]
    return kids[0] if len(kids) == 1 and kids[0].is_dir() else dest


def fetch_prometheus(os_, arch, out, version):
    print("Prometheus", version or "(última)", flush=True)
    rel = json.loads(get("https://api.github.com/repos/prometheus/prometheus/releases/" +
                         ("tags/v" + version if version else "latest")))
    ext = ".zip" if os_ == "windows" else ".tar.gz"
    asset = next(a for a in rel["assets"] if a["name"].endswith(".%s-%s%s" % (os_, arch, ext)))
    tmp = out / "_prom"
    root = extract_tgz(get(asset["browser_download_url"], True), tmp)
    dest = out / "prometheus"
    shutil.rmtree(dest, ignore_errors=True)
    dest.mkdir(parents=True)
    exe = "prometheus.exe" if os_ == "windows" else "prometheus"
    shutil.copy2(root / exe, dest / exe)
    shutil.copy2(root / "LICENSE", dest / "LICENSE")
    if (root / "NOTICE").exists():
        shutil.copy2(root / "NOTICE", dest / "NOTICE")
    shutil.rmtree(tmp)
    print("  ->", rel["tag_name"], flush=True)
    return rel["tag_name"]


def grafana_urls(os_, arch, version):
    """Busca la URL del tarball OSS de Grafana para esa plataforma."""
    if not version:
        rel = json.loads(get("https://api.github.com/repos/grafana/grafana/releases/latest"))
        version = rel["tag_name"].lstrip("v")
    ext = ".zip" if os_ == "windows" else ".tar.gz"
    cands = []
    try:
        info = json.loads(get("https://grafana.com/api/grafana/versions/%s" % version))
        for p in info.get("packages", []):
            u = p.get("url", "")
            if ("_%s_%s%s" % (os_, arch, ext) in u or ".%s-%s%s" % (os_, arch, ext) in u) and "enterprise" not in u:
                cands.append(u)
    except Exception as e:  # noqa
        print("  API de grafana.com sin respuesta:", e, flush=True)
    try:
        rel = json.loads(get("https://api.github.com/repos/grafana/grafana/releases/tags/v%s" % version))
        for m in re.finditer(r"https://dl\.grafana\.com/[^\s)\"']+", rel.get("body", "")):
            u = m.group(0)
            if "_%s_%s%s" % (os_, arch, ext) in u and "enterprise" not in u:
                cands.append(u)
        for a in rel.get("assets", []):
            if a["name"].endswith("_%s_%s%s" % (os_, arch, ext)) and "enterprise" not in a["name"]:
                cands.append(a["browser_download_url"])
    except Exception as e:  # noqa
        print("  release de GitHub sin respuesta:", e, flush=True)
    cands.append("https://dl.grafana.com/oss/release/grafana-%s.%s-%s%s" % (version, os_, arch, ext))
    return version, list(dict.fromkeys(cands))


def fetch_grafana(os_, arch, out, version):
    version, urls = grafana_urls(os_, arch, version)
    print("Grafana", version, flush=True)
    data = None
    for u in urls:
        try:
            data = get(u, True)
            break
        except Exception as e:  # noqa
            print("  no:", e, flush=True)
    if data is None:
        raise SystemExit("No encuentro Grafana %s para %s-%s" % (version, os_, arch))
    tmp = out / "_graf"
    root = extract_tgz(data, tmp)
    dest = out / "grafana"
    shutil.rmtree(dest, ignore_errors=True)
    shutil.move(str(root), str(dest))
    shutil.rmtree(tmp, ignore_errors=True)
    return version


def brew_grafana(out):
    """Último recurso en macOS: Grafana de Homebrew."""
    subprocess.run(["brew", "install", "grafana"], check=True)
    prefix = subprocess.run(["brew", "--prefix", "grafana"], capture_output=True, text=True, check=True).stdout.strip()
    dest = out / "grafana"
    shutil.rmtree(dest, ignore_errors=True)
    shutil.copytree(Path(prefix) / "share" / "grafana", dest, symlinks=False)
    (dest / "bin").mkdir(exist_ok=True)
    shutil.copy2(Path(prefix) / "bin" / "grafana", dest / "bin" / "grafana")


def fetch_plugins(out):
    pdir = out / "grafana-plugins"
    pdir.mkdir(parents=True, exist_ok=True)
    for pid in PLUGINS:
        print("Plugin", pid, flush=True)
        info = json.loads(get("https://grafana.com/api/plugins/%s" % pid))
        ver = info["version"]
        data = get("https://grafana.com/api/plugins/%s/versions/%s/download" % (pid, ver), True)
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            z.extractall(pdir)
        print("  ->", ver, flush=True)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--os", default="darwin")
    ap.add_argument("--arch", default="amd64")
    ap.add_argument("--out", default="build/runtime")
    ap.add_argument("--prometheus-version", default=os.environ.get("PROMETHEUS_VERSION", ""))
    ap.add_argument("--grafana-version", default=os.environ.get("GRAFANA_VERSION", "13.3.2"))
    a = ap.parse_args()
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    versions = {"prometheus": fetch_prometheus(a.os, a.arch, out, a.prometheus_version)}
    try:
        versions["grafana"] = fetch_grafana(a.os, a.arch, out, a.grafana_version)
    except SystemExit as e:
        if a.os != "darwin" or not shutil.which("brew"):
            raise
        print(e, "-> pruebo con Homebrew", flush=True)
        brew_grafana(out)
        versions["grafana"] = "homebrew"
    fetch_plugins(out)
    (out / "versions.json").write_text(json.dumps(versions, indent=2))
    print("Listo:", versions, flush=True)


if __name__ == "__main__":
    sys.exit(main())
