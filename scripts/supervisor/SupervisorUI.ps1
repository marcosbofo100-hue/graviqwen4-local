# Interfaz de consola del supervisor de GraviQwen 4 Local.
#
# Muestra los 4 servicios (LLM [Basalt o llama-server], backend FastAPI, frontend Vite,
# broker de recursos) en una sola ventana con pestanas conmutables, logs en vivo y teclas de control:
#
#   1/2/3/4 -> cambiar de pestana (servicio)
#   E      -> alternar motor LLM entre Basalt (RTX 50) y llama-server (GGUF)
#   R      -> reiniciar el servicio de la pestana activa
#   S      -> parar el servicio de la pestana activa
#   I      -> iniciar el servicio de la pestana activa
#   A      -> iniciar/parar TODOS los servicios
#   H      -> abrir la URL del frontend en el navegador
#   Q      -> salir (para todos los servicios y cierra)
#
# Uso:  powershell -ExecutionPolicy Bypass -File scripts\supervisor\SupervisorUI.ps1 [-Engine basalt|llama]
#       (o directamente desde Lanzar_Qwen4_Local.bat)

param(
    [switch]$NoAutoStart,   # No arrancar servicios automaticamente al abrir
    [ValidateSet("", "basalt", "llama", "remote")]
    [string]$Engine = "",   # Preseleccionar motor sin mostrar el menu inicial
    [switch]$AllowLan       # Exponer Basalt en 0.0.0.0:8080 con API Key para clientes remotos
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

    $modelsRoot = if ($env:QWEN4_MODELS_DIR) { $env:QWEN4_MODELS_DIR } else { "C:\models" }
    $hasPack = $false
    foreach ($dir in @((Join-Path $modelsRoot "basalt"), $modelsRoot)) {
        if (Test-Path $dir) {
            $pack = Get-ChildItem $dir -Filter "*.basalt" -File -ErrorAction SilentlyContinue | Select-Object -First 1
            if ($pack) { $hasPack = $true; break }
        }
    }
    return [PSCustomObject]@{
        Ready   = ($hasExe -and $hasPack)
        HasExe  = $hasExe
        HasPack = $hasPack
    }
}

$gpuInfo = Get-LocalGpuSummary
$basaltStatus = Test-BasaltReady

function Select-InitialEngine {
    param([string]$Requested)
    if ($Requested -in @("basalt", "llama", "remote")) {
        return $Requested
    }
    $recommended = if ($gpuInfo.IsBlackwell -and $basaltStatus.Ready) { "basalt" } else { "llama" }
    if ([Console]::IsInputRedirected) {
        return $recommended
    }

    try { Clear-Host } catch {}
    Write-Host "===============================================================================" -ForegroundColor Cyan
    Write-Host "  GraviQwen 4 Local - Seleccion de Motor LLM" -ForegroundColor Cyan
    Write-Host "===============================================================================" -ForegroundColor Cyan
    $vramLabel = if ($gpuInfo.VramMiB -gt 0) { " ($([Math]::Round($gpuInfo.VramMiB / 1024, 1)) GB VRAM)" } else { "" }
    $archTag = if ($gpuInfo.IsBlackwell) { " [NVIDIA Blackwell / RTX 50]" } elseif ($gpuInfo.ComputeCap -gt 0) { " [Compute $($gpuInfo.ComputeCap)]" } else { "" }
    Write-Host ("  GPU detectada : {0}{1}{2}" -f $gpuInfo.Name, $vramLabel, $archTag) -ForegroundColor White

    if ($gpuInfo.IsBlackwell) {
        if ($basaltStatus.Ready) {
            Write-Host "  Sugerencia    : Usa Basalt para aprovechar Tensor Cores NVFP4 + DFlash 2 de tu RTX 50 (~5-7x mas rapido)." -ForegroundColor Green
        } else {
            Write-Host "  Sugerencia    : Tienes una RTX 50 compatible con Basalt, pero falta instalar basalt.exe o el pack .basalt." -ForegroundColor Yellow
        }
    } else {
        Write-Host "  Sugerencia    : Usa llama.cpp (Basalt requiere GPU NVIDIA serie RTX 50 / Blackwell)." -ForegroundColor Yellow
    }

    Write-Host ""
    $bTag = if ($gpuInfo.IsBlackwell -and $basaltStatus.Ready) { " (Recomendado - RTX 50)" } elseif (-not $basaltStatus.Ready) { " (Requiere instalar Basalt + .basalt)" } else { " (Solo RTX 50 / Blackwell)" }
    $lTag = if ($recommended -eq "llama") { " (Recomendado)" } else { "" }

    Write-Host ("  [1] Basalt{0}" -f $bTag) -ForegroundColor $(if ($recommended -eq "basalt") { "Green" } else { "Gray" })
    Write-Host "      Motor nativo Blackwell: NVFP4 calibrado, DFlash 2 y vision dinamica" -ForegroundColor DarkGray
    Write-Host ("  [2] llama.cpp / llama-server{0}" -f $lTag) -ForegroundColor $(if ($recommended -eq "llama") { "Green" } else { "Gray" })
    Write-Host "      Motor universal GGUF (UD-Q6_K_XL / Q4_K_M / etc.) para cualquier GPU o CPU" -ForegroundColor DarkGray
    Write-Host "  [3] Cliente remoto (sin GPU local)" -ForegroundColor Cyan
    Write-Host "      Conecta esta PC al servidor Basalt/llama de tu equipo principal (LAN o Tailscale)" -ForegroundColor DarkGray
    Write-Host ""
    $defaultNum = if ($recommended -eq "basalt") { "1" } else { "2" }
    Write-Host ("Elige motor [1/2/3] o pulsa Enter para usar [{0}] ({1}): " -f $defaultNum, $recommended) -ForegroundColor Cyan -NoNewline

    while ($true) {
        $k = [Console]::ReadKey($true)
        if ($k.Key -eq [ConsoleKey]::Enter) {
            Write-Host $defaultNum -ForegroundColor Green
            return $recommended
        }
        if ($k.KeyChar -eq '1') {
            Write-Host "1" -ForegroundColor Green
            if (-not $basaltStatus.Ready) {
                Write-Host ""
                Write-Host "  AVISO: Basalt no esta completo en este equipo (exe=$($basaltStatus.HasExe), pack=$($basaltStatus.HasPack))." -ForegroundColor Yellow
                Write-Host "  Arrancando con llama.cpp para evitar fallos. Instala Basalt en C:\basalt y el .basalt en C:\models\basalt." -ForegroundColor Yellow
                Start-Sleep -Seconds 2
                return "llama"
            }
            return "basalt"
        }
        if ($k.KeyChar -eq '2') {
            Write-Host "2" -ForegroundColor Green
            return "llama"
        }
        if ($k.KeyChar -eq '3') {
            Write-Host "3" -ForegroundColor Green
            return "remote"
        }
    }
}

$activeEngine = Select-InitialEngine -Requested $Engine
$isRemoteMode = ($activeEngine -eq "remote")

# Si el usuario eligio modo servidor LAN en la PC principal, asegurar API key y compartirla con el backend local
if ($AllowLan -and $activeEngine -eq "basalt") {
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
}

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
    if ($Eng -eq "basalt") {
        $lanFlag = if ($AllowLan) { " -AllowLan" } else { "" }
        $lanTag = if ($AllowLan) { " [LAN]" } else { "" }
        return @{
            Description = "Basalt (Qwen4 35B NVFP4)$lanTag"
            Block       = [scriptblock]::Create("& '$basaltScript' -Port 8080$lanFlag")
        }
    }
    return @{
        Description = "llama-server (Qwen4 35B GGUF)"
        Block       = [scriptblock]::Create("& '$llamaScript'")
    }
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
        $meta = ""
        if ($svc.IsRunning()) {
            $mins = [int]((Get-Date) - $svc.StartedAt).TotalMinutes
            $pidStr = if ($svc.Proc) { "PID $($svc.Proc.Id), " } else { "" }
            $meta = " (${pidStr}${mins}m)"
        } elseif ($status -eq "EXTERNO (ON)") {
            $extPid = $svc.GetListeningPid()
            if ($extPid -gt 0) { $meta = " (PID $extPid)" }
        }
        Write-PadLine ("{0}[{1}] {2,-8} {3,-32} {4}{5}" -f $marker, ($i + 1), $svc.Name, $svc.Description, $status, $meta) $color $WinWidth
    }
    Write-PadLine "-------------------------------------------------------------------------------" "DarkGray" $WinWidth
    $helpBar = if ($isRemoteMode) {
        "  1/2 pestana | R reiniciar | S parar | I iniciar | A todos | H web | Q salir"
    } else {
        "  1/2/3/4 pestana | E motor | R reiniciar | S parar | I iniciar | A todos | H web | Q salir"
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
    $nextEngine = if ($script:activeEngine -eq "basalt") { "llama" } else { "basalt" }
    if ($nextEngine -eq "basalt") {
        $st = Test-BasaltReady
        if (-not $st.Ready) {
            Write-Host "No se puede cambiar a Basalt: falta basalt.exe o archivo .basalt." -ForegroundColor Red
            Start-Sleep -Milliseconds 1200
            return
        }
    }
    $llmSvc = $services[0]
    $wasRunning = $llmSvc.IsRunning()
    Write-Host ("Cambiando motor LLM: {0} -> {1}..." -f $script:activeEngine, $nextEngine) -ForegroundColor Cyan
    $llmSvc.Stop()
    Start-Sleep -Milliseconds 700

    $script:activeEngine = $nextEngine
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