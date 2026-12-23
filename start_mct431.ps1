# MCT431 V1.5 - starts (or stops) the whole system. You do not run this file yourself:
# double-click start_simulator.bat, start_boards.bat or stop_mct431.bat, which call it.
#
#   -Mode simulator  broker + simulator (plays ESP32 A and B) + gateway, then the operator page
#   -Mode boards     broker + gateway on ESP32 A's COM port (found automatically), then the operator page
#   -Mode stop       close every MCT431 window that is still open
#   -Port COM5       (boards) use this COM port instead of looking for ESP32 A
#   -Test            for the automated check only: no browser, no waiting for the hotspot
param(
    [ValidateSet("simulator", "boards", "stop")][string]$Mode = "simulator",
    [string]$Port = "",
    [switch]$Test
)

$Here = $PSScriptRoot
$Py = Join-Path $Here ".venv\Scripts\python.exe"
$HotspotIp = "192.168.137.1"
$OurPorts = 1883, 5020, 6000, 7000, 8080, 8883    # broker (inside this laptop), simulator (Modbus, TCP bench, station A), gateway page, broker (TLS)
$EspPattern = "CP210|CH34|CH91|USB-SERIAL|USB Serial|UART|JTAG|ESP32"   # USB-to-serial chips on ESP32 boards
$Host.UI.RawUI.WindowTitle = "MCT431 start ($Mode)"

function Say([string]$text, [string]$color = "Gray") { Write-Host $text -ForegroundColor $color }

function Test-EnterPressed {
    try {
        while ([Console]::KeyAvailable) { if ([Console]::ReadKey($true).Key -eq "Enter") { return $true } }
    } catch { }
    return $false
}

function Test-Listening([int]$port) {    # is a program waiting for connections on this TCP port?
    [bool](Get-NetTCPConnection -State Listen -LocalPort $port -ErrorAction SilentlyContinue)
}

function Wait-Listening([int]$port, [int]$seconds) {
    $end = (Get-Date).AddSeconds($seconds)
    do {
        if (Test-Listening $port) { return $true }
        Start-Sleep -Milliseconds 400
    } while ((Get-Date) -lt $end)
    return $false
}

# Close whatever still holds our ports from last time (an old broker, simulator or gateway) together with the
# window it runs in. Only our own Python programs are closed; anything else is reported, never killed.
function Stop-Old {
    $owners = @(Get-NetTCPConnection -State Listen -ErrorAction SilentlyContinue |
                Where-Object { $OurPorts -contains $_.LocalPort } |
                Select-Object -ExpandProperty OwningProcess -Unique)
    if ($owners.Count -eq 0) { return }
    $all = @(Get-CimInstance Win32_Process)
    foreach ($procId in $owners) {
        $p = $all | Where-Object { $_.ProcessId -eq $procId }
        if (-not $p) { continue }
        if ($p.Name -ne "python.exe") {
            $ports = (Get-NetTCPConnection -State Listen -OwningProcess $procId -ErrorAction SilentlyContinue |
                      Where-Object { $OurPorts -contains $_.LocalPort }).LocalPort -join ", "
            Say "Port $ports is used by $($p.Name) (PID $procId), which is not part of MCT431. Close it, then try again." Yellow
            continue
        }
        # climb to the window that started it: python.exe -> python.exe (the .venv launcher) -> cmd.exe
        $top = $p
        while ($true) {
            $parent = $all | Where-Object { $_.ProcessId -eq $top.ParentProcessId }
            if ($parent -and ($parent.Name -eq "python.exe" -or $parent.Name -eq "cmd.exe") -and
                $parent.CommandLine -match "(broker|simulator|gateway)\.py") { $top = $parent } else { break }
        }
        $what = if ($p.CommandLine -match "(broker|simulator|gateway)\.py") { $Matches[1] } else { "Python program" }
        Say "closing the old $what window (PID $($top.ProcessId))"
        & taskkill.exe /PID $top.ProcessId /T /F 2>&1 | Out-Null
    }
    foreach ($port in $OurPorts) {                     # wait until the ports are really free
        $end = (Get-Date).AddSeconds(5)
        while ((Test-Listening $port) -and (Get-Date) -lt $end) { Start-Sleep -Milliseconds 200 }
    }
}

# Open one program in its own window. The window stays open after the program ends, so an error stays readable.
function Open-Window([string]$title, [string]$scriptArgs) {
    Start-Process -FilePath $env:ComSpec -WorkingDirectory $Here `
        -ArgumentList "/k title MCT431 $title & `"$Py`" $scriptArgs"
}

function Start-Program([string]$title, [string]$scriptArgs, [int]$port, [int]$seconds) {
    Say "starting $title ..."
    Open-Window $title $scriptArgs
    if (-not (Wait-Listening $port $seconds)) {
        Say "$title did not start within $seconds s. Read the error in its window (MCT431 $title)." Red
        exit 1
    }
    Say "  $title is ready" Green
}

function Get-SerialPorts {
    Get-CimInstance Win32_PnPEntity -Filter "Name LIKE '%(COM%'" -ErrorAction SilentlyContinue | ForEach-Object {
        # VID 303A = Espressif's own USB port, i.e. our ESP32-S3, which is ESP32 B. ESP32 A (classic ESP32) talks
        # through a USB chip (CP210x or CH340), so a 303A port is never A.
        if ($_.Name -match "\((COM\d+)\)") { [pscustomobject]@{ Port = $Matches[1]; Name = $_.Name; IsB = $_.PNPDeviceID -match "VID_303A" } }
    }
}

function Read-Port {
    $typed = (Read-Host "Type the COM port of ESP32 A (for example COM5)").Trim().ToUpper()
    if ($typed -match "^\d+$") { $typed = "COM$typed" }
    return $typed
}

function Find-EspPort {
    $told = $false
    $toldB = $false
    while ($true) {
        $all = @(Get-SerialPorts)
        $esp = @($all | Where-Object { $_.Name -match $EspPattern -and -not $_.IsB })
        if (-not $toldB) {
            $all | Where-Object { $_.IsB } | ForEach-Object { Say "$($_.Port) is the ESP32-S3's own USB port: that is ESP32 B, not A, so it is skipped." }
            $toldB = $true
        }
        if ($esp.Count -eq 1) {
            Say "ESP32 A found: $($esp[0].Name)" Green
            return $esp[0].Port
        }
        if ($esp.Count -gt 1) {
            Say "More than one ESP32-like port (is ESP32 B also plugged into this laptop?):" Yellow
            $esp | ForEach-Object { Say "  $($_.Port)   $($_.Name)" }
            return Read-Port
        }
        if (-not $told) {
            Say "No ESP32 found on USB. Plug ESP32 A into this laptop with its USB cable (waiting...)." Yellow
            if ($all.Count -gt 0) { Say "Other serial ports: $(($all | ForEach-Object { $_.Port }) -join ', ')" }
            Say "Or press Enter to type the COM port yourself."
            $told = $true
        }
        if (Test-EnterPressed) { return Read-Port }
        Start-Sleep -Seconds 1
    }
}

function Test-Hotspot { [bool](Get-NetIPAddress -IPAddress $HotspotIp -ErrorAction SilentlyContinue) }

# ------------------------------------------------------------------------------------------------ main
Set-Location $Here
Say "MCT431 - $Mode" Cyan

if ($Mode -eq "stop") {
    Stop-Old
    Say "Everything is closed." Green
    if (-not $Test) { Start-Sleep -Seconds 3 }
    exit 0
}

if (-not (Test-Path $Py)) {
    Say "The Python environment (.venv) is missing in this folder (normal on a new laptop)." Yellow
    if ((Read-Host "Create it now? It needs internet and takes about a minute [Y/N]") -notmatch "^[Yy]") { exit 1 }
    & py -3 -m venv (Join-Path $Here ".venv")
    & $Py -m pip install --no-cache-dir -r (Join-Path $Here "requirements.txt") matplotlib
    if (-not (Test-Path $Py)) { Say "Could not create .venv: is Python installed (the 'py' command)?" Red; exit 1 }
}

if (-not (Test-Path (Join-Path $Here "keys\link.json")) -or -not (Test-Path (Join-Path $Here "keys\server.crt"))) {
    Say "making this laptop's encryption keys (first start) ..."
    & $Py (Join-Path $Here "make_keys.py")
    if ($LASTEXITCODE -ne 0) { Say "The keys could not be made. Read the error above." Red; exit 1 }
    Say "New keys: ESP32 B needs its program again (firmware.py upload B COMx), or it cannot connect." Yellow
}

Stop-Old

if ($Mode -eq "boards") {
    if (-not $Test -and -not (Test-Hotspot)) {
        Say "The laptop's Mobile hotspot is OFF: ESP32 B and the operator PC cannot reach the gateway." Yellow
        Say "Opening Settings > Mobile hotspot: turn it ON (name MCT431-GW, band 2.4 GHz)." Yellow
        Start-Process "ms-settings:network-mobilehotspot"
        Say "Waiting for the hotspot... (press Enter to continue without it)"
        while (-not (Test-Hotspot)) {
            if (Test-EnterPressed) { Say "continuing without the hotspot" Yellow; break }
            Start-Sleep -Seconds 1
        }
        if (Test-Hotspot) { Say "hotspot is ON ($HotspotIp)" Green }
    }
    if (-not $Port) { $Port = Find-EspPort }
    Start-Program "1 broker" "broker.py" 8883 25
    Start-Program "2 gateway" "gateway.py $Port" 8080 30
} else {
    Start-Program "1 broker" "broker.py" 8883 25
    Start-Program "2 simulator" "simulator.py" 7000 20
    Start-Program "3 gateway" "gateway.py socket://127.0.0.1:7000" 8080 30
}

if (-not $Test) { Start-Process "http://localhost:8080" }
Say ""
Say "Everything is running. Operator page: http://localhost:8080" Green
if ($Mode -eq "boards") {
    Say "From the operator PC (on the hotspot): http://${HotspotIp}:8080"
    Say "Now power ESP32 B: the gateway window shows 'ESP32 B online at 192.168.137.x' when it has joined."
}
Say "To stop: close the MCT431 windows, or double-click stop_mct431.bat. This window closes in 15 s."
if (-not $Test) { Start-Sleep -Seconds 15 }
exit 0
