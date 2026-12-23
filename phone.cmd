@echo off
rem phone <command> [args] from PowerShell or cmd (see: phone help)
rem phonec.py sends `phone live ...` straight to the running service; everything else runs phone.py
setlocal
set PYTHONIOENCODING=utf-8
"%~dp0.venv\Scripts\python.exe" -S "%~dp0phonec.py" %*
