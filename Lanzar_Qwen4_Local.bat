@echo off
setlocal
set "ROOT=%~dp0"
if "%ROOT:~-1%"=="\" set "ROOT=%ROOT:~0,-1%"

rem === Lanzador unificado de GraviQwen 4 Local (Muse / Qwen4 / Mistral / llama.cpp / LAN / Remoto) ===
rem === Uso: Lanzar_Qwen4_Local.bat                   -> menu interactivo (Muse [Basalt] default)   ===
rem ===      Lanzar_Qwen4_Local.bat Muse [LAN]        -> Muse Glimmer 1.5 [Basalt] (recomendado)    ===
rem ===      Lanzar_Qwen4_Local.bat Qwen4 [LAN]       -> Qwen 4 35B-A3B [Basalt]                    ===
rem ===      Lanzar_Qwen4_Local.bat Basalt [LAN]      -> alias de Qwen 4 [Basalt]                   ===
rem ===      Lanzar_Qwen4_Local.bat Mistral [LAN]     -> Mistral 5 Nano 95B [Basalt]                ===
rem ===      Lanzar_Qwen4_Local.bat Llama [LAN]       -> Qwen 4 [llama.cpp] (modo compatible)       ===
rem ===      Lanzar_Qwen4_Local.bat LAN               -> menu interactivo con red LAN ON            ===
rem ===      Lanzar_Qwen4_Local.bat Remoto [-Reconfigure] -> conectar a otra PC                     ===
rem ===      Lanzar_Qwen4_Local.bat Legacy            -> 3 pestanas (estilo antiguo)                ===

set "ENGINE_ARG="
set "LAN_ARG="
set "RECONF_ARG="
set "IS_LEGACY=0"

:parse_args
if "%~1"=="" goto :args_done
if /I "%~1"=="Legacy"      set "IS_LEGACY=1"
if /I "%~1"=="Basalt"      set "ENGINE_ARG=-Engine basalt"
if /I "%~1"=="Qwen4"       set "ENGINE_ARG=-Engine basalt"
if /I "%~1"=="Muse"        set "ENGINE_ARG=-Engine basalt-muse"
if /I "%~1"=="BasaltMuse"  set "ENGINE_ARG=-Engine basalt-muse"
if /I "%~1"=="Mistral"     set "ENGINE_ARG=-Engine basalt-mistral"
if /I "%~1"=="BasaltMistral" set "ENGINE_ARG=-Engine basalt-mistral"
if /I "%~1"=="Llama"       set "ENGINE_ARG=-Engine llama"
if /I "%~1"=="Remoto"      set "ENGINE_ARG=-Engine remote"
if /I "%~1"=="Remote"      set "ENGINE_ARG=-Engine remote"
if /I "%~1"=="LAN"         set "LAN_ARG=-AllowLan"
if /I "%~1"=="-AllowLan"   set "LAN_ARG=-AllowLan"
if /I "%~1"=="--lan"       set "LAN_ARG=-AllowLan"
if /I "%~1"=="-Reconfigure" set "RECONF_ARG=-Reconfigure"
if /I "%~1"=="--reconfigure" set "RECONF_ARG=-Reconfigure"
shift
goto :parse_args

:args_done
if "%IS_LEGACY%"=="1" goto :legacy

set "WIN_TITLE=GraviQwen 4 Panel"
if not "%LAN_ARG%"=="" set "WIN_TITLE=GraviQwen 4 Panel (Servidor LAN)"

start "%WIN_TITLE%" /D "%ROOT%" powershell -NoExit -NoProfile -ExecutionPolicy Bypass -File "%ROOT%\scripts\supervisor\SupervisorUI.ps1" %ENGINE_ARG% %LAN_ARG% %RECONF_ARG%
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
