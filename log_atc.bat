@echo off
rem Double-click to open the ATC cause log in your browser.
cd /d "%~dp0"
python -m streamlit run atc_log.py
if errorlevel 1 pause
