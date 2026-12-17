@echo off
rem MCT431 Milestone 2 - DOUBLE-CLICK to start everything WITHOUT the boards (the simulator plays ESP32 A and B).
rem It closes MCT431 windows left open from last time, opens three windows (MCT431 1 broker, 2 simulator,
rem 3 gateway), waits until each one is ready, then opens the operator page http://localhost:8080.
rem The steps are in start_mct431.ps1. To stop everything: double-click stop_mct431.bat (or close the windows).
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0start_mct431.ps1" -Mode simulator
if errorlevel 1 pause
