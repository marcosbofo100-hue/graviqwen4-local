@echo off
setlocal
set "ROOT=%~dp0"
if "%ROOT:~-1%"=="\" set "ROOT=%ROOT:~0,-1%"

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

powershell -NoProfile -Command "$deadline=(Get-Date).AddSeconds(25); while((Get-Date)-lt $deadline){ try { $r=Invoke-WebRequest -UseBasicParsing -Uri 'http://127.0.0.1:5173' -TimeoutSec 2; if($r.StatusCode -eq 200){ break } } catch {}; Start-Sleep -Milliseconds 700 }; Start-Process 'http://127.0.0.1:5173'"
endlocal
