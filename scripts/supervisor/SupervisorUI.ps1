# Interfaz de consola del supervisor de GraviQwen 4 Local.
#
# Muestra los 3 servicios (llama-server, backend FastAPI, frontend Vite) en una
# sola ventana con pestanas conmutables, logs en vivo y teclas de control:
#
#   1/2/3  -> cambiar de pestana (servicio)
#   R      -> reiniciar el servicio de la pestana activa
#   S      -> parar el servicio de la pestana activa
#   I      -> iniciar el servicio de la pestana activa
#   A      -> iniciar/parar TODOS los servicios
#   H      -> abrir la URL del frontend en el navegador
#   Q      -> salir (para todos los servicios y cierra)
#
# Uso:  powershell -ExecutionPolicy Bypass -File scripts\supervisor\SupervisorUI.ps1
#       (o directamente desde Lanzar_Qwen4_Local.bat)

param(
    [switch]$NoAutoStart   # No arrancar servicios automaticamente al abrir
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
# Definicion de servicios
# ---------------------------------------------------------------------------
# Los scriptblocks se serializan por texto (ToString) para pasarlos al wrapper,
# asi que las rutas deben quedar embebidas como literales.
$llamaScript = (Join-Path $scriptsDir "start_llama.ps1") -replace "'", "''"
$backendScript = (Join-Path $scriptsDir "start_backend.ps1") -replace "'", "''"
$frontendScript = (Join-Path $scriptsDir "start_frontend.ps1") -replace "'", "''"

$blocks = @(
    [scriptblock]::Create("& '$llamaScript'"),
    [scriptblock]::Create("& '$backendScript' -NoReload"),
    [scriptblock]::Create("& '$frontendScript'")
)

$logDir = Join-Path $root "logs"

$services = @(
    [ServiceRunner]::new("LLM", "llama-server (Qwen4 35B)", "http://127.0.0.1:8080/health", $blocks[0]),
    [ServiceRunner]::new("Backend", "FastAPI orquestador", "http://127.0.0.1:8000/docs", $blocks[1]),
    [ServiceRunner]::new("Frontend", "Vite React (LAN 0.0.0.0:5173)", "http://127.0.0.1:5173", $blocks[2])
)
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
    Write-PadLine "  1/2/3 pestana | R reiniciar | S parar | I iniciar | A todos | H web | Q salir" "Gray" $WinWidth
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
    Write-Host "Iniciando los 3 servicios..." -ForegroundColor Green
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
                "1" { $selected = 0 }
                "2" { $selected = 1 }
                "3" { $selected = 2 }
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