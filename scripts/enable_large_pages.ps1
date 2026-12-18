<#
.SYNOPSIS
Habilita el privilegio de Windows "Bloquear paginas en memoria" (SeLockMemoryPrivilege)
para el usuario actual, permitiendo a Basalt usar Large Pages (2 MB) en la tabla PLE
n-gram de 10.73 GiB en lugar de paginas de 4 KB (evita VirtualAlloc error 1314).

.DESCRIPTION
Requiere ejecutarse como Administrador. Tras aplicarlo, cierra sesion en Windows o
reinicia el equipo para que el token de seguridad tome efecto.
#>

$ErrorActionPreference = "Stop"

$identity = [Security.Principal.WindowsIdentity]::GetCurrent()
$principal = New-Object Security.Principal.WindowsPrincipal($identity)
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
    Write-Host "Este script necesita ejecutarse como Administrador." -ForegroundColor Yellow
    Write-Host "Abre PowerShell como Administrador y ejecuta:" -ForegroundColor Cyan
    Write-Host "  powershell -ExecutionPolicy Bypass -File `"$PSCommandPath`"" -ForegroundColor White
    exit 1
}

$targetUser = if ($args.Count -gt 0 -and $args[0]) { $args[0] } else { $identity.Name }
$sid = (New-Object System.Security.Principal.NTAccount($targetUser)).Translate([System.Security.Principal.SecurityIdentifier]).Value
$sidEntry = "*$sid"

$tmpDir = Join-Path $env:TEMP ("basalt_lp_" + [guid]::NewGuid().ToString("N"))
New-Item -ItemType Directory -Path $tmpDir -Force | Out-Null
$exportInf = Join-Path $tmpDir "secpol_export.inf"
$applyInf = Join-Path $tmpDir "secpol_apply.inf"
$sdb = Join-Path $tmpDir "secpol.sdb"

try {
    Write-Host "Exportando politica de privilegios actual..." -ForegroundColor Cyan
    secedit /export /cfg $exportInf /areas USER_RIGHTS | Out-Null
    if ($LASTEXITCODE -ne 0) {
        throw "secedit /export fallo con codigo $LASTEXITCODE"
    }

    $lines = Get-Content $exportInf
    $existingLine = $lines | Where-Object { $_ -match "^SeLockMemoryPrivilege\s*=" } | Select-Object -First 1
    if ($existingLine) {
        $rhs = ($existingLine -split "=", 2)[1].Trim()
        $entries = @($rhs -split "," | ForEach-Object { $_.Trim() } | Where-Object { $_ })
        if ($entries -contains $sidEntry -or $entries -contains $targetUser) {
            Write-Host "SeLockMemoryPrivilege ya esta habilitado para $targetUser ($sidEntry)." -ForegroundColor Green
            Write-Host "Si Basalt aun reporta error 1314, cierra sesion o reinicia Windows." -ForegroundColor Gray
            exit 0
        }
        $entries += $sidEntry
        $newValue = $entries -join ","
    } else {
        $newValue = $sidEntry
    }

    $infBody = @"
[Unicode]
Unicode=yes
[Version]
signature="`$CHICAGO`$"
Revision=1
[Privilege Rights]
SeLockMemoryPrivilege = $newValue
"@
    [System.IO.File]::WriteAllText($applyInf, $infBody, [System.Text.Encoding]::Unicode)

    Write-Host "Concediendo SeLockMemoryPrivilege (Large Pages 2 MB) a $targetUser..." -ForegroundColor Cyan
    secedit /configure /db $sdb /cfg $applyInf /areas USER_RIGHTS | Out-Null
    if ($LASTEXITCODE -ne 0) {
        throw "secedit /configure fallo con codigo $LASTEXITCODE"
    }

    Write-Host "Listo. Large Pages habilitado para $targetUser." -ForegroundColor Green
    Write-Host "IMPORTANTE: Cierra sesion en Windows o reinicia el equipo para que Basalt use paginas de 2 MB." -ForegroundColor Yellow
} finally {
    if (Test-Path $tmpDir) {
        Remove-Item -Path $tmpDir -Recurse -Force -ErrorAction SilentlyContinue
    }
}
