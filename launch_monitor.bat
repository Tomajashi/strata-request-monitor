@echo off
setlocal
set "PY=C:\Users\toma\Strata\terminal\.venv\Scripts\pythonw.exe"
if not exist "%PY%" set "PY=pythonw.exe"
start "" "%PY%" "%~dp0monitor.py" %*
