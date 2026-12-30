@echo off
setlocal
set ELECTRON_RUN_AS_NODE=1
"%~dp0Super Clip.exe" "%~dp0resources\app\src\host.cjs"
