#!/bin/bash
# Construye "Audio Art Monitor.app" y su .dmg en un Mac (o en GitHub Actions).
#   bash packaging/macos/build.sh            -> arquitectura de este Mac
#   bash packaging/macos/build.sh x86_64     -> Intel
#   bash packaging/macos/build.sh arm64      -> Apple Silicon
# Necesita internet (descarga Prometheus, Grafana y el plugin de gráficos).
set -euo pipefail
cd "$(dirname "$0")/../.."
ROOT="$(pwd)"
ARCH="${1:-$(uname -m)}"
case "$ARCH" in
  x86_64|amd64) GOARCH=amd64; LABEL=intel ;;
  arm64|aarch64) GOARCH=arm64; LABEL=apple-silicon ;;
  *) echo "Arquitectura desconocida: $ARCH"; exit 1 ;;
esac
VERSION=$(python3 -c "import re;print(re.search(r'VERSION = \"([^\"]+)\"', open('app/supervisor.py').read()).group(1))")
NAME="Audio Art Monitor"
B="$ROOT/build"
BRAND="$ROOT/wireless/grafana/brand"
echo "== $NAME $VERSION · macOS $LABEL"

rm -rf "$B/dist" "$B/work" "$B/dmg"
mkdir -p "$B"

echo "== Entorno de Python"
python3 -m venv "$B/venv"
"$B/venv/bin/pip" install -q --upgrade pip
"$B/venv/bin/pip" install -q pyinstaller rumps zeroconf prometheus_client

echo "== Prometheus, Grafana y plugin"
if [ ! -f "$B/runtime/versions.json" ] || [ "${REFRESH_RUNTIME:-0}" = "1" ]; then
  rm -rf "$B/runtime"
  python3 packaging/fetch_runtime.py --os darwin --arch "$GOARCH" --out "$B/runtime"
fi

echo "== Dashboards e iconos"
python3 dashboards/build_home.py
rm -rf "$B/AudioArt.iconset"; mkdir -p "$B/AudioArt.iconset"
for s in 16 32 64 128 256 512; do
  sips -s format png -z $s $s "$BRAND/icon_256.png" --out "$B/AudioArt.iconset/icon_${s}x${s}.png" >/dev/null
done
for s in 16 32 128 256; do
  d=$((s*2)); cp "$B/AudioArt.iconset/icon_${d}x${d}.png" "$B/AudioArt.iconset/icon_${s}x${s}@2x.png" 2>/dev/null || \
    sips -s format png -z $d $d "$BRAND/icon_256.png" --out "$B/AudioArt.iconset/icon_${s}x${s}@2x.png" >/dev/null
done
iconutil -c icns "$B/AudioArt.iconset" -o "$B/AudioArt.icns"
sips -s format png -z 44 44 "$BRAND/icon_256.png" --out "$B/menubar.png" >/dev/null

echo "== PyInstaller"
"$B/venv/bin/pyinstaller" --noconfirm --clean --windowed \
  --name "$NAME" \
  --osx-bundle-identifier es.audio-art.monitor \
  --icon "$B/AudioArt.icns" \
  --distpath "$B/dist" --workpath "$B/work" --specpath "$B" \
  --paths "$ROOT/app" --paths "$ROOT/dante" --paths "$ROOT/ravenna/exporter" --paths "$ROOT/wireless/exporter" \
  --hidden-import supervisor --hidden-import netifs \
  --hidden-import dante_exporter --hidden-import ravenna_exporter --hidden-import wireless_exporter \
  --hidden-import core --hidden-import discovery \
  --collect-submodules drivers --collect-submodules zeroconf --collect-submodules rumps \
  "$ROOT/app/audioart_monitor.py"

APP="$B/dist/$NAME.app"
R="$APP/Contents/Resources"

echo "== Copiando Prometheus, Grafana, dashboards y marca"
cp -R "$B/runtime/prometheus" "$B/runtime/grafana" "$B/runtime/grafana-plugins" "$R/"
mkdir -p "$R/dashboards" "$R/brand" "$R/licenses"
cp dashboards/*.json "$R/dashboards/"
cp "$BRAND/banner_small.jpg" "$BRAND/fav32.png" "$BRAND/icon_256.png" "$R/brand/"
cp "$B/menubar.png" "$R/brand/menubar.png"
cp "$BRAND/grafana_icon.svg" "$BRAND/fav32.png" "$BRAND/apple-touch-icon.png" "$R/grafana/public/img/" 2>/dev/null || true
cp "$R/grafana/LICENSE" "$R/licenses/grafana-LICENSE.txt" 2>/dev/null || true
cp "$R/prometheus/LICENSE" "$R/licenses/prometheus-LICENSE.txt"
cp "$B/runtime/versions.json" "$R/versions.json"

echo "== Aligerando Grafana (mapas de depuración, tests, docs)"
find "$R/grafana/public" -name "*.map" -delete
find "$R/grafana-plugins" -name "*.map" -delete
rm -rf "$R/grafana/public/test" "$R/grafana/docs" "$R/grafana/packaging" "$R/grafana/storybook" "$R/grafana/scripts"
# data/ trae plugins: se quitan los que no usamos, pero se conserva el de Prometheus
echo "-- grafana/data antes:"; find "$R/grafana/data" -maxdepth 3 -type d | head -60
python3 - "$R/grafana/data" <<'PYEOF'
import json, os, shutil, sys
root = sys.argv[1]
keep = {"prometheus", "grafana-prometheus-datasource"}
for dp, dn, fn in os.walk(root, topdown=True):
    if "plugin.json" in fn:
        try:
            pid = json.load(open(os.path.join(dp, "plugin.json"))).get("id")
        except Exception:
            pid = None
        if pid in keep:
            print("  conservo", pid, dp)
        else:
            print("  quito", pid, dp)
            shutil.rmtree(dp)
        dn[:] = []
PYEOF
echo "-- grafana/data después:"; du -sh "$R/grafana/data"; find "$R/grafana/data" -maxdepth 3 -type d | head -30
# solo se usa bin/grafana; grafana-cli y grafana-server son copias del mismo programa
for f in grafana-cli grafana-server; do
  [ -f "$R/grafana/bin/$f" ] && [ ! -L "$R/grafana/bin/$f" ] && [ $(stat -f%z "$R/grafana/bin/$f") -gt 1000000 ] && rm -f "$R/grafana/bin/$f"
done
ls -la "$R/grafana/bin"
du -sh "$R"/* 2>/dev/null | sort -h | tail -8
du -sh "$R/grafana"/* "$R/grafana/public"/* 2>/dev/null | sort -h | tail -10

chmod -R u+w "$APP"

echo "== Info.plist"
PL="$APP/Contents/Info.plist"
plutil -replace LSUIElement -bool true "$PL"
plutil -replace CFBundleShortVersionString -string "$VERSION" "$PL"
plutil -replace CFBundleVersion -string "$VERSION" "$PL"
plutil -replace LSMinimumSystemVersion -string "12.0" "$PL"
plutil -replace NSHumanReadableCopyright -string "Audio Art · www.audio-art.es" "$PL"
plutil -replace NSLocalNetworkUsageDescription -string \
  "Audio Art Monitor escucha la red para encontrar equipos Dante, RAVENNA/AES67 e inalámbricos." "$PL"
plutil -replace NSBonjourServices -json \
  '["_netaudio-arc._udp","_netaudio-cmc._udp","_netaudio-dbc._udp","_netaudio-chan._udp","_ravenna._tcp","_ravenna_session._tcp","_rtsp._tcp","_http._tcp","_ssc._udp","_ssc-https._tcp"]' "$PL"

echo "== Firma (ad-hoc)"
find "$R/prometheus" "$R/grafana/bin" -type f -perm -u+x -exec codesign --force --sign - {} \;
codesign --force --deep --sign - "$APP"
codesign --verify --verbose=1 "$APP" || true

echo "== DMG"
mkdir -p "$B/dmg"
cp -R "$APP" "$B/dmg/"
ln -s /Applications "$B/dmg/Applications"
cp packaging/macos/LEEME.txt "$B/dmg/LEEME - Instalar.txt"
DMG="$B/Audio-Art-Monitor-$VERSION-mac-$LABEL.dmg"
rm -f "$DMG"
hdiutil create -volname "$NAME" -srcfolder "$B/dmg" -ov -format ULMO "$DMG" >/dev/null
ls -lh "$DMG"
echo "Listo: $DMG"
