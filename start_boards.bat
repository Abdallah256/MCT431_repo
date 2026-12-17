@echo off
rem MCT431 Milestone 2 - DOUBLE-CLICK to start everything WITH the real boards.
rem Before: plug ESP32 A into this laptop (USB). It checks the laptop's Mobile hotspot (opens its Settings page
rem if it is off), finds ESP32 A's COM port by itself, closes MCT431 windows left open from last time, opens two
rem windows (MCT431 1 broker, 2 gateway), waits until they are ready, then opens the operator page.
rem Then power ESP32 B. To choose the COM port yourself: start_boards.bat COM5
rem The steps are in start_mct431.ps1. To stop everything: double-click stop_mct431.bat (or close the windows).
if "%~1"=="" (
  powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0start_mct431.ps1" -Mode boards
) else (
  powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0start_mct431.ps1" -Mode boards -Port %1
)
if errorlevel 1 pause
