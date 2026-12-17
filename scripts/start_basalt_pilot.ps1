param(
    [string]$BasaltDir = "C:\basalt\basalt-v0.8.0-windows-x64",
    [string]$ModelPath = "C:\models\basalt\Qwen4-35B-A3B-NVFP4.basalt",
    [string]$ListenHost = "127.0.0.1",
    [int]$Port = 8081,
    [int]$MaxContext = 65536,
    [string]$KvFormat = "int8",
    [string]$PleIo = "ram",
    [switch]$NoVision
)

$ErrorActionPreference = "Stop"

$exe = Join-Path $BasaltDir "bin\basalt.exe"
if (-not (Test-Path $exe)) {
    throw "No se encontro basalt.exe en: $exe"
}
if (-not (Test-Path $ModelPath)) {
    throw "No se encontro el pack .basalt en: $ModelPath"
}

$argsList = @(
    "serve",
    $ModelPath,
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

Write-Host "Iniciando Basalt piloto en http://${ListenHost}:${Port}" -ForegroundColor Cyan
Write-Host "  Modelo     : $ModelPath"
Write-Host "  Contexto   : $MaxContext | KV=$KvFormat | PLE=$PleIo | Vision=$(if ($NoVision) { 'off' } else { 'dynamic' })"
Write-Host "  Conectar backend: `$env:QWEN4_LLAMA_URL='http://${ListenHost}:${Port}'" -ForegroundColor Yellow

Push-Location $BasaltDir
try {
    & $exe @argsList
} finally {
    Pop-Location
}
