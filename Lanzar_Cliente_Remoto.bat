@echo off
setlocal
set "ROOT=%~dp0"
if "%ROOT:~-1%"=="\" set "ROOT=%ROOT:~0,-1%"

rem === Modo Cliente Remoto: abre GraviQwen 4 ligero en esta PC sin GPU ni modelos       ===
rem === Usa Lanzar_Cliente_Remoto.bat -Reconfigure para cambiar IP/API Key guardadas     ===

set "EXTRA_ARG="
if /I "%~1"=="-Reconfigure" set "EXTRA_ARG=-Reconfigure"
if /I "%~1"=="--reconfigure" set "EXTRA_ARG=-Reconfigure"

start "GraviQwen 4 Cliente Remoto" /D "%ROOT%" powershell -NoExit -NoProfile -ExecutionPolicy Bypass -File "%ROOT%\scripts\start_remote_client.ps1" %EXTRA_ARG%

powershell -NoProfile -Command "$deadline=(Get-Date).AddSeconds(180); while((Get-Date)-lt $deadline){ try { $r=Invoke-WebRequest -UseBasicParsing -Uri 'http://127.0.0.1:5173' -TimeoutSec 2; if($r.StatusCode -eq 200){ Start-Process 'http://127.0.0.1:5173'; break } } catch {}; Start-Sleep -Milliseconds 800 }"
endlocal
