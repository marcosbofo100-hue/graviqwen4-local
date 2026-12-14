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

$backendDir = (Resolve-Path (Join-Path $PSScriptRoot "..\backend")).Path

# Cerrar instancia previa o procesos uvicorn huerfanos de este workspace
try {
    $killedAny = $false
    $listeners = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
    foreach ($conn in $listeners) {
        $proc = Get-CimInstance Win32_Process -Filter "ProcessId=$($conn.OwningProcess)" -ErrorAction SilentlyContinue
        if ($proc -and $proc.CommandLine -match "app\.main:app|uvicorn") {
            Write-Host "Deteniendo backend previo en puerto $Port (PID $($proc.ProcessId))..."
            Stop-Process -Id $proc.ProcessId -Force -ErrorAction SilentlyContinue
            $killedAny = $true
        }
    }
    $escapedDir = [regex]::Escape($backendDir)
    $orphans = Get-CimInstance Win32_Process -ErrorAction SilentlyContinue |
        Where-Object {
            $_.ProcessId -ne $PID -and
            $_.Name -match "python|uvicorn" -and
            $_.CommandLine -match $escapedDir -and
            $_.CommandLine -match "app\.main:app|uvicorn"
        }
    foreach ($op in $orphans) {
        Write-Host "Limpiando proceso backend residual (PID $($op.ProcessId))..."
        Stop-Process -Id $op.ProcessId -Force -ErrorAction SilentlyContinue
        $killedAny = $true
    }
    if ($killedAny) { Start-Sleep -Milliseconds 500 }
} catch {}

$env:PYTHONUNBUFFERED = "1"
$venvPy = Join-Path $backendDir ".venv\Scripts\python.exe"
$venvReady = $false
if (Test-Path $venvPy) {
    try {
        & $venvPy -c "import uvicorn, fastapi, av, pymupdf" 2>$null
        if ($LASTEXITCODE -eq 0) { $venvReady = $true }
    } catch {}
}

$uvicornArgs = @("app.main:app", "--host", $BindHost, "--port", "$Port")
if (-not $NoReload) {
    $appDir = Join-Path $backendDir "app"
    $uvicornArgs += @("--reload", "--reload-dir", $appDir)
}

Write-Host "Iniciando backend FastAPI en http://${BindHost}:${Port}..."
if ($venvReady) {
    Push-Location $backendDir
    try {
        & $venvPy -u -m uvicorn @uvicornArgs
    } finally {
        Pop-Location
    }
} else {
    $argsList = @("run", "--directory", $backendDir, "uvicorn") + $uvicornArgs
    & uv @argsList
}
