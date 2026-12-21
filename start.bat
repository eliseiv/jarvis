@echo off
rem Рабочий режим без окна: значок в трее, выход через правую кнопку мыши
cd /d "%~dp0"
start "" .venv\Scripts\pythonw.exe jarvis.py
