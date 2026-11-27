@echo off
REM Avvia la dashboard (doppio clic su questo file)
cd /d "%~dp0"
python -m streamlit run dashboard/app.py
pause
