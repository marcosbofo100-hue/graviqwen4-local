<#
.SYNOPSIS
Arranca el frontend ligero React + Vite en una terminal externa.
#>
param(
    [int]$Port = 5173
)

$ErrorActionPreference = "Stop"

$frontendDir = (Resolve-Path (Join-Path $PSScriptRoot "..\frontend")).Path

# Limpiar instancia previa de Vite en el mismo puerto para evitar colisiones
try {
    $listeners = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
    foreach ($conn in $listeners) {
        $proc = Get-CimInstance Win32_Process -Filter "ProcessId=$($conn.OwningProcess)" -ErrorAction SilentlyContinue
        if ($proc -and ($proc.Name -match "node" -or $proc.CommandLine -match "vite")) {
            Write-Host "Deteniendo frontend previo en puerto $Port (PID $($proc.ProcessId))..."
            Stop-Process -Id $proc.ProcessId -Force -ErrorAction SilentlyContinue
            Start-Sleep -Milliseconds 300
        }
    }
} catch {}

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
