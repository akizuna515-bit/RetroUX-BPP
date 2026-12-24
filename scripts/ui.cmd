@echo off
rem RetroUX-BPP UI. FCEUX top-left, side panel on the right, event log under FCEUX (hidden by default).
rem Starts bpb_ui.launcher: if FCEUX or the ROM is missing it shows the first-time setup window first.
rem Python: the bundled runtime (runtime\python, in the release ZIP) or, from source, work\.venv-ui:
rem   uv venv work/.venv-ui --python 3.12
rem   uv pip install --python work/.venv-ui/Scripts/python.exe "PySide6==6.11.2"
rem ASCII only and CRLF on purpose (cmd.exe reads .cmd files in the ANSI code page).
setlocal
set "PYW=%~dp0..\runtime\python\pythonw.exe"
if not exist "%PYW%" set "PYW=%~dp0..\work\.venv-ui\Scripts\pythonw.exe"
if not exist "%PYW%" goto :no_python
set "PYTHONUTF8=1"
set "QT_PLUGIN_PATH="
set "QT_QPA_PLATFORM_PLUGIN_PATH="
cd /d "%~dp0"
start "" "%PYW%" -X utf8 -m bpb_ui.launcher %*
exit /b 0

:no_python
echo.
echo  RetroUX-BPP could not start: Python was not found.
echo    %~dp0..\runtime\python
echo  Extract the ZIP again and keep the runtime folder.
echo.
pause
exit /b 1
