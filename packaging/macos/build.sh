#!/bin/bash
# Construye "Audio Art Monitor.app" y su .dmg en un Mac (o en GitHub Actions).
#   bash packaging/macos/build.sh            -> arquitectura de este Mac
#   bash packaging/macos/build.sh x86_64     -> Intel
#   bash packaging/macos/build.sh arm64      -> Apple Silicon
#   bash packaging/macos/build.sh x86_64 wireless  -> edición solo Wireless ("Audio Art Wireless Monitor")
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
EDITION="${2:-${EDITION:-full}}"
VERSION=$(python3 -c "import re;print(re.search(r'VERSION = \"([^\"]+)\"', open('app/supervisor.py').read()).group(1))")
if [ "$EDITION" = "wireless" ]; then
  NAME="Audio Art Wireless Monitor"; FILE="Audio-Art-Wireless-Monitor"; BUNDLE="es.audio-art.wireless-monitor"
  DASHES="dashboards/wireless.json"; LEEME="packaging/macos/LEEME-wireless.txt"
  NETDESC="Audio Art Wireless Monitor busca en la red local los receptores e IEM Shure, Sennheiser y Wisycom."
  BONJOUR='["_ssc._udp","_ssc-https._tcp","_http._tcp"]'
else
  EDITION=full
  NAME="Audio Art Monitor"; FILE="Audio-Art-Monitor"; BUNDLE="es.audio-art.monitor"
  DASHES="dashboards/*.json"; LEEME="packaging/macos/LEEME.txt"
  NETDESC="Audio Art Monitor escucha la red para encontrar equipos Dante, RAVENNA/AES67 e inalámbricos."
  BONJOUR='["_netaudio-arc._udp","_netaudio-cmc._udp","_netaudio-dbc._udp","_netaudio-chan._udp","_ravenna._tcp","_ravenna_session._tcp","_rtsp._tcp","_http._tcp","_ssc._udp","_ssc-https._tcp"]'
fi
B="$ROOT/build"
BRAND="$ROOT/wireless/grafana/brand"
echo "== $NAME $VERSION · macOS $LABEL · edición $EDITION"

rm -rf "$B/dist" "$B/work" "$B/dmg"
mkdir -p "$B"

echo "== Entorno de Python"
python3 -m venv "$B/venv"
"$B/venv/bin/pip" install -q --upgrade pip
"$B/venv/bin/pip" install -q pyinstaller rumps zeroconf prometheus_client
# netaudio va DENTRO de la app (canales TX/RX, suscripciones y ancho de banda de Dante)
NA_ARGS=()
if [ "${EDITION:-full}" != "wireless" ] && "$B/venv/bin/pip" install -q netaudio; then
  "$B/venv/bin/python" packaging/patch_netaudio.py
  NA_ARGS=(--collect-all netaudio --copy-metadata netaudio)
else
  echo "AVISO: netaudio no incluido (sin canales, suscripciones ni ancho de banda de Dante)"
fi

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
  --osx-bundle-identifier "$BUNDLE" \
  --icon "$B/AudioArt.icns" \
  --distpath "$B/dist" --workpath "$B/work" --specpath "$B" \
  --paths "$ROOT/app" --paths "$ROOT/dante" --paths "$ROOT/ravenna/exporter" --paths "$ROOT/wireless/exporter" \
  --hidden-import supervisor --hidden-import netifs \
  --hidden-import dante_exporter --hidden-import ravenna_exporter --hidden-import wireless_exporter \
  --hidden-import core --hidden-import discovery --hidden-import passwords \
  --collect-submodules drivers --collect-submodules zeroconf --collect-submodules rumps \
  ${NA_ARGS[@]+"${NA_ARGS[@]}"} \
  "$ROOT/app/audioart_monitor.py"

APP="$B/dist/$NAME.app"
R="$APP/Contents/Resources"

echo "== Copiando Prometheus, Grafana, dashboards y marca"
cp -R "$B/runtime/prometheus" "$B/runtime/grafana" "$B/runtime/grafana-plugins" "$R/"
mkdir -p "$R/dashboards" "$R/brand" "$R/licenses"
cp $DASHES "$R/dashboards/"
echo "{\"edition\": \"$EDITION\"}" > "$R/edition.json"
cp "$BRAND/banner_small.jpg" "$BRAND/fav32.png" "$BRAND/icon_256.png" "$R/brand/"
cp "$B/menubar.png" "$R/brand/menubar.png"
cp "$BRAND/grafana_icon.svg" "$BRAND/fav32.png" "$BRAND/apple-touch-icon.png" "$R/grafana/public/img/" 2>/dev/null || true
cp "$R/grafana/LICENSE" "$R/licenses/grafana-LICENSE.txt" 2>/dev/null || true
cp "$R/prometheus/LICENSE" "$R/licenses/prometheus-LICENSE.txt"
cp "$B/runtime/versions.json" "$R/versions.json"

echo "== Aligerando Grafana"
python3 packaging/trim_grafana.py "$R/grafana" "$R/grafana-plugins"
python3 packaging/verify_plugins.py "$R/grafana-plugins"

chmod -R u+w "$APP"

echo "== Info.plist"
PL="$APP/Contents/Info.plist"
plutil -replace LSUIElement -bool true "$PL"
plutil -replace CFBundleShortVersionString -string "$VERSION" "$PL"
plutil -replace CFBundleVersion -string "$VERSION" "$PL"
plutil -replace LSMinimumSystemVersion -string "12.0" "$PL"
plutil -replace NSHumanReadableCopyright -string "Audio Art · www.audio-art.es" "$PL"
plutil -replace NSLocalNetworkUsageDescription -string "$NETDESC" "$PL"
plutil -replace NSBonjourServices -json "$BONJOUR" "$PL"

echo "== Firma (ad-hoc)"
find "$R/prometheus" "$R/grafana/bin" -type f -perm -u+x -exec codesign --force --sign - {} \;
codesign --force --deep --sign - "$APP"
codesign --verify --verbose=1 "$APP" || true

echo "== DMG"
mkdir -p "$B/dmg"
cp -R "$APP" "$B/dmg/"
ln -s /Applications "$B/dmg/Applications"
cp "$LEEME" "$B/dmg/LEEME - Instalar.txt"
DMG="$B/$FILE-$VERSION-mac-$LABEL.dmg"
rm -f "$DMG"
# hdiutil falla a veces con "Resource busy" (el antivirus de macOS revisando los archivos): reintentar
for i in 1 2 3 4 5; do
  hdiutil create -volname "$NAME" -srcfolder "$B/dmg" -ov -format ULMO "$DMG" >/dev/null && break
  echo "hdiutil falló (intento $i); reintento en 15 s"; sleep 15
  [ "$i" = 5 ] && exit 1
done
ls -lh "$DMG"
echo "Listo: $DMG"
