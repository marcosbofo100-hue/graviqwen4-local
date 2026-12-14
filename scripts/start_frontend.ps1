<#
.SYNOPSIS
Arranca el frontend ligero React + Vite en una terminal externa.
#>
param(
    [int]$Port = 5173
)

$ErrorActionPreference = "Stop"

$frontendDir = (Resolve-Path (Join-Path $PSScriptRoot "..\frontend")).Path
Push-Location $frontendDir
try {
    if (-not (Test-Path "node_modules") -or -not (Test-Path "node_modules\@xterm\xterm")) {
        Write-Host "Instalando dependencias del frontend (npm install)..."
        & npm install
        if ($LASTEXITCODE -ne 0) {
            throw "Error ejecutando npm install en frontend (exit code $LASTEXITCODE)."
        }
    }
    Write-Host "Iniciando frontend Vite en todas las interfaces (puerto ${Port})..."
    & npm run dev -- --port $Port --host 0.0.0.0
}
finally {
    Pop-Location
}
