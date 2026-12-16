@echo off
setlocal
py -3 -IB "%~dp0tools\stage.py" start
if errorlevel 1 pause
endlocal
