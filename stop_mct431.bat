@echo off
rem MCT431 Milestone 2 - DOUBLE-CLICK to close the broker, simulator and gateway windows.
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0start_mct431.ps1" -Mode stop
