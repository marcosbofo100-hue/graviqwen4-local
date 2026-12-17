<#
.SYNOPSIS
Arranca el Broker de Recursos (API local para otros proyectos) en 127.0.0.1:8095.
Uso:  powershell -ExecutionPolicy Bypass -File scripts\start_broker.ps1
#>
param(
    [int]$Port = 8095,
    [switch]$NoNewWindow
)

$ErrorActionPreference = "Stop"

$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$brokerMain = Join-Path $repoRoot "broker\main.py"
$venvPy = Join-Path $repoRoot "backend\.venv\Scripts\python.exe"

# Evitar una segunda instancia en el mismo puerto
try {
    $existing = Invoke-WebRequest -UseBasicParsing -Uri "http://127.0.0.1:$Port/health" -TimeoutSec 2
    if ($existing.StatusCode -eq 200) {
        Write-Host "El broker ya esta activo en http://127.0.0.1:$Port. No se lanza una segunda instancia."
        exit 0
    }
} catch {}

if (-not (Test-Path $venvPy)) {
    Write-Error "No existe el venv del backend ($venvPy). Ejecuta scripts/setup_env.ps1 primero."
    exit 1
}

# El broker usa las dependencias del venv del backend (fastapi, uvicorn, psutil, httpx)
$env:PYTHONPATH = Join-Path $repoRoot "broker"
Write-Host "Iniciando Qwen4 Resource Broker en http://127.0.0.1:$Port ..."

if ($NoNewWindow) {
    & $venvPy $brokerMain
} else {
    Start-Process -FilePath $venvPy -ArgumentList $brokerMain -WorkingDirectory $repoRoot `
        -WindowStyle Normal
    Write-Host "Broker lanzado en una ventana separada."
}