<#
.SYNOPSIS
Arranca Basalt (motor nativo optimizado para NVIDIA Blackwell / RTX 50) para GraviQwen 4 Local.
#>
param(
    [string]$BasaltDir = "",
    [string]$ModelPath = "",
    [ValidateSet("", "qwen4", "muse", "mistral")]
    [string]$Pack = "",
    [string]$ListenHost = "127.0.0.1",
    [int]$Port = 8080,
    [int]$MaxContext = 131072,
    [string]$KvFormat = "int8",
    [string]$PleIo = "ram",
    [int]$ConversationCacheMiB = 2048,
    [int]$VramReserveMiB = 0,
    [int]$PoolWorkers = 0,
    [int]$MaxRunning = 1,
    [int]$IdleUnloadSeconds = 0,
    [string]$ApiKeyFile = "",
    [switch]$AllowLan,
    [switch]$NoExpertProfileSave,
    [switch]$NoVision,
    [switch]$NoSpec
)

$ErrorActionPreference = "Stop"

function Sort-BasaltVersionDirs($Dirs) {
    return $Dirs | Sort-Object -Property @(
        @{ Expression = {
            if ($_.Name -match 'v?(\d+)\.(\d+)\.(\d+)') {
                [version]::new([int]$Matches[1], [int]$Matches[2], [int]$Matches[3])
            } else {
                [version]::new(0, 0, 0)
            }
        }; Descending = $true },
        @{ Expression = { $_.Name }; Descending = $true }
    )
}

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
        $subs = Sort-BasaltVersionDirs (Get-ChildItem "C:\basalt" -Directory -ErrorAction SilentlyContinue)
        foreach ($d in $subs) {
            if (Test-Path (Join-Path $d.FullName "bin\basalt.exe")) { $candidates += $d.FullName }
        }
    }
    $repoTools = Join-Path (Split-Path -Parent $PSScriptRoot) "tools\basalt"
    if (Test-Path $repoTools) {
        if (Test-Path (Join-Path $repoTools "bin\basalt.exe")) { $candidates += $repoTools }
        $subs = Sort-BasaltVersionDirs (Get-ChildItem $repoTools -Directory -ErrorAction SilentlyContinue)
        foreach ($d in $subs) {
            if (Test-Path (Join-Path $d.FullName "bin\basalt.exe")) { $candidates += $d.FullName }
        }
    }
    if ($candidates.Count -gt 0) { return $candidates[0] }
    return ""
}

function Resolve-BasaltModel([string]$Explicit, [string]$PackHint) {
    if ($Explicit -and (Test-Path $Explicit)) {
        return (Resolve-Path $Explicit).Path
    }
    if ($env:BASALT_MODEL_PATH -and (Test-Path $env:BASALT_MODEL_PATH) -and (-not $PackHint)) {
        return (Resolve-Path $env:BASALT_MODEL_PATH).Path
    }
    $modelsRoot = if ($env:QWEN4_MODELS_DIR) { $env:QWEN4_MODELS_DIR } else { "C:\models" }
    if ($PackHint -eq "muse") {
        $musePreferred = @(
            (Join-Path $modelsRoot "basalt\Muse-Glimmer-1.5-30B-STQ-3.00bpw-Attn3.50.basalt"),
            (Join-Path $modelsRoot "Muse-Glimmer-1.5-30B-STQ-3.00bpw-Attn3.50.basalt")
        )
        foreach ($p in $musePreferred) {
            if ((Test-Path $p) -and (Get-Item $p).Length -gt 0) { return (Resolve-Path $p).Path }
        }
        foreach ($dir in @((Join-Path $modelsRoot "basalt"), $modelsRoot) | Where-Object { Test-Path $_ }) {
            $found = Get-ChildItem $dir -Filter "*Muse*STQ*.basalt" -File -ErrorAction SilentlyContinue |
                Where-Object { $_.Length -gt 0 } |
                Sort-Object Length -Descending |
                Select-Object -First 1
            if ($found) { return $found.FullName }
        }
        return ""
    }
    if ($PackHint -eq "mistral") {
        $mistralPreferred = @(
            (Join-Path $modelsRoot "basalt\Mistral-5-Nano-Preview-MXFP4.basalt"),
            (Join-Path $modelsRoot "Mistral-5-Nano-Preview-MXFP4.basalt")
        )
        foreach ($p in $mistralPreferred) {
            if ((Test-Path $p) -and (Get-Item $p).Length -gt 0) { return (Resolve-Path $p).Path }
        }
        foreach ($dir in @((Join-Path $modelsRoot "basalt"), $modelsRoot) | Where-Object { Test-Path $_ }) {
            $found = Get-ChildItem $dir -Filter "*Mistral*5*Nano*.basalt" -File -ErrorAction SilentlyContinue |
                Where-Object { $_.Length -gt 0 } |
                Sort-Object Length -Descending |
                Select-Object -First 1
            if ($found) { return $found.FullName }
        }
        return ""
    }
    $preferred = @(
        (Join-Path $modelsRoot "basalt\Qwen4-35B-A3B-NVFP4.basalt"),
        (Join-Path $modelsRoot "Qwen4-35B-A3B-NVFP4.basalt")
    )
    foreach ($p in $preferred) {
        if ((Test-Path $p) -and (Get-Item $p).Length -gt 0) { return (Resolve-Path $p).Path }
    }
    $searchDirs = @((Join-Path $modelsRoot "basalt"), $modelsRoot) | Where-Object { Test-Path $_ }
    foreach ($dir in $searchDirs) {
        $found = Get-ChildItem $dir -Filter "*.basalt" -File -ErrorAction SilentlyContinue |
            Where-Object { $_.Length -gt 0 } |
            Sort-Object Length -Descending |
            Select-Object -First 1
        if ($found) { return $found.FullName }
    }
    return ""
}

$resolvedDir = Resolve-BasaltDir $BasaltDir
if (-not $resolvedDir) {
    throw "No se encontro basalt.exe (busca en C:\basalt\basalt-*-windows-x64 o define BASALT_DIR). Descargalo desde https://github.com/jesdga95/basalt/releases"
}

$resolvedModel = Resolve-BasaltModel $ModelPath $Pack
if (-not $resolvedModel) {
    throw "No se encontro ningun pack .basalt valido (Pack='$Pack') en C:\models\basalt."
}

$exe = Join-Path $resolvedDir "bin\basalt.exe"
$binDir = Join-Path $resolvedDir "bin"

# 1) Asegurar cublas64_13.dll / cublasLt64_13.dll disponibles en PATH si el release no los trae en bin\
if (-not (Test-Path (Join-Path $binDir "cublasLt64_13.dll"))) {
    $cudaCandidates = @(
        "C:\tools\llama.cpp"
    )
    $cudaToolkits = Get-ChildItem "C:\Program Files\NVIDIA GPU Computing Toolkit\CUDA" -Directory -ErrorAction SilentlyContinue | Sort-Object Name -Descending
    foreach ($tk in $cudaToolkits) {
        $cudaCandidates += (Join-Path $tk.FullName "bin\x64")
        $cudaCandidates += (Join-Path $tk.FullName "bin")
    }
    if (Test-Path "C:\basalt") {
        $siblingBasalts = Get-ChildItem "C:\basalt" -Directory -ErrorAction SilentlyContinue | Sort-Object Name -Descending
        foreach ($sb in $siblingBasalts) {
            if ($sb.FullName -ne $resolvedDir) {
                $cudaCandidates += (Join-Path $sb.FullName "bin")
            }
        }
    }
    foreach ($cand in $cudaCandidates) {
        if ((Test-Path (Join-Path $cand "cublasLt64_13.dll")) -and (Test-Path (Join-Path $cand "cublas64_13.dll"))) {
            $env:PATH = "$cand;$env:PATH"
            Write-Host "  cuBLAS 13  : reutilizando DLLs desde $cand" -ForegroundColor DarkGray
            break
        }
    }
}

# 2) Asegurar entorno Python .venv de Basalt (uv sync) para evitar conflictos con Python del sistema
$basaltPyproject = Join-Path $resolvedDir "pyproject.toml"
$basaltVenvScripts = Join-Path $resolvedDir ".venv\Scripts"
$basaltVenvPython = Join-Path $basaltVenvScripts "python.exe"
if ((Test-Path $basaltPyproject) -and -not (Test-Path $basaltVenvPython)) {
    $uvCmd = Get-Command uv -ErrorAction SilentlyContinue
    if ($uvCmd) {
        Write-Host "Aprovisionando entorno Python (.venv) de Basalt con uv sync..." -ForegroundColor Yellow
        & $uvCmd.Source sync --directory $resolvedDir
        if ($LASTEXITCODE -ne 0) {
            throw "Fallo 'uv sync' dentro de $resolvedDir (codigo $LASTEXITCODE)."
        }
    }
}
if (Test-Path $basaltVenvPython) {
    $env:VIRTUAL_ENV = (Join-Path $resolvedDir ".venv")
    $env:PATH = "$basaltVenvScripts;$env:PATH"
}
$modelName = [System.IO.Path]::GetFileName($resolvedModel)
$modelStem = [System.IO.Path]::GetFileNameWithoutExtension($resolvedModel)
$repoRoot = Split-Path -Parent $PSScriptRoot
$profilesDir = Join-Path $repoRoot "data\basalt_profiles"
$safeStem = $modelStem -replace "[^a-zA-Z0-9._-]", "_"
$profileFile = Join-Path $profilesDir "$safeStem.prof"

$isDenseMuse = ($modelName -match "muse[-_]?glimmer")
$isMistral5 = ($modelName -match "mistral[-_]?5|nemochonk")
$effectiveHost = $ListenHost
$effectiveApiKeyFile = $ApiKeyFile
$effectiveMaxRunning = $MaxRunning
$configDir = Join-Path $repoRoot "config"
$defaultKeyFile = Join-Path $configDir "basalt_api_key.txt"

if ($AllowLan) {
    $effectiveHost = "0.0.0.0"
    # En modelos densos 30B (Muse) y MoE 95B (Mistral 5) sobre 16 GB VRAM, mantener 1 slot + ConvCache
    # preserva VRAM para contexto/cache de expertos y atiende clientes LAN en cola sin OOM.
    if (-not $isDenseMuse -and -not $isMistral5 -and $effectiveMaxRunning -lt 2) { $effectiveMaxRunning = 2 }
    if (-not $effectiveApiKeyFile) {
        if (-not (Test-Path $configDir)) { New-Item -ItemType Directory -Path $configDir -Force | Out-Null }
        if (-not (Test-Path $defaultKeyFile)) {
            $bytes = New-Object byte[] 24
            [System.Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
            $genKey = "gq4_" + ([Convert]::ToBase64String($bytes) -replace '[+/=]', '')
            [System.IO.File]::WriteAllText($defaultKeyFile, $genKey, [System.Text.Encoding]::ASCII)
        }
        $effectiveApiKeyFile = $defaultKeyFile
    }
}

# Vision ON por defecto en todos los packs Basalt (pasa -NoVision o pulsa V en el panel
# para liberar ~200+ MiB de VRAM y subir Muse STQ de 16K-24K a 48K-64K cuando no uses imagenes).
$effNoVision = [bool]$NoVision
$effNoSpec = [bool]$NoSpec
$effMaxContext = $MaxContext
$effVramReserve = $VramReserveMiB
$effKvFormat = $KvFormat

$effResidentBudgetGiB = 0
if ($isMistral5) {
    # Mistral 5 Nano (95B-A7B MXFP4): solo soporta --kv fp8 (nativo KLD 0.006) o int8 (mismo tamano 6.4 KB/tok).
    # Por defecto 64K para maximizar cache de expertos en 16 GB VRAM (64K cuesta ~400 MiB; 128K ~820 MiB).
    if (-not $PSBoundParameters.ContainsKey("KvFormat") -or $effKvFormat -notin @("fp8", "int8")) {
        $effKvFormat = "fp8"
    }
    if (-not $PSBoundParameters.ContainsKey("MaxContext")) {
        $effMaxContext = 65536
    }
    if ($ConversationCacheMiB -eq 2048 -and -not $PSBoundParameters.ContainsKey("ConversationCacheMiB")) {
        # En 64 GB RAM con pack de 55 GiB, limitar ConvCache a 1024 MiB deja mas RAM pinned para expertos.
        $ConversationCacheMiB = 1024
    }
    # Auto-presupuesto seguro de RAM residente para evitar "ERR RAM low (< 2048 MiB guard)" en Windows 11:
    # token_embd (~1.5 GiB) + tablas de pagina + checkpoint pool (~302 MiB) + ConvCache (1 GiB) + SO/apps
    # consumen ~6-9 GiB extra; reservar 11.5 GiB (V:OFF) / 14.6 GiB (V:ON) deja ~5-6 GiB libres en reposo
    # y mantiene activo el checkpoint pool sin disparar el guardia de 2048 MiB.
    try {
        $osInfo = Get-CimInstance Win32_OperatingSystem -ErrorAction Stop
        $freeRamGiB = $osInfo.FreePhysicalMemory / 1MB
        $ramGuardGiB = if ($effNoVision) { 11.5 } else { 14.6 }
        $effResidentBudgetGiB = [int][Math]::Floor($freeRamGiB - $ramGuardGiB)
        if ($effResidentBudgetGiB -lt 28) { $effResidentBudgetGiB = 28 }
        if ($effResidentBudgetGiB -gt 40) { $effResidentBudgetGiB = 40 }
    } catch {
        $effResidentBudgetGiB = if ($effNoVision) { 36 } else { 33 }
    }
}

if ($isDenseMuse) {
    $freeVramMiB = 0
    # Si Basalt acaba de reiniciarse (tecla V/D/E/R), esperar brevemente a que WDDM termine de liberar VRAM
    for ($vAttempt = 0; $vAttempt -lt 10; $vAttempt++) {
        try {
            $rawFree = & nvidia-smi --query-gpu=memory.free --format=csv,noheader,nounits 2>$null
            if ($LASTEXITCODE -eq 0 -and $rawFree) {
                [void][int]::TryParse(($rawFree | Select-Object -First 1).ToString().Trim(), [ref]$freeVramMiB)
            }
        } catch {}
        if ($freeVramMiB -gt 13500) { break }
        Start-Sleep -Milliseconds 400
    }

    if ($effVramReserve -le 0) {
        # Basalt aplica una comprobacion conservadora en planificacion (~700+ MiB libres reales tras cargar)
        $effVramReserve = 64
    }

    if (-not $PSBoundParameters.ContainsKey("MaxContext")) {
        if ($freeVramMiB -gt 13500) {
            # Formula calibrada contra engine.log real de RTX 5070 Ti 16 GB (Windows 11 WDDM + iGPU offload):
            # - Con DFlash 2 (spec=16): FreeVRAM=14,757 MiB -> Basalt vio 1,765 MiB libres (overhead ~12,992 MiB; pre-iGPU ~13,121 MiB).
            # - Sin DFlash 2 (spec=0): ahorra 1.74 GiB (1,782 MiB) del drafter -> overhead ~11,220 MiB -> hasta 256K-512K.
            # - Base fija de planificacion: int8 ~1,050/1,245 MiB (V:OFF/ON); nvfp4 parcheado (anillos SWA I8 en
            #   C:\basalt\src\include\basalt\models\museglimmer\kernels.hpp:58, $kvRingExtra=0) ~1,023/1,218 MiB.
            # - KV int8: 55.2 MiB por 8K (~6.9 KiB/tok). KV nvfp4 (I8 SWA): 29.6 MiB por 8K (~3.7 KiB/tok).
            # - Verificado en vivo (2026-12-21): 131,072 + D:ON + V:ON + nvfp4 cargo en 6.7 s (1,081 MiB libres reales).
            $isNvfp4Kv = ($KvFormat -eq "nvfp4")
            $kvPer8k = if ($isNvfp4Kv) { 29.6 } elseif ($KvFormat -eq "fp8") { 53.0 } elseif ($KvFormat -eq "fp16") { 104.0 } else { 55.2 }
            $kvRingExtra = 0
            $baseOverhead = if ($effNoSpec) { 11220 } else { if ($isNvfp4Kv) { 13000 } else { 13080 } }
            $availForConv = $freeVramMiB - $baseOverhead
            $extraSlotsMiB = [Math]::Max(0, $effectiveMaxRunning - 1) * 235
            $tiers = if ($effNoSpec) {
                if ($isNvfp4Kv) {
                    @(524288, 393216, 262144, 196608, 163840, 131072, 98304, 65536, 49152, 32768, 24576, 16384)
                } else {
                    @(262144, 196608, 131072, 98304, 65536, 49152, 32768, 24576, 16384)
                }
            } else {
                if ($isNvfp4Kv) {
                    @(262144, 196608, 163840, 131072, 98304, 65536, 49152, 32768, 24576, 16384)
                } else {
                    @(131072, 98304, 65536, 49152, 32768, 24576, 16384)
                }
            }
            $picked = 0
            $fixedBase = if ($isNvfp4Kv) {
                if ($effNoVision) { 1023 } else { 1218 }
            } else {
                if ($effNoVision) { 1050 } else { 1245 }
            }
            $fixedBase += $kvRingExtra + $extraSlotsMiB
            foreach ($t in $tiers) {
                $need = $fixedBase + [int][Math]::Ceiling(($t / 8192.0) * $kvPer8k) + $effVramReserve
                if ($need -le $availForConv) {
                    $picked = $t
                    break
                }
            }
            if ($picked -eq 0 -and -not $effNoVision) {
                # Si el escritorio/navegador ocupa >1.7 GiB VRAM, desactivar vision libera ~195 MiB y evita que Basalt falle al cargar
                Write-Host "  Aviso VRAM : $freeVramMiB MiB libres en Windows (Muse+Vision requiere ~14,550 MiB con DFlash 2). Auto-desactivando vision." -ForegroundColor Yellow
                Write-Host "               Tip: pulsa D para apagar DFlash 2 (128K-262K + Vision ON), o pulsa K para KV nvfp4." -ForegroundColor DarkYellow
                $effNoVision = $true
                $fixedBase = if ($isNvfp4Kv) { 1023 } else { 1050 }
                $fixedBase += $kvRingExtra + $extraSlotsMiB
                foreach ($t in $tiers) {
                    $need = $fixedBase + [int][Math]::Ceiling(($t / 8192.0) * $kvPer8k) + $effVramReserve
                    if ($need -le $availForConv) {
                        $picked = $t
                        break
                    }
                }
            }
            $effMaxContext = if ($picked -gt 0) { $picked } else { 16384 }
        } else {
            $effMaxContext = if ($effNoSpec) { 131072 } elseif ($effNoVision) { 49152 } else { 24576 }
        }
    }
}

$argsList = @(
    "serve",
    $resolvedModel,
    "--host", $effectiveHost,
    "--port", "$Port",
    "--max-context", "$effMaxContext",
    "--kv", $effKvFormat,
    "--health-loading", "503"
)

if ($isDenseMuse) {
    $argsList += @("--spec", $(if ($effNoSpec) { "0" } else { "16" }))
} elseif ($isMistral5) {
    # MTP nativo de Mistral 5 Nano: --spec 4 (anchor + 3 drafts, default optimo; --spec 0 hunde struct -52%).
    $argsList += @("--spec", $(if ($effNoSpec) { "0" } else { "4" }))
    if ($effResidentBudgetGiB -gt 0) {
        $argsList += @("--resident-budget-gib", "$effResidentBudgetGiB")
    }
} else {
    $argsList += @("--ple-io", $PleIo)
    if ($effNoSpec) {
        $argsList += @("--spec", "0")
    }
}

if ($effectiveMaxRunning -gt 1) {
    $argsList += @("--max-running", "$effectiveMaxRunning")
}

if ($effectiveApiKeyFile -and (Test-Path $effectiveApiKeyFile)) {
    $argsList += @("--api-key-file", (Resolve-Path $effectiveApiKeyFile).Path)
    $argsList += @("--cors-origin", "*")
} elseif ($env:BASALT_API_KEY) {
    $argsList += @("--api-key", $env:BASALT_API_KEY)
    $argsList += @("--cors-origin", "*")
}

if (-not $effNoVision) {
    $argsList += @("--vision", "dynamic")
}

# Persistir perfil de expertos aprendido solo en modelos MoE que lo soportan (Qwen4 / DeepSeek; no Muse ni Mistral 5)
$profileTag = if ($isDenseMuse) { "dense" } elseif ($isMistral5) { "none" } else { "default" }
if (-not $NoExpertProfileSave -and -not $isDenseMuse -and -not $isMistral5) {
    if (-not (Test-Path $profilesDir)) {
        New-Item -ItemType Directory -Path $profilesDir -Force | Out-Null
    }
    if (Test-Path $profileFile) {
        $argsList += @("--expert-profile", $profileFile)
        $profileTag = "learned"
    } else {
        $profileTag = "learning"
    }
    $argsList += @("--expert-profile-save", $profileFile, "--expert-profile-save-every", "5")
}

# Cache de conversaciones en RAM para conservar KV al cambiar de pestana o lanzar subagentes
if ($ConversationCacheMiB -gt 0) {
    $argsList += @("--conversation-cache-mib", "$ConversationCacheMiB")
}

if ($effVramReserve -gt 0) {
    $argsList += @("--vram-reserve-mib", "$effVramReserve")
}

$effPoolWorkers = $PoolWorkers
if (-not $isDenseMuse -and $effPoolWorkers -le 0 -and ($env:PROCESSOR_IDENTIFIER -match "AMD") -and [Environment]::ProcessorCount -eq 12) {
    # Calibrado A/B con basalt-bench en Ryzen 5 9600X (6C/12T): 10 workers SMT sube conv +8.3% a +15.8% sin perder struct
    $effPoolWorkers = 10
}
if ($effPoolWorkers -gt 0) {
    $argsList += @("--pool-workers", "$effPoolWorkers")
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

Write-Host "Iniciando Basalt en http://${effectiveHost}:${Port}..." -ForegroundColor Cyan
Write-Host "  Motor      : Basalt ($resolvedDir)"
Write-Host "  Modelo     : $modelName"
$idleTag = if ($effIdleUnload -gt 0) { " | IdleUnload=${effIdleUnload}s" } else { "" }
$cacheTag = if ($ConversationCacheMiB -gt 0) { " | ConvCache=${ConversationCacheMiB}MiB" } else { "" }
$resTag = if ($effVramReserve -gt 0) { " | VramRes=${effVramReserve}MiB" } else { "" }
$poolTag = if ($effPoolWorkers -gt 0) { " | Pool=$effPoolWorkers" } else { "" }
$slotsTag = if ($effectiveMaxRunning -gt 1) { " | Slots=$effectiveMaxRunning" } else { "" }
$pleTag = if ($isDenseMuse) {
    if ($effNoSpec) { " | Spec=0 (no drafter)" } else { " | Spec=16" }
} elseif ($isMistral5) {
    $specStr = if ($effNoSpec) { " | Spec=0 (no MTP)" } else { " | Spec=4 (MTP)" }
    $budStr = if ($effResidentBudgetGiB -gt 0) { " | RamBudget=${effResidentBudgetGiB}GiB" } else { "" }
    "$specStr$budStr"
} else {
    if ($effNoSpec) { " | PLE=$PleIo | Spec=0" } else { " | PLE=$PleIo" }
}
$vramTag = if ($isDenseMuse -and $freeVramMiB -gt 0) { " | FreeVRAM=${freeVramMiB}MiB" } else { "" }
Write-Host "  Contexto   : $effMaxContext (elastico) | KV=$effKvFormat$pleTag | Profile=$profileTag$cacheTag$resTag$poolTag$slotsTag$vramTag | Vision=$(if ($effNoVision) { 'off' } else { 'dynamic' })$idleTag"
if ($AllowLan) {
    $lanIps = @(Get-NetIPAddress -AddressFamily IPv4 -ErrorAction SilentlyContinue | Where-Object {
        $_.IPAddress -notlike "127.*" -and $_.IPAddress -notlike "169.254.*" -and $_.PrefixOrigin -ne "WellKnown"
    } | Select-Object -ExpandProperty IPAddress -Unique)
    Write-Host ""
    Write-Host "  [MODO SERVIDOR LAN / TAILSCALE ACTIVO]" -ForegroundColor Green
    if ($lanIps.Count -gt 0) {
        foreach ($ip in $lanIps) {
            Write-Host "    URL remota : http://${ip}:${Port}" -ForegroundColor Yellow
        }
    }
    if ($effectiveApiKeyFile -and (Test-Path $effectiveApiKeyFile)) {
        $keyVal = (Get-Content $effectiveApiKeyFile -Raw).Trim()
        Write-Host "    API Key    : $keyVal" -ForegroundColor Yellow
        Write-Host "    Archivo    : $effectiveApiKeyFile (ignorado por Git)" -ForegroundColor DarkGray
    }
    Write-Host "    Firewall   : si otro equipo no conecta, ejecuta como Admin:" -ForegroundColor DarkGray
    Write-Host "      New-NetFirewallRule -DisplayName 'Basalt LLM $Port' -Direction Inbound -Protocol TCP -LocalPort $Port -Action Allow" -ForegroundColor DarkGray
    Write-Host ""
}

Push-Location $resolvedDir
try {
    & $exe @argsList
} finally {
    Pop-Location
}
