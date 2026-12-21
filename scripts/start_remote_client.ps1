<#
.SYNOPSIS
Arranca GraviQwen 4 Local en Modo Cliente Remoto (sin GPU local ni modelos de 34 GB).
Conecta este equipo a un servidor Basalt o llama-server corriendo en tu PC principal (LAN o Tailscale).
#>
param(
    [string]$ServerUrl = "",
    [string]$ApiKey = "",
    [switch]$Reconfigure
)

$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$cfgDir = Join-Path $repoRoot "config"
$cfgFile = Join-Path $cfgDir "remote_client.json"
$backendDir = Join-Path $repoRoot "backend"
$venvPy = Join-Path $backendDir ".venv\Scripts\python.exe"

Write-Host "===============================================================================" -ForegroundColor Cyan
Write-Host "  GraviQwen 4 Local - Modo Cliente Remoto (sin GPU local)" -ForegroundColor Cyan
Write-Host "===============================================================================" -ForegroundColor Cyan
Write-Host ""

$savedUrl = ""
$savedKey = ""
if ((-not $Reconfigure) -and (Test-Path $cfgFile)) {
    try {
        $parsed = Get-Content $cfgFile -Raw | ConvertFrom-Json
        if ($parsed.url) { $savedUrl = [string]$parsed.url }
        if ($parsed.api_key) { $savedKey = [string]$parsed.api_key }
    } catch {}
}

$targetUrl = if ($ServerUrl) { $ServerUrl } elseif ($savedUrl) { $savedUrl } else { "" }
$targetKey = if ($ApiKey) { $ApiKey } elseif ($savedKey) { $savedKey } else { "" }

if (-not $targetUrl) {
    $promptUrl = Read-Host "URL del servidor Basalt/llama (ej. http://192.168.1.50:8080 o IP Tailscale)"
    $targetUrl = $promptUrl.Trim()
}
if (-not $targetUrl) {
    throw "Debes indicar la URL del servidor LLM remoto."
}
if ($targetUrl -notmatch "^https?://") {
    $targetUrl = "http://$targetUrl"
}
$targetUrl = $targetUrl.TrimEnd('/')

if ($Reconfigure -or (-not $savedUrl -and -not $targetKey)) {
    $promptKey = Read-Host "API Key del servidor (Enter si no requiere)"
    $targetKey = $promptKey.Trim()
}

# Guardar configuracion localmente (config/remote_client.json esta ignorado por Git)
if (-not (Test-Path $cfgDir)) { New-Item -ItemType Directory -Path $cfgDir -Force | Out-Null }
$cfgObj = [ordered]@{
    url        = $targetUrl
    api_key    = $targetKey
    updated_at = (Get-Date).ToString("yyyy-MM-ddTHH:mm:ss")
}
$cfgObj | ConvertTo-Json -Depth 2 | Set-Content -Path $cfgFile -Encoding UTF8

# 1. Instalar entorno Python ligero si aun no existe (sin modelos ni GPU)
if (-not (Test-Path $venvPy)) {
    Write-Host "[1/2] Creando entorno Python ligero en backend\.venv..." -ForegroundColor Yellow
    $uvCmd = Get-Command uv -ErrorAction SilentlyContinue
    if ($uvCmd) {
        Push-Location $backendDir
        try {
            & uv sync --no-dev
            if ($LASTEXITCODE -ne 0) { throw "uv sync fallo con codigo $LASTEXITCODE" }
        } finally {
            Pop-Location
        }
    } else {
        $pyCmd = Get-Command python -ErrorAction SilentlyContinue
        if (-not $pyCmd) {
            throw "No se encontro 'uv' ni 'python' (3.12+). Instala Python 3.12+ o uv (https://docs.astral.sh/uv/) e intenta de nuevo."
        }
        & $pyCmd.Source -m venv (Join-Path $backendDir ".venv")
        & $venvPy -m pip install --upgrade pip
        & $venvPy -m pip install $backendDir
        if ($LASTEXITCODE -ne 0) { throw "pip install fallo con codigo $LASTEXITCODE" }
    }
}

# 2. Probar conectividad basica contra el servidor remoto
Write-Host "[2/2] Comprobando conexion con $targetUrl/health ..." -ForegroundColor Cyan
try {
    $headers = @{}
    if ($targetKey) { $headers["Authorization"] = "Bearer $targetKey" }
    $resp = Invoke-RestMethod -Uri "$targetUrl/health" -Headers $headers -TimeoutSec 4
    $svc = if ($resp.service) { $resp.service } else { "LLM" }
    $mdl = if ($resp.model) { " ($($resp.model))" } else { "" }
    Write-Host "  Conectado a $svc$mdl en $targetUrl" -ForegroundColor Green
} catch {
    Write-Host "  AVISO: No respondio $targetUrl/health todavia ($($_.Exception.Message))." -ForegroundColor Yellow
    Write-Host "  Verifica que el servidor en tu PC principal este activo en modo LAN (Lanzar_Qwen4_Local.bat con tecla L o parametro LAN) y el puerto 8080 abierto en el firewall." -ForegroundColor DarkGray
    Write-Host "  El cliente se abrira de todos modos y se conectara automaticamente en cuanto responda." -ForegroundColor DarkGray
    Start-Sleep -Seconds 2
}

$env:QWEN4_LLAMA_URL = $targetUrl
$env:QWEN4_LLM_API_KEY = $targetKey
$env:QWEN4_REMOTE_LLM = "1"
$env:QWEN4_PRELOAD_WHISPER = "0"

Write-Host ""
Write-Host "  Configuracion guardada en: $cfgFile (pasa -Reconfigure para cambiarla)" -ForegroundColor DarkGray
Write-Host ""

& (Join-Path $PSScriptRoot "supervisor\SupervisorUI.ps1") -Engine remote
