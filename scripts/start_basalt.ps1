<#
.SYNOPSIS
Arranca Basalt (motor nativo optimizado para NVIDIA Blackwell / RTX 50) para GraviQwen 4 Local.
#>
param(
    [string]$BasaltDir = "",
    [string]$ModelPath = "",
    [string]$ListenHost = "127.0.0.1",
    [int]$Port = 8080,
    [int]$MaxContext = 65536,
    [string]$KvFormat = "int8",
    [string]$PleIo = "ram",
    [int]$IdleUnloadSeconds = 0,
    [switch]$NoVision
)

$ErrorActionPreference = "Stop"

function Resolve-BasaltDir([string]$Explicit) {
    if ($Explicit -and (Test-Path (Join-Path $Explicit "bin\basalt.exe"))) {
        return (Resolve-Path $Explicit).Path
    }
    if ($env:BASALT_DIR -and (Test-Path (Join-Path $env:BASALT_DIR "bin\basalt.exe"))) {
        return (Resolve-Path $env:BASALT_DIR).Path
    }
    $candidates = @()
    if (Test-Path "C:\basalt") {
        if (Test-Path "C:\basalt\bin\basalt.exe") { $candidates += "C:\basalt" }
        $subs = Get-ChildItem "C:\basalt" -Directory -ErrorAction SilentlyContinue | Sort-Object Name -Descending
        foreach ($d in $subs) {
            if (Test-Path (Join-Path $d.FullName "bin\basalt.exe")) { $candidates += $d.FullName }
        }
    }
    $repoTools = Join-Path (Split-Path -Parent $PSScriptRoot) "tools\basalt"
    if (Test-Path $repoTools) {
        if (Test-Path (Join-Path $repoTools "bin\basalt.exe")) { $candidates += $repoTools }
        $subs = Get-ChildItem $repoTools -Directory -ErrorAction SilentlyContinue | Sort-Object Name -Descending
        foreach ($d in $subs) {
            if (Test-Path (Join-Path $d.FullName "bin\basalt.exe")) { $candidates += $d.FullName }
        }
    }
    if ($candidates.Count -gt 0) { return $candidates[0] }
    return ""
}

function Resolve-BasaltModel([string]$Explicit) {
    if ($Explicit -and (Test-Path $Explicit)) {
        return (Resolve-Path $Explicit).Path
    }
    if ($env:BASALT_MODEL_PATH -and (Test-Path $env:BASALT_MODEL_PATH)) {
        return (Resolve-Path $env:BASALT_MODEL_PATH).Path
    }
    $modelsRoot = if ($env:QWEN4_MODELS_DIR) { $env:QWEN4_MODELS_DIR } else { "C:\models" }
    $preferred = @(
        (Join-Path $modelsRoot "basalt\Qwen4-35B-A3B-NVFP4.basalt"),
        (Join-Path $modelsRoot "Qwen4-35B-A3B-NVFP4.basalt")
    )
    foreach ($p in $preferred) {
        if (Test-Path $p) { return (Resolve-Path $p).Path }
    }
    $searchDirs = @((Join-Path $modelsRoot "basalt"), $modelsRoot) | Where-Object { Test-Path $_ }
    foreach ($dir in $searchDirs) {
        $found = Get-ChildItem $dir -Filter "*.basalt" -File -ErrorAction SilentlyContinue | Sort-Object Length -Descending | Select-Object -First 1
        if ($found) { return $found.FullName }
    }
    return ""
}

$resolvedDir = Resolve-BasaltDir $BasaltDir
if (-not $resolvedDir) {
    throw "No se encontro basalt.exe (busca en C:\basalt\basalt-*-windows-x64 o define BASALT_DIR). Descargalo desde https://github.com/jesdga95/basalt/releases"
}

$resolvedModel = Resolve-BasaltModel $ModelPath
if (-not $resolvedModel) {
    throw "No se encontro ningun pack .basalt en C:\models\basalt. Descarga Qwen4-35B-A3B-NVFP4.basalt desde https://huggingface.co/jesdga/Qwen4-35B-A3B-Basalt"
}

$exe = Join-Path $resolvedDir "bin\basalt.exe"
$modelName = [System.IO.Path]::GetFileName($resolvedModel)

$argsList = @(
    "serve",
    $resolvedModel,
    "--host", $ListenHost,
    "--port", "$Port",
    "--max-context", "$MaxContext",
    "--kv", $KvFormat,
    "--ple-io", $PleIo,
    "--health-loading", "503"
)

if (-not $NoVision) {
    $argsList += @("--vision", "dynamic")
}

$effIdleUnload = $IdleUnloadSeconds
if ($effIdleUnload -le 0 -and $env:BASALT_IDLE_UNLOAD_SECONDS) {
    $parsedIdle = 0
    if ([int]::TryParse($env:BASALT_IDLE_UNLOAD_SECONDS, [ref]$parsedIdle) -and $parsedIdle -gt 0) {
        $effIdleUnload = $parsedIdle
    }
}
if ($effIdleUnload -gt 0) {
    $argsList += @("--idle-unload", "$effIdleUnload")
}

Write-Host "Iniciando Basalt en http://${ListenHost}:${Port}..." -ForegroundColor Cyan
Write-Host "  Motor      : Basalt ($resolvedDir)"
Write-Host "  Modelo     : $modelName"
$idleTag = if ($effIdleUnload -gt 0) { " | IdleUnload=${effIdleUnload}s" } else { "" }
Write-Host "  Contexto   : $MaxContext | KV=$KvFormat | PLE=$PleIo | Drafter=DFlash 2 | Vision=$(if ($NoVision) { 'off' } else { 'dynamic' })$idleTag"

Push-Location $resolvedDir
try {
    & $exe @argsList
} finally {
    Pop-Location
}
