<#
.SYNOPSIS
Arranca llama-server.exe localmente leyendo el perfil calibrado de config/llama_profile.json.
Pensado para ejecutarse manualmente en una terminal externa.

Nota de Fase 0: MTP viene desactivado por defecto (se activa via mtp_enabled en perfil o -EnableMtp).
#>
param(
    [int]$ContextSize = 0,
    [int]$Port = 8080,
    [int]$NCpuMoe = -1,
    [int]$Threads = 0,
    [string]$BindHost = "127.0.0.1",
    [switch]$AllowLan,
    [switch]$DisableKvQuant,
    [switch]$DisableVision,
    [switch]$EnableMtp
)

$ErrorActionPreference = "Stop"

$llamaExe = "C:\tools\llama.cpp\llama-server.exe"
$modelsRoot = "C:\models"
$modelPath = "C:\models\qwen4\UD-Q4_K_M\Qwen4-35B-A3B-UD-Q4_K_M-00001-of-00002.gguf"
$mmprojPath = "C:\models\qwen4\mmproj-F16.gguf"

$loadMode = "none"
$cacheTypeK = "q8_0"
$cacheTypeV = "q8_0"
$mtpFromProfile = $false
$specType = "draft-mtp"
$draftModelPath = ""
$specDraftNMax = 3
$visionEnabled = $true

$profilePath = Join-Path (Resolve-Path (Join-Path $PSScriptRoot "..")).Path "config\llama_profile.json"
if (Test-Path $profilePath) {
    try {
        $prof = Get-Content -Raw -Encoding UTF8 $profilePath | ConvertFrom-Json
        if ($prof.llama_server_exe -and (Test-Path $prof.llama_server_exe)) { $llamaExe = [string]$prof.llama_server_exe }
        if ($prof.model_path -and (Test-Path $prof.model_path)) { $modelPath = [string]$prof.model_path }
        if ($null -ne $prof.enable_vision) { $visionEnabled = [bool]$prof.enable_vision }
        if ((-not $DisableVision.IsPresent) -and $visionEnabled -and $prof.mmproj_path -and (Test-Path $prof.mmproj_path)) {
            $mmprojPath = [string]$prof.mmproj_path
        } elseif ((-not $DisableVision.IsPresent) -and $visionEnabled -and (Test-Path "C:\models\qwen4\mmproj-F16.gguf")) {
            $mmprojPath = "C:\models\qwen4\mmproj-F16.gguf"
        } else {
            $mmprojPath = ""
        }
        if ($ContextSize -le 0 -and $prof.ctx_size) { $ContextSize = [int]$prof.ctx_size }
        if ($NCpuMoe -lt 0 -and $null -ne $prof.n_cpu_moe) { $NCpuMoe = [int]$prof.n_cpu_moe }
        if ($Threads -le 0 -and $prof.threads) { $Threads = [int]$prof.threads }
        if ($prof.load_mode) { $loadMode = [string]$prof.load_mode }
        if ($prof.cache_type_k) { $cacheTypeK = [string]$prof.cache_type_k }
        if ($prof.cache_type_v) { $cacheTypeV = [string]$prof.cache_type_v }
        if ($null -ne $prof.mtp_enabled) { $mtpFromProfile = [bool]$prof.mtp_enabled }
        if ($prof.spec_type) { $specType = [string]$prof.spec_type }
        if ($prof.draft_model_path) { $draftModelPath = [string]$prof.draft_model_path }
        if ($prof.spec_draft_n_max) { $specDraftNMax = [int]$prof.spec_draft_n_max }
    } catch {}
}

# Fallback automatico si la ruta configurada del perfil no existe en otra maquina (p. ej. clon nuevo con UD-IQ3_XXS)
if (-not (Test-Path $modelPath) -and (Test-Path $modelsRoot)) {
    $candidates = Get-ChildItem -Path $modelsRoot -Filter "*.gguf" -Recurse -File |
        Where-Object { $_.Name -notlike "mmproj*" -and ($_.Name -notmatch "-0000[2-9]-of-" -and $_.Name -notmatch "-000[1-9]\d-of-") } |
        Sort-Object FullName
    $preferred = $candidates | Where-Object { $_.Name -match "UD-Q6_K_XL" } | Select-Object -First 1
    if (-not $preferred) { $preferred = $candidates | Where-Object { $_.Name -match "UD-Q4_K_M" } | Select-Object -First 1 }
    if (-not $preferred) { $preferred = $candidates | Where-Object { $_.Name -match "UD-IQ3_XXS" } | Select-Object -First 1 }
    if (-not $preferred) { $preferred = $candidates | Select-Object -First 1 }
    if ($preferred) {
        $modelPath = $preferred.FullName
        Write-Host "Modelo seleccionado automaticamente desde ${modelsRoot}: $modelPath"
        if ((-not $DisableVision.IsPresent) -and $visionEnabled -and (-not $mmprojPath -or -not (Test-Path $mmprojPath))) {
            $mmGuess = Get-ChildItem -Path $preferred.Directory.FullName, $preferred.Directory.Parent.FullName -Filter "mmproj*.gguf" -File -ErrorAction SilentlyContinue | Select-Object -First 1
            if ($mmGuess) { $mmprojPath = $mmGuess.FullName }
        }
    }
}

if ($ContextSize -le 0) { $ContextSize = 65536 }
if ($NCpuMoe -lt 0) { $NCpuMoe = 27 }
if ($Threads -le 0) { $Threads = 6 }
$useMtp = $EnableMtp.IsPresent -or $mtpFromProfile

if (-not (Test-Path $llamaExe)) { throw "No existe $llamaExe. Ejecuta scripts/setup_env.ps1 primero." }
if (-not (Test-Path $modelPath)) { throw "No existe $modelPath. Ejecuta scripts/setup_env.ps1 primero." }

# Evitar fallo si ya hay un llama-server respondiendo en ese puerto
$probeHost = if ($BindHost -eq "0.0.0.0") { "127.0.0.1" } else { $BindHost }
try {
    $existing = Invoke-WebRequest -UseBasicParsing -Uri "http://${probeHost}:${Port}/health" -TimeoutSec 2
    if ($existing.StatusCode -eq 200) {
        Write-Host "llama-server ya esta activo y saludable en http://${probeHost}:${Port}. No se inicia una segunda instancia."
        exit 0
    }
} catch {}

$effectiveHost = if ($AllowLan) { "0.0.0.0" } else { $BindHost }
$lanApiKey = ""
if ($AllowLan) {
    $repoRoot = Split-Path -Parent $PSScriptRoot
    $cfgDir = Join-Path $repoRoot "config"
    $keyFile = Join-Path $cfgDir "basalt_api_key.txt"
    if (-not (Test-Path $cfgDir)) { New-Item -ItemType Directory -Path $cfgDir -Force | Out-Null }
    if (-not (Test-Path $keyFile)) {
        $bytes = New-Object byte[] 24
        [System.Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
        $genKey = "gq4_" + ([Convert]::ToBase64String($bytes) -replace '[+/=]', '')
        [System.IO.File]::WriteAllText($keyFile, $genKey, [System.Text.Encoding]::ASCII)
    }
    $lanApiKey = (Get-Content $keyFile -Raw).Trim()
}

$argsList = @(
    "-m", $modelPath,
    "-c", "$ContextSize",
    "-np", "1",
    "-ngl", "99",
    "--threads", "$Threads",
    "--load-mode", $loadMode,
    "--flash-attn", "on",
    "--jinja",
    "--reasoning-format", "deepseek",
    "--no-webui",
    "--metrics",
    "--host", $effectiveHost,
    "--port", "$Port"
)

if ($lanApiKey) {
    $argsList += @("--api-key", $lanApiKey)
}

if ($loadMode -eq "mmap") {
    $argsList += @("--lazy-mode", "on")
}

if ($DisableVision.IsPresent) { $mmprojPath = "" }
if ($mmprojPath -and (Test-Path $mmprojPath)) {
    $argsList += @("--mmproj", $mmprojPath, "--image-min-tokens", "1024")
} else {
    $argsList += @("--cache-reuse", "256")
}

if ($NCpuMoe -gt 0) {
    $argsList += @("--n-cpu-moe", "$NCpuMoe", "-ot", "per_layer_token_embd=CPU")
}

if (-not $DisableKvQuant) {
    $argsList += @("-ctk", $cacheTypeK, "-ctv", $cacheTypeV)
}

if ($useMtp) {
    $argsList += @("--spec-type", $specType, "--spec-draft-n-max", "$specDraftNMax")
    if ($draftModelPath -and (Test-Path $draftModelPath)) {
        $argsList += @("-md", $draftModelPath, "-ngld", "99")
    }
}

$lanTag = if ($AllowLan) { ", LAN=ON (API Key)" } else { "" }
Write-Host "Iniciando llama-server en http://${effectiveHost}:${Port} (model=$(Split-Path -Leaf $modelPath), ctx=$ContextSize, n-cpu-moe=$NCpuMoe, load=$loadMode, threads=$Threads, kv=$(if($DisableKvQuant.IsPresent){'f16'}else{"$cacheTypeK/$cacheTypeV"}), mtp=$useMtp$lanTag)..."
& $llamaExe @argsList
