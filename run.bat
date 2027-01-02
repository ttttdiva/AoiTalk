@echo off
chcp 65001 >nul
setlocal
title AoiTalk launcher (run.bat) - starting
cd /d "%~dp0"
if exist "%LOCALAPPDATA%\AoiTalk\supervisor\settings.json" (
    "%~dp0venv\Scripts\python.exe" "%~dp0scripts\windows_supervisor.py" --is-configured
    if not errorlevel 1 (
        "%~dp0venv\Scripts\python.exe" -u "%~dp0scripts\windows_supervisor.py" --request-backend
        exit /b
    )
)
rem Leave profile, branding and ports to the process environment and main.py.
if not defined AOITALK_SKIP_CADDY set "AOITALK_SKIP_CADDY=true"
set "AOITALK_HEADLESS=false"
set "AOITALK_LAUNCH_SOURCE=run.bat"
set "AOITALK_PYTHON=%~dp0venv\Scripts\python.exe"
if not exist "%AOITALK_PYTHON%" (
    echo Python virtual environment not found: %AOITALK_PYTHON%
    pause
    exit /b 1
)
set "AOITALK_PYTHON_HOME="
for /f "tokens=1,* delims==" %%A in ('findstr /b /c:"home =" "%~dp0venv\pyvenv.cfg" 2^>nul') do set "AOITALK_PYTHON_HOME=%%B"
for /f "tokens=* delims= " %%A in ("%AOITALK_PYTHON_HOME%") do set "AOITALK_PYTHON_HOME=%%A"
set "AOITALK_PYTHONW=%AOITALK_PYTHON_HOME%\pythonw.exe"
if not exist "%AOITALK_PYTHONW%" (
    echo Python GUI runtime not found: %AOITALK_PYTHONW%
    pause
    exit /b 1
)
"%AOITALK_PYTHONW%" "%~dp0scripts\ensure_visible_console.py" "%~f0" %*
set "AOITALK_CONSOLE_CHECK_EXIT=%ERRORLEVEL%"
if "%AOITALK_CONSOLE_CHECK_EXIT%"=="10" exit /b 0
if not "%AOITALK_CONSOLE_CHECK_EXIT%"=="0" (
    echo Visible AoiTalk console could not be started.
    pause
    exit /b 1
)
echo Python実行環境を確認しています...
"%AOITALK_PYTHON%" scripts\python_312_gate.py --print-executable
if errorlevel 1 (
    echo Python 3.12以上の仮想環境が必要です。setup.batでvenvを再作成してください。
    pause
    exit /b 1
)
rem The Gateway owns its handoff registry. Never overwrite it on launch or restart.
if not exist ".env" (
    echo [警告] .envが見つかりません。必要な設定を確認してください。
)
set AOITALK_WEB_AUTO_OPEN=false
echo AoiTalkを起動しています。
call "%~dp0run_plugin.bat"
set "AOITALK_PLUGIN_LAUNCH_EXIT=%ERRORLEVEL%"
if not "%AOITALK_PLUGIN_LAUNCH_EXIT%"=="0" if not "%AOITALK_PLUGIN_LAUNCH_EXIT%"=="2" echo [警告] AoiTalk Pluginの起動に失敗しました（終了コード %AOITALK_PLUGIN_LAUNCH_EXIT%）。AoiTalk本体は続けて起動します。

:start
if not exist "data" mkdir "data" >nul 2>&1
> "data\launcher-generation.txt" echo %RANDOM%-%RANDOM%-%DATE%-%TIME%
"%AOITALK_PYTHON%" main.py
set "AOITALK_EXIT_CODE=%ERRORLEVEL%"
if "%AOITALK_EXIT_CODE%"=="42" (
    echo.
    echo === Restarting AoiTalk ===
    echo.
    goto start
)
if not "%AOITALK_EXIT_CODE%"=="0" (
    echo.
    echo AoiTalkが終了コード %AOITALK_EXIT_CODE% で終了しました。上のエラーを確認してください。
    pause
)
exit /b %AOITALK_EXIT_CODE%
