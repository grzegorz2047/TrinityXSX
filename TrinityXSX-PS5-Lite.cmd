@echo off
setlocal
rem Start a new local editor window without third-party language servers.
where.exe code.cmd >nul 2>nul
if errorlevel 1 (
    echo VS Code CLI missing. Add the VS Code bin directory to PATH.
    pause
    exit /b 1
)
code.cmd --new-window --disable-extensions "%~dp0TrinityXSX-PS5.code-workspace"
