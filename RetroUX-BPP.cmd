@echo off
rem Start RetroUX-BPP. Double-click this file.
rem The first time (or when FCEUX or the ROM is missing) a setup window asks for them.
rem Uses the Python in runtime\python only. Nothing is installed into Windows.
rem ASCII only and CRLF on purpose (cmd.exe reads .cmd files in the ANSI code page).
call "%~dp0scripts\ui.cmd" %*
