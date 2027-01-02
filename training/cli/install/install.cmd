@echo off
setlocal
set "PS_EXE=powershell"
where pwsh >nul 2>&1 && set "PS_EXE=pwsh"
where %PS_EXE% >nul 2>&1 || set "PS_EXE=%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe"
"%PS_EXE%" -NoProfile -ExecutionPolicy Bypass -File "%~dp0install.ps1" %*
exit /b %ERRORLEVEL%
