<#
.SYNOPSIS
Arranca el backend orquestador FastAPI para Qwen4 Local Antigravity en una terminal externa.
#>
param(
    [int]$Port = 8000,
    [string]$BindHost = "127.0.0.1",
    [switch]$NoReload
)

$ErrorActionPreference = "Stop"

# Cerrar instancia previa de app.main:app en el mismo puerto para evitar servir codigo viejo
try {
    $listeners = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
    foreach ($conn in $listeners) {
        $proc = Get-CimInstance Win32_Process -Filter "ProcessId=$($conn.OwningProcess)" -ErrorAction SilentlyContinue
        if ($proc -and $proc.CommandLine -match "app\.main:app|uvicorn") {
            Write-Host "Deteniendo backend previo en puerto $Port (PID $($proc.ProcessId))..."
            Stop-Process -Id $proc.ProcessId -Force -ErrorAction SilentlyContinue
            Start-Sleep -Milliseconds 500
        }
    }
} catch {}

$backendDir = (Resolve-Path (Join-Path $PSScriptRoot "..\backend")).Path
$argsList = @("run", "--directory", $backendDir, "uvicorn", "app.main:app", "--host", $BindHost, "--port", "$Port")
if (-not $NoReload) {
    $appDir = Join-Path $backendDir "app"
    $argsList += @("--reload", "--reload-dir", $appDir)
}

Write-Host "Iniciando backend FastAPI en http://${BindHost}:${Port}..."
& uv @argsList
