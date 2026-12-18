@echo off
title Arduino Serial Monitor + Dashboard
cd /d "%~dp0"
python bridge.py %*
pause
