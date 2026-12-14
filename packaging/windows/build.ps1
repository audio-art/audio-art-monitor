# Construye "Audio Art Monitor" para Windows (carpeta de la app + instalador .exe con Inno Setup).
#   powershell -ExecutionPolicy Bypass -File packaging\windows\build.ps1
#   ... build.ps1 -Edition wireless   -> edición solo Wireless ("Audio Art Wireless Monitor")
# Necesita Python 3, internet e Inno Setup 6.
param([string]$Edition = "full")
$ErrorActionPreference = "Stop"
$env:PYTHONUTF8 = "1"
Set-Location (Join-Path $PSScriptRoot "..\..")
$ROOT = (Get-Location).Path
$VERSION = (Select-String -Path "$ROOT\app\supervisor.py" -Pattern 'VERSION = "([^"]+)"').Matches[0].Groups[1].Value
if ($Edition -eq "wireless") {
    $NAME = "Audio Art Wireless Monitor"; $FILE = "Audio-Art-Wireless-Monitor"
    $APPID = "{{2B7E9D04-3C51-4F86-A1E2-6D0B8C4F7A19}"
    $DASHES = @("$ROOT\dashboards\wireless.json"); $LEEME = "$ROOT\packaging\windows\LEEME-wireless.txt"
} else {
    $Edition = "full"
    $NAME = "Audio Art Monitor"; $FILE = "Audio-Art-Monitor"
    $APPID = "{{8F3C2A51-6B7E-4E0A-9C1D-AA0E5D1F2B63}"
    $DASHES = @("$ROOT\dashboards\*.json"); $LEEME = "$ROOT\packaging\windows\LEEME.txt"
}
$B = "$ROOT\build"
$BRAND = "$ROOT\wireless\grafana\brand"
Write-Host "== $NAME $VERSION - Windows - edicion $Edition"

function Run($exe) {
    & $exe @args
    if ($LASTEXITCODE -ne 0) { throw "Fallo: $exe $args" }
}

New-Item -ItemType Directory -Force -Path $B | Out-Null
Remove-Item -Recurse -Force "$B\dist-win", "$B\work-win" -ErrorAction SilentlyContinue

Write-Host "== Entorno de Python"
Run python -m venv "$B\venv-win"
$PY = "$B\venv-win\Scripts\python.exe"
Run $PY -m pip install -q --upgrade pip
Run $PY -m pip install -q pyinstaller pystray pillow zeroconf prometheus_client
# netaudio va DENTRO de la app: sin él no hay canales TX/RX, suscripciones ni ancho de banda de Dante.
$NA_ARGS = @()
if ($Edition -ne "wireless") {
    & $PY -m pip install -q netaudio
    if ($LASTEXITCODE -eq 0) {
        Run $PY packaging\patch_netaudio.py
        $NA_ARGS = @("--collect-all", "netaudio", "--copy-metadata", "netaudio")
        Write-Host "netaudio incluido: $(& $PY -m pip show netaudio | Select-String '^Version')"
    } else {
        Write-Warning "No se pudo instalar netaudio: la app no tendrá canales, suscripciones ni ancho de banda de Dante"
    }
}

Write-Host "== Prometheus, Grafana y plugin"
if (!(Test-Path "$B\runtime-win\versions.json") -or $env:REFRESH_RUNTIME -eq "1") {
    Remove-Item -Recurse -Force "$B\runtime-win" -ErrorAction SilentlyContinue
    Run $PY packaging\fetch_runtime.py --os windows --arch amd64 --out "$B\runtime-win"
}

Write-Host "== Dashboards e icono"
Run $PY dashboards\build_home.py
Run $PY -c "from PIL import Image; Image.open(r'$BRAND\icon_256.png').convert('RGBA').save(r'$B\AudioArt.ico', sizes=[(16,16),(24,24),(32,32),(48,48),(64,64),(128,128),(256,256)])"

Write-Host "== PyInstaller"
Run $PY -m PyInstaller --noconfirm --clean --windowed `
  --name $NAME --icon "$B\AudioArt.ico" `
  --distpath "$B\dist-win" --workpath "$B\work-win" --specpath $B `
  --paths "$ROOT\app" --paths "$ROOT\dante" --paths "$ROOT\ravenna\exporter" --paths "$ROOT\wireless\exporter" `
  --hidden-import supervisor --hidden-import netifs `
  --hidden-import dante_exporter --hidden-import ravenna_exporter --hidden-import wireless_exporter `
  --hidden-import core --hidden-import discovery --hidden-import passwords `
  --collect-submodules drivers --collect-submodules zeroconf --collect-submodules pystray `
  @NA_ARGS `
  "$ROOT\app\audioart_monitor.py"

$APP = "$B\dist-win\$NAME"
$R = "$APP\resources"

if ($NA_ARGS.Count -gt 0) {
    # netaudio 0.6 necesita su motor nativo (netaudio\bin\netaudio-daemon.exe) junto a sus módulos.
    $NA_SRC = (& $PY -c "import netaudio, os; print(os.path.join(os.path.dirname(netaudio.__file__), 'bin'))").Trim()
    $NA_DST = "$APP\_internal\netaudio\bin"
    if ((Test-Path $NA_SRC) -and -not (Test-Path "$NA_DST\netaudio-daemon.exe")) {
        New-Item -ItemType Directory -Force -Path $NA_DST | Out-Null
        Copy-Item "$NA_SRC\*" $NA_DST -Force
    }
    if (Test-Path "$NA_DST\netaudio-daemon.exe") { Write-Host "motor de netaudio incluido: $NA_DST" }
    elseif (Test-Path $NA_SRC) { throw "No se pudo incluir el motor de netaudio (netaudio-daemon.exe)" }
}

Write-Host "== Copiando Prometheus, Grafana, dashboards y marca"
New-Item -ItemType Directory -Force -Path $R, "$R\dashboards", "$R\brand", "$R\licenses" | Out-Null
Copy-Item -Recurse "$B\runtime-win\prometheus", "$B\runtime-win\grafana", "$B\runtime-win\grafana-plugins" $R
Copy-Item $DASHES "$R\dashboards\"
[IO.File]::WriteAllText("$R\edition.json", "{""edition"": ""$Edition""}")
Copy-Item "$BRAND\banner_small.jpg", "$BRAND\fav32.png", "$BRAND\icon_256.png" "$R\brand\"
Copy-Item "$BRAND\grafana_icon.svg", "$BRAND\fav32.png", "$BRAND\apple-touch-icon.png" "$R\grafana\public\img\" -ErrorAction SilentlyContinue
Copy-Item "$R\grafana\LICENSE" "$R\licenses\grafana-LICENSE.txt" -ErrorAction SilentlyContinue
Copy-Item "$R\prometheus\LICENSE" "$R\licenses\prometheus-LICENSE.txt"
Copy-Item "$B\runtime-win\versions.json" "$R\versions.json"
Copy-Item $LEEME "$APP\LEEME.txt"

Write-Host "== Aligerando Grafana"
Run $PY packaging\trim_grafana.py "$R\grafana" "$R\grafana-plugins"
Run $PY packaging\verify_plugins.py "$R\grafana-plugins"

Write-Host "== Instalador (Inno Setup)"
$ISCC = @("${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe", "$env:ProgramFiles\Inno Setup 6\ISCC.exe") | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $ISCC) {
    Run choco install innosetup -y --no-progress
    $ISCC = "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe"
}
Run $ISCC /Q "/DAppVersion=$VERSION" "/DAppName=$NAME" "/DAppId=$APPID" "/DOutBase=$FILE-$VERSION-windows-setup" "/DSourceDir=$APP" "/DOutDir=$B" "/DIconFile=$B\AudioArt.ico" "$ROOT\packaging\windows\installer.iss"
Get-ChildItem "$B\*setup.exe" | ForEach-Object { Write-Host ("Listo: {0} ({1:N0} MB)" -f $_.FullName, ($_.Length / 1MB)) }
