@echo off
REM Avvia la dashboard raggiungibile dal telefono tramite Tailscale (rete privata solo tua).
REM Requisiti: Tailscale installato e acceso sul PC e sul telefono, con lo stesso account.
cd /d "%~dp0"
set TSIP=
for /f %%i in ('tailscale ip -4') do set TSIP=%%i
if "%TSIP%"=="" (
  echo Tailscale non risulta attivo: aprilo e accedi, poi riprova.
  pause
  exit /b 1
)
echo.
echo Dal telefono (con Tailscale acceso) apri:  http://%TSIP%:8501
echo.
python -m streamlit run dashboard/app.py --server.address %TSIP%
pause
