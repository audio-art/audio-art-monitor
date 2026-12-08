# Construye "Audio Art Monitor" para Windows (carpeta de la app + instalador .exe con Inno Setup).
#   powershell -ExecutionPolicy Bypass -File packaging\windows\build.ps1
# Necesita Python 3, internet e Inno Setup 6.
$ErrorActionPreference = "Stop"
$env:PYTHONUTF8 = "1"
Set-Location (Join-Path $PSScriptRoot "..\..")
$ROOT = (Get-Location).Path
$VERSION = (Select-String -Path "$ROOT\app\supervisor.py" -Pattern 'VERSION = "([^"]+)"').Matches[0].Groups[1].Value
$NAME = "Audio Art Monitor"
$B = "$ROOT\build"
$BRAND = "$ROOT\wireless\grafana\brand"
Write-Host "== $NAME $VERSION - Windows"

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
  --hidden-import core --hidden-import discovery `
  --collect-submodules drivers --collect-submodules zeroconf --collect-submodules pystray `
  "$ROOT\app\audioart_monitor.py"

$APP = "$B\dist-win\$NAME"
$R = "$APP\resources"

Write-Host "== Copiando Prometheus, Grafana, dashboards y marca"
New-Item -ItemType Directory -Force -Path $R, "$R\dashboards", "$R\brand", "$R\licenses" | Out-Null
Copy-Item -Recurse "$B\runtime-win\prometheus", "$B\runtime-win\grafana", "$B\runtime-win\grafana-plugins" $R
Copy-Item "$ROOT\dashboards\*.json" "$R\dashboards\"
Copy-Item "$BRAND\banner_small.jpg", "$BRAND\fav32.png", "$BRAND\icon_256.png" "$R\brand\"
Copy-Item "$BRAND\grafana_icon.svg", "$BRAND\fav32.png", "$BRAND\apple-touch-icon.png" "$R\grafana\public\img\" -ErrorAction SilentlyContinue
Copy-Item "$R\grafana\LICENSE" "$R\licenses\grafana-LICENSE.txt" -ErrorAction SilentlyContinue
Copy-Item "$R\prometheus\LICENSE" "$R\licenses\prometheus-LICENSE.txt"
Copy-Item "$B\runtime-win\versions.json" "$R\versions.json"
Copy-Item "$ROOT\packaging\windows\LEEME.txt" "$APP\LEEME.txt"

Write-Host "== Aligerando Grafana"
Run $PY packaging\trim_grafana.py "$R\grafana" "$R\grafana-plugins"

Write-Host "== Instalador (Inno Setup)"
$ISCC = @("${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe", "$env:ProgramFiles\Inno Setup 6\ISCC.exe") | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $ISCC) {
    Run choco install innosetup -y --no-progress
    $ISCC = "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe"
}
Run $ISCC /Q "/DAppVersion=$VERSION" "/DSourceDir=$APP" "/DOutDir=$B" "/DIconFile=$B\AudioArt.ico" "$ROOT\packaging\windows\installer.iss"
Get-ChildItem "$B\*setup.exe" | ForEach-Object { Write-Host ("Listo: {0} ({1:N0} MB)" -f $_.FullName, ($_.Length / 1MB)) }
