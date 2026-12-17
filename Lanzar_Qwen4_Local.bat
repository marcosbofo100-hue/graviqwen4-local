@echo off
setlocal
set "ROOT=%~dp0"
if "%ROOT:~-1%"=="\" set "ROOT=%ROOT:~0,-1%"

rem === Modo por defecto: panel de supervision con selector de motor LLM (Basalt / llama.cpp) ===
rem === Uso: Lanzar_Qwen4_Local.bat          -> pregunta motor (sugiere Basalt en RTX 50)      ===
rem ===      Lanzar_Qwen4_Local.bat Basalt   -> inicia directo con Basalt                      ===
rem ===      Lanzar_Qwen4_Local.bat Llama    -> inicia directo con llama-server                ===
rem ===      Lanzar_Qwen4_Local.bat Legacy   -> 3 pestanas (estilo antiguo)                    ===

if /I "%~1"=="Legacy" goto :legacy

set "ENGINE_ARG="
if /I "%~1"=="Basalt" set "ENGINE_ARG=-Engine basalt"
if /I "%~1"=="Llama"  set "ENGINE_ARG=-Engine llama"

start "GraviQwen 4 Panel" /D "%ROOT%" powershell -NoExit -NoProfile -ExecutionPolicy Bypass -File "%ROOT%\scripts\supervisor\SupervisorUI.ps1" %ENGINE_ARG%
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
rem === Esperar a que el frontend responda (dando margen al selector de motor) y abrir el navegador ===
powershell -NoProfile -Command "$deadline=(Get-Date).AddSeconds(90); while((Get-Date)-lt $deadline){ try { $r=Invoke-WebRequest -UseBasicParsing -Uri 'http://127.0.0.1:5173' -TimeoutSec 2; if($r.StatusCode -eq 200){ Start-Process 'http://127.0.0.1:5173'; break } } catch {}; Start-Sleep -Milliseconds 700 }"
endlocal