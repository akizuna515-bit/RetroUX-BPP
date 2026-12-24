@echo off
rem RetroUX-BPP setup window: choose FCEUX (fceux-2.6.6-win64.zip or fceux64.exe) and the game ROM again.
rem Saves are not deleted. After setup the game starts.
call "%~dp0scripts\ui.cmd" --setup %*
