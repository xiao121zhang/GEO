@echo off
chcp 65001 >nul
cd /d "%~dp0"
"C:\Users\Anaconda\envs\3.11.18\python.exe" main.py
pause
