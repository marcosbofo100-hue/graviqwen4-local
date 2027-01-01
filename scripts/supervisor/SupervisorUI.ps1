# Interfaz de consola del supervisor de GraviQwen 4 Local.
#
# Muestra los 4 servicios (LLM [Basalt o llama-server], backend FastAPI, frontend Vite,
# broker de recursos) en una sola ventana con pestanas conmutables, logs en vivo y teclas de control:
#
#   1/2/3/4 -> cambiar de pestana (servicio)
#   E      -> alternar modelo/motor (Qwen 4 <-> Muse 1.5 <-> Mistral 5 <-> Modo compatible)
#   V      -> activar/desactivar imagenes (vision) al vuelo en ~5s
#   D      -> activar/desactivar drafter (DFlash 2 / MTP) al vuelo
#   K      -> alternar cache KV en Basalt (int8<->nvfp4 en Qwen/Muse; fp8<->int8 en Mistral 5)
#   F      -> activar/desactivar adaptador LoRA en Basalt (ej. Hermes-Agent-LoRA en Muse)
#   L      -> alternar modo red: Solo esta PC <-> Compartir en red local (LAN)
#   R      -> reiniciar el servicio de la pestana activa
#   S      -> parar el servicio de la pestana activa
#   I      -> iniciar el servicio de la pestana activa
#   A      -> iniciar/parar TODOS los servicios
#   H      -> abrir la URL del frontend en el navegador
#   Q      -> salir (para todos los servicios y cierra)
#
# Uso:  powershell -ExecutionPolicy Bypass -File scripts\supervisor\SupervisorUI.ps1 [-Engine basalt|basalt-muse|basalt-mistral|llama|remote] [-AllowLan] [-NoVision] [-NoSpec] [-KvFormat int8|nvfp4|fp8] [-UseLora] [-Reconfigure]
#       (o directamente desde Lanzar_Qwen4_Local.bat)

param(
    [switch]$NoAutoStart,   # No arrancar servicios automaticamente al abrir
    [ValidateSet("", "basalt", "basalt-muse", "basalt-mistral", "basalt-custom", "llama", "remote")]
    [string]$Engine = "",   # Preseleccionar motor sin mostrar el menu inicial
    [switch]$AllowLan,      # Exponer LLM en 0.0.0.0:8080 con API Key para clientes remotos
    [switch]$NoVision,      # Arrancar sin soporte de imagenes (mas memoria de conversacion / RAM)
    [switch]$NoSpec,        # Arrancar Basalt sin drafter (--spec 0: libera 1.74 GiB en Muse)
    [ValidateSet("", "int8", "nvfp4", "fp8")]
    [string]$KvFormat = "", # Formato de KV cache explicito (vacio = optimo por modelo)
    [switch]$UseLora,       # Activar adaptador LoRA compatible (ej. Hermes-Agent-LoRA en Muse)
    [switch]$Reconfigure    # Reconfigurar URL/API Key cuando se elige modo cliente remoto
)

$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

# Desactivar QuickEdit en la consola para que un clic accidental en Windows Terminal / conhost NO congele el refresco.
try {
    Add-Type -TypeDefinition @"
using System;
using System.Runtime.InteropServices;
public static class WinConsoleMode {
    [DllImport("kernel32.dll", SetLastError = true)]
    public static extern IntPtr GetStdHandle(int nStdHandle);
    [DllImport("kernel32.dll", SetLastError = true)]
    public static extern bool GetConsoleMode(IntPtr hConsoleHandle, out uint lpMode);
    [DllImport("kernel32.dll", SetLastError = true)]
    public static extern bool SetConsoleMode(IntPtr hConsoleHandle, uint dwMode);
    public static void DisableQuickEdit() {
        IntPtr h = GetStdHandle(-10);
        uint mode;
        if (GetConsoleMode(h, out mode)) {
            mode &= ~0x0040u; // ENABLE_QUICK_EDIT_MODE
            mode |= 0x0080u;  // ENABLE_EXTENDED_FLAGS
            SetConsoleMode(h, mode);
        }
    }
}
"@ -ErrorAction SilentlyContinue
    [WinConsoleMode]::DisableQuickEdit()
} catch {}

. (Join-Path $PSScriptRoot "ServiceRunner.ps1")

$root = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$scriptsDir = Join-Path $root "scripts"

# ---------------------------------------------------------------------------
# Deteccion de GPU Blackwell (RTX 50) y selector inicial de motor LLM
# ---------------------------------------------------------------------------
function Get-LocalGpuSummary {
    $info = [PSCustomObject]@{
        Name        = "No detectada"
        ComputeCap  = 0.0
        VramMiB     = 0
        IsBlackwell = $false
    }
    try {
        $raw = & nvidia-smi --query-gpu=name,compute_cap,memory.total --format=csv,noheader,nounits 2>$null
        if ($LASTEXITCODE -eq 0 -and $raw) {
            $first = ($raw | Select-Object -First 1).ToString().Trim()
            $parts = $first -split ","
            if ($parts.Count -ge 2) {
                $info.Name = $parts[0].Trim()
                $ccVal = 0.0
                [void][double]::TryParse($parts[1].Trim(), [System.Globalization.NumberStyles]::Float, [System.Globalization.CultureInfo]::InvariantCulture, [ref]$ccVal)
                $info.ComputeCap = $ccVal
                if ($parts.Count -ge 3) {
                    $vramVal = 0
                    [void][int]::TryParse($parts[2].Trim(), [ref]$vramVal)
                    $info.VramMiB = $vramVal
                }
                if ($ccVal -ge 12.0 -or $info.Name -match "RTX\s*50\d{2}|Blackwell|GB10") {
                    $info.IsBlackwell = $true
                }
            }
        }
    } catch {}
    return $info
}

function Get-BasaltPackFile([string]$Pattern) {
    $modelsRoot = if ($env:QWEN4_MODELS_DIR) { $env:QWEN4_MODELS_DIR } else { "C:\models" }
    foreach ($dir in @((Join-Path $modelsRoot "basalt"), $modelsRoot)) {
        if (Test-Path $dir) {
            $pack = Get-ChildItem $dir -Filter $Pattern -File -ErrorAction SilentlyContinue |
                Where-Object { $_.Length -gt 0 } |
                Sort-Object Length -Descending |
                Select-Object -First 1
            if ($pack) { return $pack }
        }
    }
    return $null
}

function Get-BasaltAdapterFile([string]$Eng) {
    $modelsRoot = if ($env:QWEN4_MODELS_DIR) { $env:QWEN4_MODELS_DIR } else { "C:\models" }
    $adaptersDir = Join-Path $modelsRoot "basalt\adapters"
    if (-not (Test-Path $adaptersDir)) {
        return $null
    }
    $patterns = @()
    if ($Eng -eq "basalt-muse") {
        $patterns = @("*Muse*Hermes*LoRA*.gguf", "*Muse*LoRA*.gguf", "*Muse*.gguf")
    } elseif ($Eng -eq "basalt") {
        $patterns = @("*Qwen4*LoRA*.gguf", "*Qwen4*.gguf")
    } elseif ($Eng -eq "basalt-mistral") {
        $patterns = @("*Mistral*5*LoRA*.gguf", "*Mistral*5*.gguf")
    } elseif ($Eng -eq "basalt-custom" -and $script:customBasaltPath) {
        $cName = [System.IO.Path]::GetFileName($script:customBasaltPath)
        if ($cName -match "muse[-_]?glimmer") {
            $patterns = @("*Muse*Hermes*LoRA*.gguf", "*Muse*LoRA*.gguf", "*Muse*.gguf")
        }
    }
    foreach ($pat in $patterns) {
        $found = Get-ChildItem $adaptersDir -Filter $pat -File -ErrorAction SilentlyContinue |
            Where-Object { $_.Length -gt 0 } |
            Sort-Object LastWriteTime -Descending |
            Select-Object -First 1
        if ($found) { return $found }
    }
    return $null
}

function Test-BasaltReady {
    $hasExe = $false
    $exeCandidates = @()
    if ($env:BASALT_DIR) { $exeCandidates += (Join-Path $env:BASALT_DIR "bin\basalt.exe") }
    if (Test-Path "C:\basalt") {
        $exeCandidates += "C:\basalt\bin\basalt.exe"
        foreach ($d in (Get-ChildItem "C:\basalt" -Directory -ErrorAction SilentlyContinue)) {
            $exeCandidates += (Join-Path $d.FullName "bin\basalt.exe")
        }
    }
    foreach ($c in $exeCandidates) {
        if (Test-Path $c) { $hasExe = $true; break }
    }

    $qwenPack = Get-BasaltPackFile "*Qwen4*.basalt"
    $hasQwen = ($null -ne $qwenPack)
    $anyPack = if ($hasQwen) { $qwenPack } else { Get-BasaltPackFile "*.basalt" }
    return [PSCustomObject]@{
        Ready    = ($hasExe -and $hasQwen)
        HasExe   = $hasExe
        HasPack  = $hasQwen
        HasAny   = ($null -ne $anyPack)
        PackFile = $qwenPack
    }
}

function Test-BasaltMuseReady {
    $b = Test-BasaltReady
    $pack = Get-BasaltPackFile "*Muse*3.50bpw*STQDrafter*.basalt"
    if ($null -eq $pack) { $pack = Get-BasaltPackFile "*Muse*3.00bpw*STQDrafter*.basalt" }
    if ($null -eq $pack) { $pack = Get-BasaltPackFile "*Muse*3.00bpw*.basalt" }
    if ($null -eq $pack) { $pack = Get-BasaltPackFile "*Muse*STQ*.basalt" }
    $hasMuseStq = ($null -ne $pack)
    return [PSCustomObject]@{
        Ready    = ($b.HasExe -and $hasMuseStq)
        HasExe   = $b.HasExe
        HasPack  = $hasMuseStq
        PackFile = $pack
    }
}

function Test-BasaltMistralReady {
    $b = Test-BasaltReady
    $pack = Get-BasaltPackFile "*Mistral*5*Nano*.basalt"
    $hasMistral = ($null -ne $pack)
    return [PSCustomObject]@{
        Ready    = ($b.HasExe -and $hasMistral)
        HasExe   = $b.HasExe
        HasPack  = $hasMistral
        PackFile = $pack
    }
}

function Get-LlamaGgufSummary {
    $modelsRoot = if ($env:QWEN4_MODELS_DIR) { $env:QWEN4_MODELS_DIR } else { "C:\models" }
    $totalBytes = [int64]0
    $count = 0
    foreach ($dir in @((Join-Path $modelsRoot "qwen4"), $modelsRoot)) {
        if (Test-Path $dir) {
            $files = Get-ChildItem $dir -Recurse -Depth 2 -Filter "*.gguf" -File -ErrorAction SilentlyContinue |
                Where-Object { $_.Name -notmatch "mmproj" -and $_.Length -gt 0 }
            foreach ($f in $files) {
                $totalBytes += $f.Length
                $count++
            }
            if ($count -gt 0) { break }
        }
    }
    return [PSCustomObject]@{
        Ready   = ($count -gt 0)
        SizeGiB = [Math]::Round($totalBytes / 1GB, 1)
    }
}

function Get-LocalModelCatalog {
    $bQwen = Test-BasaltReady
    $bMuse = Test-BasaltMuseReady
    $bMistral = Test-BasaltMistralReady
    $llamaInfo = Get-LlamaGgufSummary
    $canBasalt = $gpuInfo.IsBlackwell -and $bQwen.HasExe

    $knownPaths = @{}
    foreach ($pf in @($bMuse.PackFile, $bQwen.PackFile, $bMistral.PackFile)) {
        if ($pf) { $knownPaths[$pf.FullName.ToLowerInvariant()] = $true }
    }

    $items = New-Object System.Collections.ArrayList

    # 3 modelos destacados en portada (Basalt predeterminado; Muse Glimmer 1.5 como opcion principal)
    [void]$items.Add([PSCustomObject]@{
        Id        = "basalt-muse"
        Name      = "Muse Glimmer 1.5"
        Engine    = "Basalt"
        EngineTag = "[Basalt]"
        Detail    = "Especialista en codigo | 100% en VRAM (128K INT8 / 256K FP4)"
        SizeGiB   = if ($bMuse.PackFile) { [Math]::Round($bMuse.PackFile.Length / 1GB, 1) } else { 0.0 }
        Ready     = ($canBasalt -and $bMuse.Ready)
        Installed = $bMuse.HasPack
        Featured  = $true
        ModelPath = if ($bMuse.PackFile) { $bMuse.PackFile.FullName } else { "" }
        ShortName = "Muse 1.5"
    })

    [void]$items.Add([PSCustomObject]@{
        Id        = "basalt"
        Name      = "Qwen 4 (35B-A3B)"
        Engine    = "Basalt"
        EngineTag = "[Basalt]"
        Detail    = "Uso general ultra rapido | contexto largo (131K, INT8)"
        SizeGiB   = if ($bQwen.PackFile) { [Math]::Round($bQwen.PackFile.Length / 1GB, 1) } else { 0.0 }
        Ready     = ($canBasalt -and $bQwen.Ready)
        Installed = $bQwen.HasPack
        Featured  = $true
        ModelPath = if ($bQwen.PackFile) { $bQwen.PackFile.FullName } else { "" }
        ShortName = "Qwen 4"
    })

    [void]$items.Add([PSCustomObject]@{
        Id        = "basalt-mistral"
        Name      = "Mistral 5 Nano (95B)"
        Engine    = "Basalt"
        EngineTag = "[Basalt]"
        Detail    = "Razonamiento profundo | mas lento en tok/s (64K, FP8)"
        SizeGiB   = if ($bMistral.PackFile) { [Math]::Round($bMistral.PackFile.Length / 1GB, 1) } else { 0.0 }
        Ready     = ($canBasalt -and $bMistral.Ready)
        Installed = $bMistral.HasPack
        Featured  = $true
        ModelPath = if ($bMistral.PackFile) { $bMistral.PackFile.FullName } else { "" }
        ShortName = "Mistral 5"
    })

    # Deteccion automatica de cualquier pack .basalt adicional en C:\models\basalt o C:\models
    $modelsRoot = if ($env:QWEN4_MODELS_DIR) { $env:QWEN4_MODELS_DIR } else { "C:\models" }
    $seenExtra = @{}
    foreach ($dir in @((Join-Path $modelsRoot "basalt"), $modelsRoot)) {
        if (-not (Test-Path $dir)) { continue }
        $extraPacks = Get-ChildItem $dir -Filter "*.basalt" -File -ErrorAction SilentlyContinue |
            Where-Object { $_.Length -gt 0 } |
            Sort-Object Name
        foreach ($ep in $extraPacks) {
            $key = $ep.FullName.ToLowerInvariant()
            if ($knownPaths.ContainsKey($key) -or $seenExtra.ContainsKey($key)) { continue }
            $seenExtra[$key] = $true
            $stem = [System.IO.Path]::GetFileNameWithoutExtension($ep.Name)
            $short = if ($stem.Length -gt 18) { $stem.Substring(0, 18) } else { $stem }
            $sizeG = [Math]::Round($ep.Length / 1GB, 1)
            [void]$items.Add([PSCustomObject]@{
                Id        = "basalt-custom"
                Name      = $stem
                Engine    = "Basalt"
                EngineTag = "[Basalt]"
                Detail    = ("Pack .basalt detectado automaticamente ({0:N1} GB)" -f $sizeG)
                SizeGiB   = $sizeG
                Ready     = $canBasalt
                Installed = $true
                Featured  = $false
                ModelPath = $ep.FullName
                ShortName = $short
            })
        }
    }

    # Respaldo universal con llama.cpp
    [void]$items.Add([PSCustomObject]@{
        Id        = "llama"
        Name      = "Qwen 4 (GGUF)"
        Engine    = "llama.cpp"
        EngineTag = "[llama.cpp]"
        Detail    = "Modo compatible universal (funciona en cualquier GPU/CPU)"
        SizeGiB   = $llamaInfo.SizeGiB
        Ready     = $true
        Installed = $llamaInfo.Ready
        Featured  = $false
        ModelPath = ""
        ShortName = "Compat."
    })

    return @($items.ToArray())
}

$gpuInfo = Get-LocalGpuSummary
$basaltStatus = Test-BasaltReady
$basaltMuseStatus = Test-BasaltMuseReady
$basaltMistralStatus = Test-BasaltMistralReady
$script:lanEnabled = [bool]$AllowLan
$script:visionEnabled = (-not $NoVision.IsPresent)
$script:specEnabled = (-not $NoSpec.IsPresent)
$script:loraEnabled = [bool]$UseLora
$script:customBasaltPath = ""
$script:customBasaltLabel = ""
# Perfil optimo independiente por modelo (al cambiar con E nunca se mezclan flags ni se pierden optimizaciones)
$script:engineProfiles = @{
    "basalt-muse"    = @{ Vision = (-not $NoVision.IsPresent); Spec = (-not $NoSpec.IsPresent); Kv = if ($KvFormat -in @("int8", "nvfp4")) { $KvFormat } else { "int8" }; Lora = [bool]$UseLora }
    "basalt"         = @{ Vision = (-not $NoVision.IsPresent); Spec = (-not $NoSpec.IsPresent); Kv = if ($KvFormat -in @("int8", "nvfp4", "fp8")) { $KvFormat } else { "int8" }; Lora = $false }
    "basalt-mistral" = @{ Vision = (-not $NoVision.IsPresent); Spec = (-not $NoSpec.IsPresent); Kv = if ($KvFormat -in @("fp8", "int8")) { $KvFormat } else { "fp8" }; Lora = $false }
    "basalt-custom"  = @{ Vision = (-not $NoVision.IsPresent); Spec = (-not $NoSpec.IsPresent); Kv = if ($KvFormat -in @("int8", "nvfp4", "fp8")) { $KvFormat } else { "int8" }; Lora = $false }
    "llama"          = @{ Vision = (-not $NoVision.IsPresent); Spec = $false; Kv = "int8"; Lora = $false }
}
$script:kvFormat = if ($KvFormat -eq "nvfp4") { "nvfp4" } elseif ($KvFormat -eq "fp8") { "fp8" } else { "int8" }

function Apply-EngineProfile([string]$Eng) {
    if ($script:engineProfiles.ContainsKey($Eng)) {
        $p = $script:engineProfiles[$Eng]
        $script:visionEnabled = [bool]$p.Vision
        $script:specEnabled = [bool]$p.Spec
        $script:kvFormat = [string]$p.Kv
        $script:loraEnabled = [bool]$p.Lora
    }
}

function Save-EngineProfile([string]$Eng) {
    if ($script:engineProfiles.ContainsKey($Eng)) {
        $script:engineProfiles[$Eng].Vision = [bool]$script:visionEnabled
        $script:engineProfiles[$Eng].Spec = [bool]$script:specEnabled
        $script:engineProfiles[$Eng].Kv = [string]$script:kvFormat
        $script:engineProfiles[$Eng].Lora = [bool]$script:loraEnabled
    }
}

function Get-CompactSettingsLine {
    $vStr = if ($script:visionEnabled) { "ON" } else { "OFF" }
    $dStr = if ($script:specEnabled) { "ON" } else { "OFF" }
    $kStr = if ($script:kvFormat -eq "nvfp4") { "NVFP4" } elseif ($script:kvFormat -eq "fp8") { "FP8" } else { "Auto" }
    $lStr = if ($script:lanEnabled) { "LAN" } else { "Local" }
    $museLora = Get-BasaltAdapterFile "basalt-muse"
    $fPart = if ($null -ne $museLora) {
        $fStr = if ($script:engineProfiles["basalt-muse"].Lora) { "ON" } else { "OFF" }
        "  [F] LoRA:$fStr"
    } else { "" }
    return ("  Ajustes: [V] Imagenes:{0}  [D] Drafter:{1}  [K] KV:{2}{3}  [L] Red:{4}" -f $vStr, $dStr, $kStr, $fPart, $lStr)
}

function Show-OptionsMenu {
    while ($true) {
        try { Clear-Host } catch {}
        Write-Host "===============================================================================" -ForegroundColor Cyan
        Write-Host "  GraviQwen 4 Local - Opciones avanzadas de arranque" -ForegroundColor Cyan
        Write-Host "===============================================================================" -ForegroundColor Cyan
        Write-Host ""

        $visLabel = if ($script:visionEnabled) { "ACTIVADA (puedes subir imagenes y capturas)" } else { "DESACTIVADA (libera VRAM/RAM para contexto y expertos)" }
        $visColor = if ($script:visionEnabled) { "Green" } else { "Yellow" }
        Write-Host ("  [V] Imagenes (Vision) : {0}" -f $visLabel) -ForegroundColor $visColor
        Write-Host "      En Mistral 5, V:OFF ahorra 3.1 GiB de RAM pinned." -ForegroundColor DarkGray
        Write-Host ""

        $specLabel = if ($script:specEnabled) { "ACTIVADO (DFlash 2 / MTP: maxima velocidad)" } else { "DESACTIVADO (--spec 0: libera 1.74 GiB en Muse -> 256K-512K)" }
        $specColor = if ($script:specEnabled) { "Green" } else { "Cyan" }
        Write-Host ("  [D] Drafter (Spec)    : {0}" -f $specLabel) -ForegroundColor $specColor
        Write-Host "      Recomendado ON en todos los modelos." -ForegroundColor DarkGray
        Write-Host ""

        $kvLabel = if ($script:kvFormat -eq "nvfp4") { "NVFP4 en Muse (256K + D:ON + V:ON) | INT8 Qwen | FP8 Mistral" } else { "AUTO optimo por modelo (Muse=INT8 128K max fidelidad | Qwen=INT8 | Mistral=FP8)" }
        $kvColor = if ($script:kvFormat -eq "nvfp4") { "Cyan" } else { "Green" }
        Write-Host ("  [K] Memoria KV        : {0}" -f $kvLabel) -ForegroundColor $kvColor
        Write-Host "      Alterna INT8 (128K max fidelidad) / NVFP4 (256K contexto extra) en Muse." -ForegroundColor DarkGray
        Write-Host ""

        $museLoraFile = Get-BasaltAdapterFile "basalt-muse"
        $museLoraOn = [bool]$script:engineProfiles["basalt-muse"].Lora
        if ($null -ne $museLoraFile) {
            $loraSizeMiB = [Math]::Round($museLoraFile.Length / 1MB, 1)
            $loraLabel = if ($museLoraOn) {
                "ACTIVADO ($($museLoraFile.Name), $loraSizeMiB MiB)"
            } else {
                "DESACTIVADO (disponible: $($museLoraFile.Name), $loraSizeMiB MiB)"
            }
            $loraColor = if ($museLoraOn) { "Magenta" } else { "DarkGray" }
        } else {
            $loraLabel = "NO INSTALADO (coloca archivos .gguf en C:\models\basalt\adapters)"
            $loraColor = "DarkGray"
        }
        Write-Host ("  [F] LoRA (Muse 1.5)   : {0}" -f $loraLabel) -ForegroundColor $loraColor
        Write-Host "      Sin penalizacion de velocidad/VRAM; conmutable al vuelo con tecla F." -ForegroundColor DarkGray
        Write-Host ""

        $netLabel = if ($script:lanEnabled) { "COMPARTIR EN RED (LAN 0.0.0.0:8080 + API Key)" } else { "Solo esta computadora (127.0.0.1, privado)" }
        $netColor = if ($script:lanEnabled) { "Yellow" } else { "DarkCyan" }
        Write-Host ("  [L] Red local (LAN)   : {0}" -f $netLabel) -ForegroundColor $netColor
        Write-Host ""
        Write-Host "-------------------------------------------------------------------------------" -ForegroundColor DarkGray
        Write-Host "  Pulsa [V/D/K/F/L] para cambiar o [Enter / Esc] para volver al menu principal: " -ForegroundColor Cyan -NoNewline

        $k = [Console]::ReadKey($true)
        if ($k.Key -eq [ConsoleKey]::Enter -or $k.Key -eq [ConsoleKey]::Escape -or $k.KeyChar -eq 'b' -or $k.KeyChar -eq 'B') {
            return
        }
        if ($k.KeyChar -eq 'v' -or $k.KeyChar -eq 'V') {
            $script:visionEnabled = -not $script:visionEnabled
            foreach ($ek in @($script:engineProfiles.Keys)) { $script:engineProfiles[$ek].Vision = $script:visionEnabled }
        } elseif ($k.KeyChar -eq 'd' -or $k.KeyChar -eq 'D') {
            $script:specEnabled = -not $script:specEnabled
            foreach ($ek in @($script:engineProfiles.Keys)) { $script:engineProfiles[$ek].Spec = $script:specEnabled }
        } elseif ($k.KeyChar -eq 'k' -or $k.KeyChar -eq 'K') {
            $script:kvFormat = if ($script:kvFormat -eq "int8") { "nvfp4" } else { "int8" }
            $script:engineProfiles["basalt-muse"].Kv = $script:kvFormat
        } elseif ($k.KeyChar -eq 'f' -or $k.KeyChar -eq 'F') {
            if ($null -ne (Get-BasaltAdapterFile "basalt-muse")) {
                $script:engineProfiles["basalt-muse"].Lora = -not [bool]$script:engineProfiles["basalt-muse"].Lora
                $script:loraEnabled = [bool]$script:engineProfiles["basalt-muse"].Lora
            }
        } elseif ($k.KeyChar -eq 'l' -or $k.KeyChar -eq 'L') {
            $script:lanEnabled = -not $script:lanEnabled
        }
    }
}

function Show-MoreModelsMenu {
    param([array]$Catalog)
    $filters = @("Todos", "Basalt", "llama.cpp")
    $filterIdx = 0
    $cursor = 0
    $pageSize = 9

    while ($true) {
        $activeFilter = $filters[$filterIdx]
        $list = @($Catalog | Where-Object { $activeFilter -eq "Todos" -or $_.Engine -eq $activeFilter })
        if ($list.Count -eq 0) { $cursor = 0 }
        elseif ($cursor -ge $list.Count) { $cursor = $list.Count - 1 }
        if ($cursor -lt 0) { $cursor = 0 }

        $page = [int][Math]::Floor($cursor / $pageSize)
        $totalPages = [Math]::Max(1, [int][Math]::Ceiling($list.Count / [double]$pageSize))
        $startIdx = $page * $pageSize
        $endIdx = [Math]::Min($list.Count - 1, $startIdx + $pageSize - 1)

        try { Clear-Host } catch {}
        Write-Host "===============================================================================" -ForegroundColor Cyan
        Write-Host ("  Mas modelos y motores   |   Filtro [Tab]: {0}   |   Pag {1}/{2}" -f $activeFilter, ($page + 1), $totalPages) -ForegroundColor Cyan
        Write-Host (Get-CompactSettingsLine) -ForegroundColor DarkGray
        Write-Host "===============================================================================" -ForegroundColor Cyan
        Write-Host ""

        if ($list.Count -eq 0) {
            Write-Host "  (No hay modelos para este filtro)" -ForegroundColor Yellow
        } else {
            for ($i = $startIdx; $i -le $endIdx; $i++) {
                $item = $list[$i]
                $rowNum = ($i - $startIdx) + 1
                $isSel = ($i -eq $cursor)
                $marker = if ($isSel) { " > " } else { "   " }
                $sizeStr = if ($item.SizeGiB -gt 0) { ("{0,5:N1} GB" -f $item.SizeGiB) } else { "   --   " }
                $stateStr = if ($item.Ready) { "Listo" } elseif (-not $gpuInfo.IsBlackwell -and $item.Engine -eq "Basalt") { "Req. RTX 50" } else { "No instalado" }
                $nameCol = if ($item.Name.Length -gt 32) { $item.Name.Substring(0, 29) + "..." } else { $item.Name }

                $rowColor = if ($isSel) { "Cyan" } elseif (-not $item.Ready) { "DarkGray" } elseif ($item.Engine -eq "Basalt") { "White" } else { "Gray" }
                Write-Host ("{0}[{1}] {2,-32} {3,-11} {4}  ({5})" -f $marker, $rowNum, $nameCol, $item.EngineTag, $sizeStr, $stateStr) -ForegroundColor $rowColor
                if ($isSel) {
                    Write-Host ("       {0}" -f $item.Detail) -ForegroundColor DarkGray
                }
            }
        }

        Write-Host ""
        Write-Host "-------------------------------------------------------------------------------" -ForegroundColor DarkGray
        Write-Host "  [Up/Down] Mover | [1-9 / Enter] Iniciar | [Tab] Motor | [Esc] Volver" -ForegroundColor Gray

        $k = [Console]::ReadKey($true)
        if ($k.Key -eq [ConsoleKey]::Escape -or $k.KeyChar -eq 'b' -or $k.KeyChar -eq 'B') {
            return $null
        }
        if ($k.Key -eq [ConsoleKey]::Tab) {
            $filterIdx = ($filterIdx + 1) % $filters.Count
            $cursor = 0
            continue
        }
        if ($k.Key -eq [ConsoleKey]::UpArrow) {
            if ($list.Count -gt 0) { $cursor = ($cursor - 1 + $list.Count) % $list.Count }
            continue
        }
        if ($k.Key -eq [ConsoleKey]::DownArrow) {
            if ($list.Count -gt 0) { $cursor = ($cursor + 1) % $list.Count }
            continue
        }
        if ($k.Key -eq [ConsoleKey]::PageUp -and $page -gt 0) {
            $cursor = ($page - 1) * $pageSize
            continue
        }
        if ($k.Key -eq [ConsoleKey]::PageDown -and ($page + 1) -lt $totalPages) {
            $cursor = ($page + 1) * $pageSize
            continue
        }
        if ($k.Key -eq [ConsoleKey]::Enter -and $list.Count -gt 0) {
            $chosen = $list[$cursor]
            if (-not $chosen.Ready) {
                Write-Host ""
                Write-Host ("  AVISO: '{0}' no esta disponible en esta PC." -f $chosen.Name) -ForegroundColor Yellow
                Start-Sleep -Seconds 2
                continue
            }
            return $chosen
        }
        if ($k.KeyChar -ge '1' -and $k.KeyChar -le '9') {
            $pickIdx = $startIdx + ([int][string]$k.KeyChar - 1)
            if ($pickIdx -ge $startIdx -and $pickIdx -le $endIdx) {
                $chosen = $list[$pickIdx]
                if (-not $chosen.Ready) {
                    Write-Host ""
                    Write-Host ("  AVISO: '{0}' no esta disponible en esta PC." -f $chosen.Name) -ForegroundColor Yellow
                    Start-Sleep -Seconds 2
                    continue
                }
                return $chosen
            }
        }
    }
}

function Select-InitialEngine {
    param([string]$Requested)
    if ($Requested -in @("basalt", "basalt-muse", "basalt-mistral", "basalt-custom", "llama", "remote")) {
        Apply-EngineProfile $Requested
        return $Requested
    }

    $catalog = Get-LocalModelCatalog
    $featured = @($catalog | Where-Object { $_.Featured })
    $extraCount = @($catalog | Where-Object { -not $_.Featured }).Count

    # Predeterminado inteligente: Basalt + Muse Glimmer 1.5 -> Qwen 4 [Basalt] -> Mistral 5 [Basalt] -> llama.cpp
    $recItem = $featured | Where-Object { $_.Ready } | Select-Object -First 1
    if ($null -eq $recItem) {
        $recItem = $catalog | Where-Object { $_.Id -eq "llama" } | Select-Object -First 1
    }
    $recommended = if ($recItem) { $recItem.Id } else { "llama" }
    if ([Console]::IsInputRedirected) {
        Apply-EngineProfile $recommended
        return $recommended
    }

    $vramLabel = if ($gpuInfo.VramMiB -gt 0) { " ($([Math]::Round($gpuInfo.VramMiB / 1024, 1)) GB)" } else { "" }
    $prefEngineLabel = if ($gpuInfo.IsBlackwell -and $basaltStatus.HasExe) { "Basalt" } else { "llama.cpp" }

    while ($true) {
        $recNum = 0
        for ($idx = 0; $idx -lt $featured.Count; $idx++) {
            if ($featured[$idx].Id -eq $recommended) { $recNum = $idx + 1; break }
        }
        $defaultHint = if ($recNum -gt 0) {
            "[{0}] {1} {2}" -f $recNum, $recItem.Name, $recItem.EngineTag
        } else {
            "{0} {1}" -f $recItem.Name, $recItem.EngineTag
        }

        try { Clear-Host } catch {}
        Write-Host "===============================================================================" -ForegroundColor Cyan
        Write-Host ("  GraviQwen 4 Local   |   {0}{1}   |   Motor: {2}" -f $gpuInfo.Name, $vramLabel, $prefEngineLabel) -ForegroundColor Cyan
        Write-Host (Get-CompactSettingsLine) -ForegroundColor DarkGray
        Write-Host "===============================================================================" -ForegroundColor Cyan
        Write-Host ""
        Write-Host "  MODELOS DESTACADOS (Enter inicia el recomendado)" -ForegroundColor White
        Write-Host ""

        for ($i = 0; $i -lt $featured.Count; $i++) {
            $it = $featured[$i]
            $num = $i + 1
            $isRec = ($it.Id -eq $recommended)
            $statusBadge = if ($isRec) {
                " * Recomendado"
            } elseif ($it.Ready) {
                " (Listo)"
            } elseif (-not $gpuInfo.IsBlackwell) {
                " (Req. RTX 50)"
            } else {
                " (No instalado)"
            }
            $titleColor = if ($isRec) { "Green" } elseif ($it.Ready) { "Cyan" } else { "DarkGray" }
            $sizeHint = if ($it.SizeGiB -gt 0) { (" [{0:N1} GB]" -f $it.SizeGiB) } else { "" }
            Write-Host ("  [{0}] {1,-22} {2,-10}{3}{4}" -f $num, $it.Name, $it.EngineTag, $sizeHint, $statusBadge) -ForegroundColor $titleColor
            Write-Host ("      {0}" -f $it.Detail) -ForegroundColor DarkGray
            Write-Host ""
        }

        Write-Host "  -----------------------------------------------------------------------------" -ForegroundColor DarkGray
        Write-Host ("  [M] Mas modelos y motores ({0} extra: llama.cpp y packs .basalt)" -f $extraCount) -ForegroundColor Gray
        Write-Host "  [C] Conectar a otra PC (Cliente remoto)" -ForegroundColor Magenta
        Write-Host "  [O] Opciones avanzadas (V Imagenes | D Drafter | K KV | F LoRA | L Red LAN)" -ForegroundColor DarkGray
        Write-Host "===============================================================================" -ForegroundColor DarkGray
        Write-Host ("  Elige [1-3 / M / C / O] o Enter para {0}: " -f $defaultHint) -ForegroundColor Cyan -NoNewline

        $k = [Console]::ReadKey($true)
        if ($k.Key -eq [ConsoleKey]::Enter) {
            Write-Host "Enter" -ForegroundColor Green
            Apply-EngineProfile $recommended
            return $recommended
        }
        if ($k.KeyChar -eq 'm' -or $k.KeyChar -eq 'M') {
            $picked = Show-MoreModelsMenu -Catalog $catalog
            if ($null -ne $picked) {
                if ($picked.Id -eq "basalt-custom") {
                    $script:customBasaltPath = $picked.ModelPath
                    $script:customBasaltLabel = $picked.ShortName
                }
                Apply-EngineProfile $picked.Id
                return $picked.Id
            }
            continue
        }
        if ($k.KeyChar -eq 'o' -or $k.KeyChar -eq 'O') {
            Show-OptionsMenu
            continue
        }
        if ($k.KeyChar -eq 'c' -or $k.KeyChar -eq 'C') {
            Write-Host "C" -ForegroundColor Magenta
            return "remote"
        }
        if ($k.KeyChar -eq 'l' -or $k.KeyChar -eq 'L') {
            $script:lanEnabled = -not $script:lanEnabled
            continue
        }
        if ($k.KeyChar -eq 'v' -or $k.KeyChar -eq 'V') {
            $script:visionEnabled = -not $script:visionEnabled
            foreach ($ek in @($script:engineProfiles.Keys)) { $script:engineProfiles[$ek].Vision = $script:visionEnabled }
            continue
        }
        if ($k.KeyChar -eq 'd' -or $k.KeyChar -eq 'D') {
            $script:specEnabled = -not $script:specEnabled
            foreach ($ek in @($script:engineProfiles.Keys)) { $script:engineProfiles[$ek].Spec = $script:specEnabled }
            continue
        }
        if ($k.KeyChar -eq 'k' -or $k.KeyChar -eq 'K') {
            $script:kvFormat = if ($script:kvFormat -eq "int8") { "nvfp4" } else { "int8" }
            $script:engineProfiles["basalt-muse"].Kv = $script:kvFormat
            continue
        }
        if ($k.KeyChar -eq 'f' -or $k.KeyChar -eq 'F') {
            if ($null -ne (Get-BasaltAdapterFile "basalt-muse")) {
                $script:engineProfiles["basalt-muse"].Lora = -not [bool]$script:engineProfiles["basalt-muse"].Lora
                $script:loraEnabled = [bool]$script:engineProfiles["basalt-muse"].Lora
            }
            continue
        }
        if ($k.KeyChar -ge '1' -and $k.KeyChar -le '3') {
            $selIdx = [int][string]$k.KeyChar - 1
            if ($selIdx -ge 0 -and $selIdx -lt $featured.Count) {
                $selItem = $featured[$selIdx]
                Write-Host $k.KeyChar -ForegroundColor Green
                if (-not $selItem.Ready) {
                    Write-Host ""
                    Write-Host ("  AVISO: '{0}' {1} no esta disponible. Elige otro modelo o pulsa M." -f $selItem.Name, $selItem.EngineTag) -ForegroundColor Yellow
                    Start-Sleep -Seconds 2
                    continue
                }
                Apply-EngineProfile $selItem.Id
                return $selItem.Id
            }
        }
    }
}

$activeEngine = Select-InitialEngine -Requested $Engine
$isRemoteMode = ($activeEngine -eq "remote")

# Si el usuario eligio modo cliente remoto directamente desde el menu/lanzador unificado,
# delegar a start_remote_client.ps1 (que aprovisiona .venv ligero, guarda config y relanza SupervisorUI con QWEN4_LLAMA_URL).
if ($isRemoteMode -and -not $env:QWEN4_LLAMA_URL) {
    $remoteHelper = Join-Path $scriptsDir "start_remote_client.ps1"
    if (Test-Path $remoteHelper) {
        if ($Reconfigure) {
            & $remoteHelper -Reconfigure
        } else {
            & $remoteHelper
        }
        exit $LASTEXITCODE
    }
}

function Sync-LanApiKeyEnv {
    if ($script:lanEnabled -and -not $script:isRemoteMode) {
        $cfgDir = Join-Path $root "config"
        $keyFile = Join-Path $cfgDir "basalt_api_key.txt"
        if (-not (Test-Path $cfgDir)) { New-Item -ItemType Directory -Path $cfgDir -Force | Out-Null }
        if (-not (Test-Path $keyFile)) {
            $bytes = New-Object byte[] 24
            [System.Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($bytes)
            $genKey = "gq4_" + ([Convert]::ToBase64String($bytes) -replace '[+/=]', '')
            [System.IO.File]::WriteAllText($keyFile, $genKey, [System.Text.Encoding]::ASCII)
        }
        $env:QWEN4_LLM_API_KEY = (Get-Content $keyFile -Raw).Trim()
    } elseif (-not $script:isRemoteMode) {
        Remove-Item Env:QWEN4_LLM_API_KEY -ErrorAction SilentlyContinue
    }
}

Sync-LanApiKeyEnv

# Si se entro en modo remote directo desde el menu [3], cargar/pedir URL y API key
if ($isRemoteMode -and -not $env:QWEN4_LLAMA_URL) {
    $remoteCfg = Join-Path $root "config\remote_client.json"
    if (Test-Path $remoteCfg) {
        try {
            $rc = Get-Content $remoteCfg -Raw | ConvertFrom-Json
            if ($rc.url) { $env:QWEN4_LLAMA_URL = $rc.url }
            if ($rc.api_key) { $env:QWEN4_LLM_API_KEY = $rc.api_key }
        } catch {}
    }
    if (-not $env:QWEN4_LLAMA_URL) {
        $urlIn = Read-Host "URL del servidor Basalt/llama (ej. http://192.168.1.50:8080)"
        if ($urlIn) { $env:QWEN4_LLAMA_URL = $urlIn.Trim().TrimEnd('/') }
    }
    if (-not $env:QWEN4_LLM_API_KEY) {
        $keyIn = Read-Host "API Key (Enter si no requiere)"
        if ($keyIn) { $env:QWEN4_LLM_API_KEY = $keyIn.Trim() }
    }
    $env:QWEN4_REMOTE_LLM = "1"
    if (-not $env:QWEN4_PRELOAD_WHISPER) { $env:QWEN4_PRELOAD_WHISPER = "0" }
}

# ---------------------------------------------------------------------------
# Definicion de servicios
# ---------------------------------------------------------------------------
# Los scriptblocks se serializan por texto (ToString) para pasarlos al wrapper,
# asi que las rutas deben quedar embebidas como literales.
$llamaScript = (Join-Path $scriptsDir "start_llama.ps1") -replace "'", "''"
$basaltScript = (Join-Path $scriptsDir "start_basalt.ps1") -replace "'", "''"
$backendScript = (Join-Path $scriptsDir "start_backend.ps1") -replace "'", "''"
$frontendScript = (Join-Path $scriptsDir "start_frontend.ps1") -replace "'", "''"
$brokerScript = (Join-Path $scriptsDir "start_broker.ps1") -replace "'", "''"

function Get-LlmServiceSpec([string]$Eng) {
    $lanFlag = if ($script:lanEnabled) { " -AllowLan" } else { "" }
    $lanTag = if ($script:lanEnabled) { " LAN" } else { "" }
    $noVisBasalt = if (-not $script:visionEnabled) { " -NoVision" } else { "" }
    $noSpecBasalt = if (-not $script:specEnabled) { " -NoSpec" } else { "" }
    $noVisLlama = if (-not $script:visionEnabled) { " -DisableVision" } else { "" }
    $visTag = if ($script:visionEnabled) { "V:ON" } else { "V:OFF" }
    $specTag = if ($script:specEnabled) { " D:ON" } else { " D:OFF" }
    $kvTag = if ($script:kvFormat -eq "nvfp4") { " K:FP4" } elseif ($script:kvFormat -eq "fp8") { " K:FP8" } else { "" }
    $adapterFile = if ($script:loraEnabled) { Get-BasaltAdapterFile $Eng } else { $null }
    $adapterFlag = if ($null -ne $adapterFile) {
        $escAdapterPath = $adapterFile.FullName -replace "'", "''"
        " -Adapter '$escAdapterPath'"
    } else { "" }
    $loraTag = if ($null -ne $adapterFile) { " LoRA" } else { "" }
    if ($Eng -eq "basalt") {
        return @{
            Description = "Basalt (Qwen 4) [$visTag$specTag$kvTag$loraTag$lanTag]"
            Block       = [scriptblock]::Create("& '$basaltScript' -Pack qwen4 -Port 8080 -KvFormat $($script:kvFormat)$noVisBasalt$noSpecBasalt$adapterFlag$lanFlag")
        }
    }
    if ($Eng -eq "basalt-muse") {
        return @{
            Description = "Basalt (Muse 1.5) [$visTag$specTag$kvTag$loraTag$lanTag]"
            Block       = [scriptblock]::Create("& '$basaltScript' -Pack muse -Port 8080 -KvFormat $($script:kvFormat)$noVisBasalt$noSpecBasalt$adapterFlag$lanFlag")
        }
    }
    if ($Eng -eq "basalt-mistral") {
        $mKv = if ($script:kvFormat -in @("fp8", "int8")) { $script:kvFormat } else { "fp8" }
        $mKvTag = if ($mKv -eq "fp8") { " K:FP8" } else { " K:I8" }
        return @{
            Description = "Basalt (Mistral 5) [$visTag$specTag$mKvTag$loraTag$lanTag]"
            Block       = [scriptblock]::Create("& '$basaltScript' -Pack mistral -Port 8080 -KvFormat $mKv$noVisBasalt$noSpecBasalt$adapterFlag$lanFlag")
        }
    }
    if ($Eng -eq "basalt-custom" -and $script:customBasaltPath) {
        $escModelPath = $script:customBasaltPath -replace "'", "''"
        $lbl = if ($script:customBasaltLabel) { $script:customBasaltLabel } else { "Custom" }
        return @{
            Description = "Basalt ($lbl) [$visTag$specTag$kvTag$loraTag$lanTag]"
            Block       = [scriptblock]::Create("& '$basaltScript' -ModelPath '$escModelPath' -Port 8080 -KvFormat $($script:kvFormat)$noVisBasalt$noSpecBasalt$adapterFlag$lanFlag")
        }
    }
    return @{
        Description = "llama-server (Qwen 4) [$visTag$lanTag]"
        Block       = [scriptblock]::Create("& '$llamaScript' -Port 8080$noVisLlama$lanFlag")
    }
}

$script:llmMetaCache = @{ CheckedAt = [datetime]::MinValue; HasData = $false; Images = $false; MaxCtx = 0 }
$script:adapterCache = @{ Engine = ""; Checked = $false; File = $null }

function Get-CachedActiveAdapter([string]$Eng) {
    if ($script:isRemoteMode -or $Eng -eq "llama") { return $null }
    if (-not $script:adapterCache.Checked -or $script:adapterCache.Engine -ne $Eng) {
        $script:adapterCache = @{ Engine = $Eng; Checked = $true; File = (Get-BasaltAdapterFile $Eng) }
    }
    return $script:adapterCache.File
}

function Get-LiveLlmMeta([bool]$Force = $false) {
    if ($script:isRemoteMode) { return $script:llmMetaCache }
    $now = Get-Date
    if (-not $Force -and ($now - $script:llmMetaCache.CheckedAt).TotalSeconds -lt 2.0) {
        return $script:llmMetaCache
    }
    $res = @{ CheckedAt = $now; HasData = $false; Images = $false; MaxCtx = 0 }
    try {
        $headers = @{}
        if ($env:QWEN4_LLM_API_KEY) {
            $headers["Authorization"] = "Bearer $($env:QWEN4_LLM_API_KEY)"
        }
        $resp = Invoke-RestMethod -Uri "http://127.0.0.1:8080/health" -Headers $headers -TimeoutSec 1 -ErrorAction Stop
        if ($null -ne $resp) {
            if ($resp.PSObject.Properties.Name -contains "images") {
                $res.Images = [bool]$resp.images
                $res.HasData = $true
            }
            if ($resp.PSObject.Properties.Name -contains "max_context" -and $null -ne $resp.max_context) {
                $res.MaxCtx = [int]$resp.max_context
                $res.HasData = $true
            }
        }
    } catch {}
    $script:llmMetaCache = $res
    return $res
}

$logDir = Join-Path $root "logs"
if ($isRemoteMode) {
    $services = @(
        [ServiceRunner]::new("Backend", "FastAPI (LLM remoto)", "http://127.0.0.1:8000/docs", [scriptblock]::Create("& '$backendScript' -NoReload")),
        [ServiceRunner]::new("Frontend", "Vite React (127.0.0.1:5173)", "http://127.0.0.1:5173", [scriptblock]::Create("& '$frontendScript'"))
    )
} else {
    $llmSpec = Get-LlmServiceSpec $activeEngine
    $services = @(
        [ServiceRunner]::new("LLM", $llmSpec.Description, "http://127.0.0.1:8080/health", $llmSpec.Block),
        [ServiceRunner]::new("Backend", "FastAPI orquestador", "http://127.0.0.1:8000/docs", [scriptblock]::Create("& '$backendScript' -NoReload")),
        [ServiceRunner]::new("Frontend", "Vite React (LAN 0.0.0.0:5173)", "http://127.0.0.1:5173", [scriptblock]::Create("& '$frontendScript'")),
        [ServiceRunner]::new("Broker", "API recursos (127.0.0.1:8095)", "http://127.0.0.1:8095/health", [scriptblock]::Create("& '$brokerScript' -NoNewWindow"))
    )
}
foreach ($svc in $services) { $svc.LogDir = $logDir }

$selected = 0
$running = $true
$lastCols = -1
$lastRows = -1
$lastSelected = -1
$refreshTick = 0

# ---------------------------------------------------------------------------
# Helpers de render
# ---------------------------------------------------------------------------
function Get-StatusColor([string]$status) {
    switch -Regex ($status) {
        "^SALUDABLE$"      { return "Green" }
        "^EXTERNO \(ON\)$" { return "Green" }
        "^ACTIVO$"         { return "DarkGreen" }
        "^INICIANDO$"      { return "Yellow" }
        "^TERMINADO"       { return "DarkYellow" }
        "^HTTP"            { return "DarkYellow" }
        default            { return "Red" }
    }
}

function Write-PadLine([string]$text, [string]$color, [int]$width) {
    if ($width -lt 20) { $width = 80 }
    $safe = if ($text.Length -gt $width) { $text.Substring(0, $width - 1) } else { $text }
    Write-Host ($safe.PadRight($width)) -ForegroundColor $color
}

function Show-Header {
    param([int]$TickCount, [int]$WinWidth, [bool]$NeedClear)
    if ($NeedClear) {
        try { Clear-Host } catch {}
    } else {
        try { [Console]::SetCursorPosition(0, 0) } catch { try { Clear-Host } catch {} }
    }
    $nowStr = (Get-Date).ToString("HH:mm:ss")
    Write-PadLine "===============================================================================" "Cyan" $WinWidth
    Write-PadLine ("  GraviQwen 4 Local - Panel de Servicios    [{0} | Tick #{1}]" -f $nowStr, $TickCount) "Cyan" $WinWidth
    Write-PadLine "===============================================================================" "Cyan" $WinWidth
    for ($i = 0; $i -lt $services.Count; $i++) {
        $svc = $services[$i]
        $status = $svc.HealthStatus()
        $color = Get-StatusColor $status
        $marker = if ($i -eq $selected) { " > " } else { "   " }
        $descText = $svc.Description
        $extraMeta = ""
        if ($i -eq 0 -and -not $script:isRemoteMode -and ($status -eq "SALUDABLE" -or $status -eq "EXTERNO (ON)")) {
            $lm = Get-LiveLlmMeta
            if ($lm.HasData) {
                $realV = if ($lm.Images) { "V:ON" } else { "V:OFF" }
                $descText = ($descText -replace 'V:(?:ON|OFF)', $realV)
                if ($lm.MaxCtx -gt 0) {
                    $ctxK = [int][Math]::Round($lm.MaxCtx / 1024.0)
                    $extraMeta = " | ${ctxK}K"
                }
                if ($script:visionEnabled -and -not $lm.Images) {
                    $extraMeta += " | auto-OFF"
                }
            }
        }
        $meta = ""
        if ($svc.IsRunning()) {
            $mins = [int]((Get-Date) - $svc.StartedAt).TotalMinutes
            $pidStr = if ($svc.Proc) { "PID $($svc.Proc.Id), " } else { "" }
            $meta = "${extraMeta} (${pidStr}${mins}m)"
        } elseif ($status -eq "EXTERNO (ON)") {
            $extPid = $svc.GetListeningPid()
            if ($extPid -gt 0) { $meta = "${extraMeta} (PID $extPid)" }
        }
        Write-PadLine ("{0}[{1}] {2,-8} {3,-34} {4}{5}" -f $marker, ($i + 1), $svc.Name, $descText, $status, $meta) $color $WinWidth
    }
    Write-PadLine "-------------------------------------------------------------------------------" "DarkGray" $WinWidth
    $visKeyState = if ($script:llmMetaCache.HasData) {
        if ($script:llmMetaCache.Images) { "ON" } else { "OFF" }
    } elseif ($script:visionEnabled) { "ON" } else { "OFF" }
    $specKeyState = if ($script:specEnabled) { "ON" } else { "OFF" }
    $kvKeyState = if ($script:kvFormat -eq "nvfp4") { "FP4" } elseif ($script:kvFormat -eq "fp8") { "FP8" } else { "I8" }
    $activeAdapter = Get-CachedActiveAdapter $script:activeEngine
    $loraHelpPart = if ($null -ne $activeAdapter) {
        $lState = if ($script:loraEnabled) { "ON" } else { "OFF" }
        " | F:LoRA-$lState"
    } else { "" }
    $helpBar = if ($isRemoteMode) {
        "  1/2 tab | R reinic | S parar | I inic | A todos | H web | Q salir"
    } elseif ($loraHelpPart) {
        "  1-4 | E | V:$visKeyState | D:$specKeyState | K:$kvKeyState$loraHelpPart | L | R | S/I | A | H | Q"
    } else {
        "  1-4 | E | V:$visKeyState | D:$specKeyState | K:$kvKeyState | L red | R reinic | S/I | A | H | Q"
    }
    Write-PadLine $helpBar "Gray" $WinWidth
    Write-PadLine "-------------------------------------------------------------------------------" "DarkGray" $WinWidth
}

function Show-Logs {
    param([int]$WinWidth, [int]$MaxLines)
    $svc = $services[$selected]
    Write-PadLine "" "Gray" $WinWidth
    Write-PadLine ("--- Log de {0} (ultimas {1} lineas) ---" -f $svc.Name, $MaxLines) "DarkCyan" $WinWidth
    $lines = $svc.GetRecentLines($MaxLines)
    if ($lines.Count -eq 0) {
        Write-PadLine "  (sin logs aun)" "DarkGray" $WinWidth
        for ($k = 1; $k -lt $MaxLines; $k++) { Write-PadLine "" "Gray" $WinWidth }
    } else {
        foreach ($line in $lines) {
            $c = "Gray"
            if ($line -match "\[err\]") { $c = "Red" }
            elseif ($line -match "error|fail|exception") { $c = "DarkRed" }
            elseif ($line -match "warn") { $c = "DarkYellow" }
            Write-PadLine "  $line" $c $WinWidth
        }
        for ($k = $lines.Count; $k -lt $MaxLines; $k++) { Write-PadLine "" "Gray" $WinWidth }
    }
}

function Switch-LlmEngine {
    if ($script:isRemoteMode) {
        return
    }
    $order = @()
    if ((Test-BasaltMuseReady).Ready) { $order += "basalt-muse" }
    if ((Test-BasaltReady).Ready) { $order += "basalt" }
    if ((Test-BasaltMistralReady).Ready) { $order += "basalt-mistral" }
    $order += "llama"
    $idx = [Array]::IndexOf($order, $script:activeEngine)
    $nextEngine = if ($idx -ge 0) { $order[($idx + 1) % $order.Count] } else { $order[0] }
    if ($nextEngine -eq $script:activeEngine) {
        Write-Host "No hay otro motor LLM listo para alternar." -ForegroundColor Yellow
        Start-Sleep -Milliseconds 900
        return
    }
    Save-EngineProfile $script:activeEngine
    $llmSvc = $services[0]
    $wasRunning = $llmSvc.IsRunning()
    Write-Host ("Cambiando motor LLM: {0} -> {1}..." -f $script:activeEngine, $nextEngine) -ForegroundColor Cyan
    $llmSvc.Stop()
    Start-Sleep -Milliseconds 1200

    $script:activeEngine = $nextEngine
    Apply-EngineProfile $nextEngine
    $script:llmMetaCache = @{ CheckedAt = [datetime]::MinValue; HasData = $false; Images = $false; MaxCtx = 0 }
    $newSpec = Get-LlmServiceSpec $nextEngine
    $llmSvc.Description = $newSpec.Description
    $llmSvc.StartBlock = $newSpec.Block
    $llmSvc.Buffer = [System.Collections.Concurrent.ConcurrentQueue[string]]::new()
    $script:selected = 0
    $script:lastSelected = -1
    if ($wasRunning -or (-not $NoAutoStart)) {
        $llmSvc.Start()
    }
}

function Toggle-VisionMode {
    if ($script:isRemoteMode) {
        return
    }
    # Sincronizar contra el estado REAL reportado por /health (evita doble pulsacion si hubo auto-fallback por VRAM)
    $lm = Get-LiveLlmMeta -Force $true
    if ($lm.HasData) {
        $script:visionEnabled = -not $lm.Images
    } else {
        $script:visionEnabled = -not $script:visionEnabled
    }
    $vLabel = if ($script:visionEnabled) { "ACTIVADA (imagenes ON)" } else { "DESACTIVADA (mas memoria de contexto/RAM)" }
    Save-EngineProfile $script:activeEngine
    Write-Host ("Cambiando vision del modelo -> {0}..." -f $vLabel) -ForegroundColor Cyan

    $llmSvc = $services[0]
    $wasRunning = $llmSvc.IsRunning()
    $llmSvc.Stop()
    # Esperar a que Windows WDDM libere la VRAM antes de relanzar y medir nvidia-smi
    Start-Sleep -Milliseconds 1200

    $script:llmMetaCache = @{ CheckedAt = [datetime]::MinValue; HasData = $false; Images = $false; MaxCtx = 0 }
    $newSpec = Get-LlmServiceSpec $script:activeEngine
    $llmSvc.Description = $newSpec.Description
    $llmSvc.StartBlock = $newSpec.Block
    $llmSvc.Buffer = [System.Collections.Concurrent.ConcurrentQueue[string]]::new()
    $script:selected = 0
    $script:lastSelected = -1
    if ($wasRunning -or (-not $NoAutoStart)) {
        $llmSvc.Start()
    }
}

function Toggle-SpecMode {
    if ($script:isRemoteMode -or $script:activeEngine -eq "llama") {
        return
    }
    $script:specEnabled = -not $script:specEnabled
    Save-EngineProfile $script:activeEngine
    $sLabel = if ($script:specEnabled) { "ACTIVADO (DFlash 2 / MTP, rapida)" } else { "DESACTIVADO (--spec 0, menos VRAM)" }
    Write-Host ("Cambiando drafter -> {0}..." -f $sLabel) -ForegroundColor Cyan

    $llmSvc = $services[0]
    $wasRunning = $llmSvc.IsRunning()
    $llmSvc.Stop()
    Start-Sleep -Milliseconds 1200

    $script:llmMetaCache = @{ CheckedAt = [datetime]::MinValue; HasData = $false; Images = $false; MaxCtx = 0 }
    $newSpec = Get-LlmServiceSpec $script:activeEngine
    $llmSvc.Description = $newSpec.Description
    $llmSvc.StartBlock = $newSpec.Block
    $llmSvc.Buffer = [System.Collections.Concurrent.ConcurrentQueue[string]]::new()
    $script:selected = 0
    $script:lastSelected = -1
    if ($wasRunning -or (-not $NoAutoStart)) {
        $llmSvc.Start()
    }
}

function Toggle-KvMode {
    if ($script:isRemoteMode -or $script:activeEngine -eq "llama") {
        return
    }
    if ($script:activeEngine -eq "basalt-mistral") {
        $script:kvFormat = if ($script:kvFormat -eq "fp8") { "int8" } else { "fp8" }
        $kLabel = if ($script:kvFormat -eq "fp8") { "FP8 (nativo KLD 0.006)" } else { "INT8 (mismo tamano 6.4 KB/tok)" }
    } else {
        $script:kvFormat = if ($script:kvFormat -eq "int8") { "nvfp4" } else { "int8" }
        $kLabel = if ($script:kvFormat -eq "nvfp4") { "NVFP4 (~2x contexto largo)" } else { "INT8 (maxima fidelidad)" }
    }
    Save-EngineProfile $script:activeEngine
    Write-Host ("Cambiando cache KV -> {0}..." -f $kLabel) -ForegroundColor Cyan

    $llmSvc = $services[0]
    $wasRunning = $llmSvc.IsRunning()
    $llmSvc.Stop()
    Start-Sleep -Milliseconds 1200

    $script:llmMetaCache = @{ CheckedAt = [datetime]::MinValue; HasData = $false; Images = $false; MaxCtx = 0 }
    $newSpec = Get-LlmServiceSpec $script:activeEngine
    $llmSvc.Description = $newSpec.Description
    $llmSvc.StartBlock = $newSpec.Block
    $llmSvc.Buffer = [System.Collections.Concurrent.ConcurrentQueue[string]]::new()
    $script:selected = 0
    $script:lastSelected = -1
    if ($wasRunning -or (-not $NoAutoStart)) {
        $llmSvc.Start()
    }
}

function Toggle-LoraMode {
    if ($script:isRemoteMode -or $script:activeEngine -eq "llama") {
        return
    }
    $adapterFile = Get-BasaltAdapterFile $script:activeEngine
    $script:adapterCache = @{ Engine = $script:activeEngine; Checked = $true; File = $adapterFile }
    if ($null -eq $adapterFile -and -not $script:loraEnabled) {
        Write-Host "No hay adaptador LoRA compatible en C:\models\basalt\adapters para este modelo." -ForegroundColor Yellow
        Start-Sleep -Milliseconds 1200
        return
    }
    $script:loraEnabled = -not $script:loraEnabled
    Save-EngineProfile $script:activeEngine
    $fLabel = if ($script:loraEnabled) { "ACTIVADO ($($adapterFile.Name))" } else { "DESACTIVADO (modelo base)" }
    Write-Host ("Cambiando adaptador LoRA -> {0}..." -f $fLabel) -ForegroundColor Magenta

    $llmSvc = $services[0]
    $wasRunning = $llmSvc.IsRunning()
    $llmSvc.Stop()
    Start-Sleep -Milliseconds 1200

    $script:llmMetaCache = @{ CheckedAt = [datetime]::MinValue; HasData = $false; Images = $false; MaxCtx = 0 }
    $newSpec = Get-LlmServiceSpec $script:activeEngine
    $llmSvc.Description = $newSpec.Description
    $llmSvc.StartBlock = $newSpec.Block
    $llmSvc.Buffer = [System.Collections.Concurrent.ConcurrentQueue[string]]::new()
    $script:selected = 0
    $script:lastSelected = -1
    if ($wasRunning -or (-not $NoAutoStart)) {
        $llmSvc.Start()
    }
}

function Toggle-LanMode {
    if ($script:isRemoteMode) {
        return
    }
    $script:lanEnabled = -not $script:lanEnabled
    Sync-LanApiKeyEnv
    $modeLabel = if ($script:lanEnabled) { "SERVIDOR LAN (0.0.0.0:8080 + API Key)" } else { "SOLO LOCAL (127.0.0.1:8080)" }
    Write-Host ("Cambiando acceso de red LLM -> {0}..." -f $modeLabel) -ForegroundColor Cyan

    $llmSvc = $services[0]
    $backendSvc = if ($services.Count -ge 2) { $services[1] } else { $null }
    $llmWasRunning = $llmSvc.IsRunning()
    $backendWasRunning = if ($backendSvc) { $backendSvc.IsRunning() } else { $false }

    $llmSvc.Stop()
    if ($backendSvc -and $backendWasRunning) { $backendSvc.Stop() }
    Start-Sleep -Milliseconds 700

    $script:llmMetaCache = @{ CheckedAt = [datetime]::MinValue; HasData = $false; Images = $false; MaxCtx = 0 }
    $newSpec = Get-LlmServiceSpec $script:activeEngine
    $llmSvc.Description = $newSpec.Description
    $llmSvc.StartBlock = $newSpec.Block
    $llmSvc.Buffer = [System.Collections.Concurrent.ConcurrentQueue[string]]::new()
    $script:selected = 0
    $script:lastSelected = -1

    if ($llmWasRunning -or (-not $NoAutoStart)) { $llmSvc.Start() }
    if ($backendSvc -and ($backendWasRunning -or (-not $NoAutoStart))) { $backendSvc.Start() }
}

function Invoke-ServiceAction {
    param([string]$Action)
    $svc = $services[$selected]
    switch ($Action) {
        "restart" {
            Write-Host "Reiniciando $($svc.Name)..." -ForegroundColor Yellow
            $svc.Stop()
            Start-Sleep -Milliseconds 500
            $svc.Start()
        }
        "stop" {
            Write-Host "Parando $($svc.Name)..." -ForegroundColor Yellow
            $svc.Stop()
        }
        "start" {
            Write-Host "Iniciando $($svc.Name)..." -ForegroundColor Green
            $svc.Start()
        }
    }
}

function Read-KeyTimeout([int]$TimeoutMs) {
    $deadline = (Get-Date).AddMilliseconds($TimeoutMs)
    while ((Get-Date) -lt $deadline) {
        foreach ($svc in $services) { $svc.PumpLogs() }
        try {
            if (-not [Console]::IsInputRedirected -and [Console]::KeyAvailable) {
                return [Console]::ReadKey($true)
            }
        } catch {
            # Consola sin entrada interactiva: dormir hasta expirar ventana
            Start-Sleep -Milliseconds 300
            return $null
        }
        Start-Sleep -Milliseconds 75
    }
    return $null
}

# ---------------------------------------------------------------------------
# Bucle principal
# ---------------------------------------------------------------------------
if (-not $NoAutoStart) {
    Write-Host ("Iniciando los {0} servicios..." -f $services.Count) -ForegroundColor Green
    foreach ($svc in $services) { $svc.Start() }
}

try {
    while ($running) {
        $refreshTick++
        # Sondea los streams de todos los servicios (ReadLineAsync ya completados)
        # para volcar las lineas nuevas al buffer/log antes de renderizar.
        foreach ($svc in $services) { $svc.PumpLogs() }

        $winW = 90
        $winH = 30
        try {
            if (-not [Console]::IsOutputRedirected) {
                $winW = [Math]::Max(60, [Console]::WindowWidth - 1)
                $winH = [Math]::Max(20, [Console]::WindowHeight)
            }
        } catch {}
        $needClear = ($refreshTick -eq 1) -or ($winW -ne $lastCols) -or ($winH -ne $lastRows) -or ($selected -ne $lastSelected)
        $lastCols = $winW
        $lastRows = $winH
        $lastSelected = $selected
        $maxLogLines = [Math]::Max(6, [Math]::Min(22, $winH - 13))

        Show-Header -TickCount $refreshTick -WinWidth $winW -NeedClear $needClear
        Show-Logs -WinWidth $winW -MaxLines $maxLogLines

        $waitMs = if ($refreshTick -le 4) { 600 } else { 1500 }
        $key = Read-KeyTimeout $waitMs

        if ($null -ne $key) {
            switch ($key.KeyChar) {
                "1" { if ($services.Count -ge 1) { $selected = 0 } }
                "2" { if ($services.Count -ge 2) { $selected = 1 } }
                "3" { if ($services.Count -ge 3) { $selected = 2 } }
                "4" { if ($services.Count -ge 4) { $selected = 3 } }
                "e" { Switch-LlmEngine }
                "E" { Switch-LlmEngine }
                "v" { Toggle-VisionMode }
                "V" { Toggle-VisionMode }
                "d" { Toggle-SpecMode }
                "D" { Toggle-SpecMode }
                "k" { Toggle-KvMode }
                "K" { Toggle-KvMode }
                "f" { Toggle-LoraMode }
                "F" { Toggle-LoraMode }
                "l" { Toggle-LanMode }
                "L" { Toggle-LanMode }
                "r" { Invoke-ServiceAction "restart" }
                "R" { Invoke-ServiceAction "restart" }
                "s" { Invoke-ServiceAction "stop" }
                "S" { Invoke-ServiceAction "stop" }
                "i" { Invoke-ServiceAction "start" }
                "I" { Invoke-ServiceAction "start" }
                "a" {
                    $allUp = @($services | Where-Object { $_.IsRunning() }).Count -eq $services.Count
                    if ($allUp) {
                        foreach ($svc in $services) { $svc.Stop() }
                    } else {
                        foreach ($svc in $services) { $svc.Start() }
                    }
                }
                "A" {
                    $allUp = @($services | Where-Object { $_.IsRunning() }).Count -eq $services.Count
                    if ($allUp) {
                        foreach ($svc in $services) { $svc.Stop() }
                    } else {
                        foreach ($svc in $services) { $svc.Start() }
                    }
                }
                "h" { Start-Process "http://127.0.0.1:5173" }
                "H" { Start-Process "http://127.0.0.1:5173" }
                "q" { $running = $false }
                "Q" { $running = $false }
            }
        }
    }
}
finally {
    Write-Host ""
    Write-Host "Apagando servicios..." -ForegroundColor Yellow
    foreach ($svc in $services) { $svc.Stop() }
    Write-Host "Listo. Adios." -ForegroundColor Green
}