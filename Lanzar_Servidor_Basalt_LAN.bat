@echo off
setlocal
set "ROOT=%~dp0"
if "%ROOT:~-1%"=="\" set "ROOT=%ROOT:~0,-1%"

rem === Arranca GraviQwen 4 Local exponiendo Basalt en 0.0.0.0:8080 con API Key automatica ===
rem === para que otras laptops/PCs se conecten usando Lanzar_Cliente_Remoto.bat             ===

start "GraviQwen 4 Panel (Servidor LAN)" /D "%ROOT%" powershell -NoExit -NoProfile -ExecutionPolicy Bypass -File "%ROOT%\scripts\supervisor\SupervisorUI.ps1" -Engine basalt -AllowLan

powershell -NoProfile -Command "$deadline=(Get-Date).AddSeconds(90); while((Get-Date)-lt $deadline){ try { $r=Invoke-WebRequest -UseBasicParsing -Uri 'http://127.0.0.1:5173' -TimeoutSec 2; if($r.StatusCode -eq 200){ Start-Process 'http://127.0.0.1:5173'; break } } catch {}; Start-Sleep -Milliseconds 700 }"
endlocal
