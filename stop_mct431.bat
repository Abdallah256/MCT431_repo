@echo off
rem MCT431 V1.5 - DOUBLE-CLICK to close the broker, simulator and gateway windows.
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0start_mct431.ps1" -Mode stop
