$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$VenvPyInstaller = Join-Path $Root ".venv\Scripts\pyinstaller.exe"

if (-not (Test-Path $VenvPyInstaller)) {
    Write-Host "Creando entorno virtual e instalando dependencias..."
    python -m venv (Join-Path $Root ".venv")
    & (Join-Path $Root ".venv\Scripts\pip.exe") install -r (Join-Path $PSScriptRoot "requirements.txt")
}

Write-Host "Compilando CollarGPS_Simulador.exe..."
& $VenvPyInstaller `
    --noconfirm `
    --onefile `
    --windowed `
    --name "CollarGPS_Simulador" `
    --distpath $Root `
    --workpath (Join-Path $PSScriptRoot "build") `
    --specpath $PSScriptRoot `
    (Join-Path $PSScriptRoot "collar_simulator.py")

Write-Host "Listo! Ejecutable generado en: $(Join-Path $Root 'CollarGPS_Simulador.exe')"
