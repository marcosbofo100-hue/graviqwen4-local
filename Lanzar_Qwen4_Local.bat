@echo off
setlocal
set "ROOT=%~dp0"
if "%ROOT:~-1%"=="\" set "ROOT=%ROOT:~0,-1%"

rem === Modo por defecto: panel de supervision (una sola ventana) ===
rem === Uso: Lanzar_Qwen4_Local.bat          -> panel de servicios   ===
rem ===       Lanzar_Qwen4_Local.bat Legacy   -> 3 pestanas (estilo antiguo) ===

if /I "%~1"=="Legacy" goto :legacy

start "GraviQwen 4 Panel" /D "%ROOT%" powershell -NoExit -NoProfile -ExecutionPolicy Bypass -File "%ROOT%\scripts\supervisor\SupervisorUI.ps1"
goto :open_browser

:legacy
rem === Modo legacy: Windows Terminal con 3 pestanas (o 3 ventanas) ===
where wt >nul 2>&1
if %ERRORLEVEL%==0 (
    start "" wt -w qwen4 ^
        new-tab --title "GraviQwen 4 LLM" -d "%ROOT%" powershell -NoExit -NoProfile -ExecutionPolicy Bypass -File "%ROOT%\scripts\start_llama.ps1" ; ^
        new-tab --title "GraviQwen 4 Backend" -d "%ROOT%" powershell -NoExit -NoProfile -ExecutionPolicy Bypass -File "%ROOT%\scripts\start_backend.ps1" -NoReload ; ^
        new-tab --title "GraviQwen 4 Frontend" -d "%ROOT%" powershell -NoExit -NoProfile -ExecutionPolicy Bypass -File "%ROOT%\scripts\start_frontend.ps1"
) else (
    start "GraviQwen 4 LLM" /D "%ROOT%" powershell -NoExit -NoProfile -ExecutionPolicy Bypass -File "%ROOT%\scripts\start_llama.ps1"
    start "GraviQwen 4 Backend" /D "%ROOT%" powershell -NoExit -NoProfile -ExecutionPolicy Bypass -File "%ROOT%\scripts\start_backend.ps1" -NoReload
    start "GraviQwen 4 Frontend" /D "%ROOT%" powershell -NoExit -NoProfile -ExecutionPolicy Bypass -File "%ROOT%\scripts\start_frontend.ps1"
)

:open_browser
rem === Esperar a que el frontend responda y abrir el navegador ===
powershell -NoProfile -Command "$deadline=(Get-Date).AddSeconds(25); while((Get-Date)-lt $deadline){ try { $r=Invoke-WebRequest -UseBasicParsing -Uri 'http://127.0.0.1:5173' -TimeoutSec 2; if($r.StatusCode -eq 200){ break } } catch {}; Start-Sleep -Milliseconds 700 }; Start-Process 'http://127.0.0.1:5173'"
endlocal