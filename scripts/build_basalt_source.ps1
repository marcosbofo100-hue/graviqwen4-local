<#
.SYNOPSIS
Compila jesdga95/basalt desde main en Windows x64 (MSVC + Ninja + CUDA 13) y genera un paquete listo en C:\basalt\.

.DESCRIPTION
Script reproducible para compilar Basalt desde codigo fuente con soporte para los ultimos commits de main
(por ejemplo STQ denso para Muse Glimmer 1.5, nuevos modelos o mejoras de rendimiento) antes de que salga
el siguiente release oficial precompilado.

Requisitos previos (instalables una sola vez via winget, en este orden):
  1. winget install --id Kitware.CMake --exact
  2. winget install --id Ninja-build.Ninja --exact
  3. winget install --id Microsoft.VisualStudio.2022.BuildTools --exact --override "--wait --passive --norestart --add Microsoft.VisualStudio.Workload.VCTools --includeRecommended"
  4. winget install --id Nvidia.CUDA --exact   (instalar DESPUES de Visual Studio Build Tools)

.EXAMPLE
powershell -ExecutionPolicy Bypass -File scripts\build_basalt_source.ps1

.EXAMPLE
powershell -ExecutionPolicy Bypass -File scripts\build_basalt_source.ps1 -Models "all" -Clean
#>
param(
    [string]$SourceDir = "C:\basalt\src",
    [string]$InstallRoot = "C:\basalt",
    [string]$Models = "qwen4exp;museglimmer",
    [int]$Jobs = 0,
    [switch]$Clean,
    [switch]$SkipPull,
    [switch]$NoStage
)

$ErrorActionPreference = "Stop"
[Console]::OutputEncoding = [System.Text.Encoding]::UTF8

function Add-ToPathIfExists([string]$Dir) {
    if ($Dir -and (Test-Path $Dir)) {
        $parts = $env:PATH -split ";"
        if ($parts -notcontains $Dir) {
            $env:PATH = "$Dir;$env:PATH"
        }
    }
}

# Refrescar PATH desde el registro de Windows (Machine + User) y rutas comunes tras instalaciones con winget
$regMachinePath = [System.Environment]::GetEnvironmentVariable("Path", "Machine")
$regUserPath = [System.Environment]::GetEnvironmentVariable("Path", "User")
foreach ($p in (($regMachinePath + ";" + $regUserPath) -split ";")) {
    Add-ToPathIfExists $p.Trim()
}
Add-ToPathIfExists "C:\Program Files\CMake\bin"
Add-ToPathIfExists (Join-Path $env:LOCALAPPDATA "Microsoft\WinGet\Links")
Add-ToPathIfExists (Join-Path $env:USERPROFILE ".local\bin")

# Detectar CUDA Toolkit 13.x mas reciente
$cudaBase = "C:\Program Files\NVIDIA GPU Computing Toolkit\CUDA"
$cudaDir = ""
if ($env:CUDA_PATH -and (Test-Path (Join-Path $env:CUDA_PATH "bin\nvcc.exe"))) {
    $cudaDir = $env:CUDA_PATH
} elseif (Test-Path $cudaBase) {
    $cand = Get-ChildItem $cudaBase -Directory -ErrorAction SilentlyContinue |
        Where-Object { (Test-Path (Join-Path $_.FullName "bin\nvcc.exe")) -or (Test-Path (Join-Path $_.FullName "bin\x64\nvcc.exe")) } |
        Sort-Object Name -Descending |
        Select-Object -First 1
    if ($cand) { $cudaDir = $cand.FullName }
}
if (-not $cudaDir) {
    throw "No se encontro CUDA Toolkit (nvcc.exe) en '$cudaBase'. Instala con: winget install --id Nvidia.CUDA --exact"
}
$env:CUDA_PATH = $cudaDir
Add-ToPathIfExists (Join-Path $cudaDir "bin\x64")
Add-ToPathIfExists (Join-Path $cudaDir "bin")

# Detectar Visual Studio / Build Tools (vcvarsall.bat)
$vswhere = "C:\Program Files (x86)\Microsoft Visual Studio\Installer\vswhere.exe"
if (-not (Test-Path $vswhere)) {
    throw "No se encontro vswhere.exe. Instala Visual Studio 2022 Build Tools (Desktop C++)."
}
$vsInstallPath = (& $vswhere -latest -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath).Trim()
if (-not $vsInstallPath) {
    throw "No se encontro un workload de C++ (VC.Tools.x86.x64) en Visual Studio Build Tools."
}
$vcvars = Join-Path $vsInstallPath "VC\Auxiliary\Build\vcvarsall.bat"
if (-not (Test-Path $vcvars)) {
    throw "No se encontro vcvarsall.bat en '$vcvars'."
}

foreach ($tool in @("git", "cmake", "ninja", "nvcc")) {
    if (-not (Get-Command $tool -ErrorAction SilentlyContinue)) {
        throw "Falta la herramienta requerida '$tool' en PATH."
    }
}

Write-Host "===============================================================================" -ForegroundColor Cyan
Write-Host "  Compilacion de Basalt desde fuente (main)" -ForegroundColor Cyan
Write-Host "===============================================================================" -ForegroundColor Cyan
Write-Host "  VS BuildTools : $vsInstallPath"
Write-Host "  CUDA Toolkit  : $cudaDir"
Write-Host "  Modelos       : $Models"
Write-Host "  Repositorio   : $SourceDir"
Write-Host ""

# 1. Clonar o actualizar jesdga95/basalt
if (-not (Test-Path $InstallRoot)) { New-Item -ItemType Directory -Path $InstallRoot -Force | Out-Null }
if (-not (Test-Path (Join-Path $SourceDir ".git"))) {
    Write-Host "[1/5] Clonando https://github.com/jesdga95/basalt.git en $SourceDir ..." -ForegroundColor Yellow
    & git clone --depth 1 https://github.com/jesdga95/basalt.git $SourceDir
    if ($LASTEXITCODE -ne 0) { throw "git clone fallo ($LASTEXITCODE)." }
} elseif (-not $SkipPull) {
    Write-Host "[1/5] Actualizando $SourceDir (git pull --ff-only) ..." -ForegroundColor Yellow
    & git -C $SourceDir fetch --depth 1 origin main
    & git -C $SourceDir checkout main
    & git -C $SourceDir reset --hard origin/main
    if ($LASTEXITCODE -ne 0) { throw "git update fallo ($LASTEXITCODE)." }
} else {
    Write-Host "[1/5] Usando codigo existente en $SourceDir (-SkipPull)." -ForegroundColor DarkGray
}

$gitSha = (& git -C $SourceDir rev-parse --short HEAD).Trim()
$gitSubject = (& git -C $SourceDir log -1 --pretty=%s).Trim()
Write-Host "  Commit activo : $gitSha - $gitSubject" -ForegroundColor Green

# Extraer version base desde CMakeLists.txt
$cmakeText = Get-Content (Join-Path $SourceDir "CMakeLists.txt") -Raw
$verMatch = [regex]::Match($cmakeText, 'project\(\s*basalt\s+VERSION\s+(\d+)\.(\d+)\.(\d+)')
if ($verMatch.Success) {
    $maj = [int]$verMatch.Groups[1].Value
    $min = [int]$verMatch.Groups[2].Value
    $pat = [int]$verMatch.Groups[3].Value
    $stagedVer = "v{0}.{1}.{2}-dev-{3}" -f $maj, $min, ($pat + 1), $gitSha
} else {
    $stagedVer = "v0.10.1-dev-$gitSha"
}

$buildDir = Join-Path $SourceDir "build-ninja-release"
if ($Clean -and (Test-Path $buildDir)) {
    Write-Host "[2/5] Limpiando carpeta de build previa: $buildDir ..." -ForegroundColor Yellow
    Remove-Item -Path $buildDir -Recurse -Force
}

$effJobs = if ($Jobs -gt 0) { $Jobs } else { [Environment]::ProcessorCount }

# 2. Configurar y compilar con entorno MSVC x64 + Ninja
Write-Host "[2/5] Configurando CMake (Ninja, Release, sm_120, BASALT_MODELS=$Models) ..." -ForegroundColor Yellow
$nvccPath = ((Get-Command nvcc).Source) -replace '\\', '/'
$cmdConfigure = @"
call "$vcvars" x64 >nul && cmake -S "$SourceDir" -B "$buildDir" -G Ninja -DCMAKE_BUILD_TYPE=Release -DCMAKE_CUDA_COMPILER="$nvccPath" -DBASALT_MODELS="$Models" -DBUILD_TESTING=OFF
"@
& cmd.exe /d /c $cmdConfigure
if ($LASTEXITCODE -ne 0) { throw "CMake configure fallo con codigo $LASTEXITCODE." }

Write-Host "[3/5] Compilando Basalt con $effJobs hilos (Ninja) ..." -ForegroundColor Yellow
$sw = [System.Diagnostics.Stopwatch]::StartNew()
$cmdBuild = @"
call "$vcvars" x64 >nul && cmake --build "$buildDir" --parallel $effJobs
"@
& cmd.exe /d /c $cmdBuild
if ($LASTEXITCODE -ne 0) { throw "CMake build fallo con codigo $LASTEXITCODE." }
$sw.Stop()
Write-Host ("  Compilacion completada en {0:N1} s." -f $sw.Elapsed.TotalSeconds) -ForegroundColor Green

$builtExe = Join-Path $SourceDir "bin\basalt.exe"
if (-not (Test-Path $builtExe)) {
    $altExe = Join-Path $buildDir "bin\basalt.exe"
    if (Test-Path $altExe) { $builtExe = $altExe }
}
if (-not (Test-Path $builtExe)) {
    throw "No se encontro basalt.exe tras la compilacion."
}
$builtBinDir = Split-Path -Parent $builtExe

if ($NoStage) {
    Write-Host "Compilacion lista en $builtBinDir (-NoStage activo)." -ForegroundColor Green
    exit 0
}

# 3. Empaquetar carpeta versionada en C:\basalt\ para deteccion automatica por start_basalt.ps1
$stagedDir = Join-Path $InstallRoot "basalt-${stagedVer}-windows-x64"
Write-Host "[4/5] Instalando build compilado en $stagedDir ..." -ForegroundColor Yellow
if (Test-Path $stagedDir) {
    Remove-Item -Path $stagedDir -Recurse -Force
}
New-Item -ItemType Directory -Path (Join-Path $stagedDir "bin") -Force | Out-Null

# Copiar ejecutables compilados
foreach ($exeName in @("basalt.exe", "basalt-bench.exe", "basalt-vision.exe")) {
    $srcExe = Join-Path $builtBinDir $exeName
    if (Test-Path $srcExe) {
        Copy-Item -Path $srcExe -Destination (Join-Path $stagedDir "bin\$exeName") -Force
    }
}

# Copiar DLLs cuBLAS 13 junto a basalt.exe para portabilidad total
$cublasCandidates = @(
    (Join-Path $cudaDir "bin\x64"),
    (Join-Path $cudaDir "bin"),
    "C:\tools\llama.cpp"
)
foreach ($cdir in $cublasCandidates) {
    if ((Test-Path (Join-Path $cdir "cublas64_13.dll")) -and (Test-Path (Join-Path $cdir "cublasLt64_13.dll"))) {
        Copy-Item (Join-Path $cdir "cublas64_13.dll") (Join-Path $stagedDir "bin\cublas64_13.dll") -Force
        Copy-Item (Join-Path $cdir "cublasLt64_13.dll") (Join-Path $stagedDir "bin\cublasLt64_13.dll") -Force
        break
    }
}

# Copiar servidor Python (serve/, data/, pyproject.toml, uv.lock) y sincronizar .venv
foreach ($item in @("pyproject.toml", "uv.lock", "LICENSE")) {
    $srcItem = Join-Path $SourceDir $item
    if (Test-Path $srcItem) {
        Copy-Item -Path $srcItem -Destination (Join-Path $stagedDir $item) -Force
    }
}
foreach ($dirName in @("serve", "data", "tools")) {
    $srcSub = Join-Path $SourceDir $dirName
    if (Test-Path $srcSub) {
        Copy-Item -Path $srcSub -Destination (Join-Path $stagedDir $dirName) -Recurse -Force
    }
}

$uvCmd = Get-Command uv -ErrorAction SilentlyContinue
if ($uvCmd -and (Test-Path (Join-Path $stagedDir "pyproject.toml"))) {
    Write-Host "  Sincronizando entorno Python (.venv) con uv sync ..." -ForegroundColor DarkGray
    & $uvCmd.Source sync --directory $stagedDir
    if ($LASTEXITCODE -ne 0) { throw "uv sync fallo en $stagedDir ($LASTEXITCODE)." }
}

# 4. Verificar version y diagnostico hardware
Write-Host "[5/5] Verificando basalt.exe --version y basalt.exe doctor ..." -ForegroundColor Yellow
$finalExe = Join-Path $stagedDir "bin\basalt.exe"
& $finalExe --version
& $finalExe doctor
if ($LASTEXITCODE -ne 0) { throw "basalt.exe doctor reporto errores ($LASTEXITCODE)." }

Write-Host ""
Write-Host "LISTO: Basalt compilado e instalado en $stagedDir" -ForegroundColor Green
Write-Host "       start_basalt.ps1 lo detectara automaticamente por ser superior a v0.10.0." -ForegroundColor Green
