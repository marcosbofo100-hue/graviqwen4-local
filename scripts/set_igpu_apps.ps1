<#
.SYNOPSIS
Asigna apps de escritorio a la GPU integrada (AMD Radeon, GpuPreference=1;) para liberar VRAM en la RTX 5070 Ti.

.DESCRIPTION
Modifica unicamente HKCU:\Software\Microsoft\DirectX\UserGpuPreferences para aplicaciones de escritorio
(navegador, WebView2, Teams, IDE, terminal, RDP, utilidades), SIN tocar juegos ni preferencias existentes
de alto rendimiento (GpuPreference=2;). Guarda un respaldo en data\gpu_prefs_backup.json para poder revertir.

.EXAMPLE
powershell -ExecutionPolicy Bypass -File scripts\set_igpu_apps.ps1 -DryRun

.EXAMPLE
powershell -ExecutionPolicy Bypass -File scripts\set_igpu_apps.ps1

.EXAMPLE
powershell -ExecutionPolicy Bypass -File scripts\set_igpu_apps.ps1 -Revert
#>
param(
    [switch]$DryRun,
    [switch]$Revert
)

$ErrorActionPreference = "Stop"
$regPath = "HKCU:\Software\Microsoft\DirectX\UserGpuPreferences"
$repoRoot = Split-Path -Parent $PSScriptRoot
$dataDir = Join-Path $repoRoot "data"
$backupFile = Join-Path $dataDir "gpu_prefs_backup.json"

# Nombres de ejecutables de escritorio candidatos (nunca incluir juegos, python, basalt ni llama-server).
$targetExeNames = @(
    "msedge.exe",
    "msedgewebview2.exe",
    "chrome.exe",
    "brave.exe",
    "firefox.exe",
    "ms-teams.exe",
    "Antigravity IDE.exe",
    "Code.exe",
    "WindowsTerminal.exe",
    "mstsc.exe",
    "SnippingTool.exe",
    "PhoneExperienceHost.exe",
    "YourPhoneAppProxyHost.exe",
    "Microsoft.Notes.exe",
    "Notepad.exe",
    "SystemSettings.exe",
    "Docker Desktop.exe",
    "Comfy Desktop.exe",
    "rustdesk.exe",
    "RtkUWP.exe",
    "olk.exe",
    # Componentes del shell de Windows (reiniciables; nunca dwm.exe ni csrss.exe).
    "explorer.exe",
    "ShellHost.exe",
    "SearchHost.exe",
    "StartMenuExperienceHost.exe",
    "ApplicationFrameHost.exe",
    "CrossDeviceResume.exe",
    "CrossDeviceService.exe",
    "Taskmgr.exe",
    "vgtray.exe"
)

if (-not (Test-Path $regPath)) {
    if ($Revert) {
        Write-Host "No existe la clave $regPath. Nada que revertir." -ForegroundColor Yellow
        exit 0
    }
    if (-not $DryRun) {
        New-Item -Path $regPath -Force | Out-Null
    }
}

if ($Revert) {
    if (-not (Test-Path $backupFile)) {
        Write-Host "No se encontro el respaldo en $backupFile. Nada que revertir." -ForegroundColor Yellow
        exit 1
    }
    $backup = Get-Content $backupFile -Raw | ConvertFrom-Json
    $restored = 0
    $removed = 0
    foreach ($entry in $backup.entries) {
        $exe = [string]$entry.Path
        if (-not $exe) { continue }
        if ($null -eq $entry.PreviousValue) {
            if (Get-ItemProperty -Path $regPath -Name $exe -ErrorAction SilentlyContinue) {
                if ($DryRun) {
                    Write-Host "[DryRun] Quitar: $exe" -ForegroundColor DarkGray
                } else {
                    Remove-ItemProperty -Path $regPath -Name $exe -ErrorAction SilentlyContinue
                }
                $removed++
            }
        } else {
            if ($DryRun) {
                Write-Host "[DryRun] Restaurar: $exe -> $($entry.PreviousValue)" -ForegroundColor DarkGray
            } else {
                Set-ItemProperty -Path $regPath -Name $exe -Value ([string]$entry.PreviousValue) -Type String
            }
            $restored++
        }
    }
    if (-not $DryRun) {
        Remove-Item $backupFile -Force -ErrorAction SilentlyContinue
    }
    Write-Host "Reversion completada: $removed entradas quitadas, $restored restauradas." -ForegroundColor Green
    exit 0
}

# 1) Descubrir rutas reales a partir de procesos GPU activos + rutas conocidas
$foundPaths = New-Object 'System.Collections.Generic.HashSet[string]' ([System.StringComparer]::OrdinalIgnoreCase)
$lowerNames = New-Object 'System.Collections.Generic.HashSet[string]' ([System.StringComparer]::OrdinalIgnoreCase)
foreach ($n in $targetExeNames) { [void]$lowerNames.Add($n) }

try {
    $rawApps = & nvidia-smi --query-compute-apps=process_name --format=csv,noheader 2>$null
    foreach ($line in $rawApps) {
        $p = ([string]$line).Trim()
        if ($p -and (Test-Path $p)) {
            $leaf = [System.IO.Path]::GetFileName($p)
            if ($lowerNames.Contains($leaf)) {
                [void]$foundPaths.Add($p)
            }
        }
    }
} catch {}

# Complementar con navegadores / editores comunes si estan instalados
$knownExtras = @(
    "C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    "C:\Program Files\Google\Chrome\Application\chrome.exe",
    "C:\Program Files\BraveSoftware\Brave-Browser\Application\brave.exe",
    "C:\Program Files\Mozilla Firefox\firefox.exe",
    (Join-Path $env:LOCALAPPDATA "Programs\Antigravity IDE\Antigravity IDE.exe"),
    (Join-Path $env:LOCALAPPDATA "Programs\Microsoft VS Code\Code.exe"),
    "C:\Windows\System32\mstsc.exe",
    "C:\Windows\Explorer.exe",
    "C:\Windows\System32\ShellHost.exe",
    "C:\Windows\System32\ApplicationFrameHost.exe",
    "C:\Windows\System32\Taskmgr.exe",
    "C:\Program Files\Riot Vanguard\vgtray.exe"
)
foreach ($kp in $knownExtras) {
    if ($kp -and (Test-Path $kp)) {
        [void]$foundPaths.Add($kp)
    }
}

$sortedPaths = @($foundPaths | Sort-Object)
if ($sortedPaths.Count -eq 0) {
    Write-Host "No se detectaron aplicaciones de escritorio candidatas." -ForegroundColor Yellow
    exit 0
}

$existingProps = $null
if (Test-Path $regPath) {
    $existingProps = Get-ItemProperty -Path $regPath -ErrorAction SilentlyContinue
}

$backupEntries = @()
$applied = 0
$skippedHighPerf = 0

Write-Host "=== Asignando apps de escritorio a AMD Radeon iGPU (GpuPreference=1;) ===" -ForegroundColor Cyan
foreach ($exe in $sortedPaths) {
    $prevVal = $null
    if ($existingProps -and ($existingProps.PSObject.Properties.Name -contains $exe)) {
        $prevVal = [string]$existingProps.$exe
    }

    # Respetar cualquier configuracion manual de Alto rendimiento (juegos / GPU dedicada).
    if ($prevVal -and $prevVal -match "GpuPreference=2;") {
        Write-Host "  [OMITIDO - Alto rendimiento] $exe" -ForegroundColor DarkYellow
        $skippedHighPerf++
        continue
    }

    $backupEntries += [PSCustomObject]@{
        Path          = $exe
        PreviousValue = $prevVal
    }

    if ($prevVal -eq "GpuPreference=1;") {
        Write-Host "  [YA EN iGPU] $exe" -ForegroundColor DarkGray
        continue
    }

    if ($DryRun) {
        Write-Host "  [DryRun] Set GpuPreference=1; -> $exe" -ForegroundColor Gray
    } else {
        Set-ItemProperty -Path $regPath -Name $exe -Value "GpuPreference=1;" -Type String
        Write-Host "  [OK -> iGPU] $exe" -ForegroundColor Green
    }
    $applied++
}

if (-not $DryRun -and $backupEntries.Count -gt 0) {
    if (-not (Test-Path $dataDir)) {
        New-Item -ItemType Directory -Path $dataDir -Force | Out-Null
    }
    $mergedEntries = @()
    if (Test-Path $backupFile) {
        try {
            $existingBackup = Get-Content $backupFile -Raw | ConvertFrom-Json
            if ($existingBackup.Entries) {
                $mergedEntries = @($existingBackup.Entries)
            }
        } catch {}
    }
    $knownPaths = New-Object 'System.Collections.Generic.HashSet[string]' ([System.StringComparer]::OrdinalIgnoreCase)
    foreach ($entry in $mergedEntries) {
        if ($entry.Path) { [void]$knownPaths.Add([string]$entry.Path) }
    }
    foreach ($entry in $backupEntries) {
        if (-not $knownPaths.Contains([string]$entry.Path)) {
            $mergedEntries += $entry
            [void]$knownPaths.Add([string]$entry.Path)
        }
    }
    $payload = [PSCustomObject]@{
        CreatedAt = (Get-Date).ToString("o")
        Entries   = $mergedEntries
    }
    $payload | ConvertTo-Json -Depth 4 | Set-Content -Path $backupFile -Encoding UTF8
    Write-Host "Respaldo guardado en: $backupFile" -ForegroundColor DarkGray
}

Write-Host ""
Write-Host ("Resumen: {0} asignadas a iGPU, {1} omitidas (alto rendimiento)." -f $applied, $skippedHighPerf) -ForegroundColor Cyan
if (-not $DryRun) {
    Write-Host "Nota: reinicia Edge, Teams, Antigravity IDE y Terminal para que Windows las mueva a la AMD Radeon." -ForegroundColor Yellow
    Write-Host "Para revertir en cualquier momento:" -ForegroundColor DarkGray
    Write-Host "  powershell -ExecutionPolicy Bypass -File scripts\set_igpu_apps.ps1 -Revert" -ForegroundColor DarkGray
}
