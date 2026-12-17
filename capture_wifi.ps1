# Capture the Wi-Fi links between the gateway and ESP32 B with Windows' built-in packet monitor (pktmon), and
# save them as a .pcapng file that Wireshark opens. No install needed. Milestone 2 ports: MQTT 1883 (production
# and the MQTT benchmark), Modbus TCP 502, benchmark TCP 6000 and UDP 6001 (5000 = the Milestone 1 link).
#
# Run it in an ADMINISTRATOR PowerShell (Win+X > Terminal (Admin)):
#   powershell -ExecutionPolicy Bypass -File "<this folder>\capture_wifi.ps1"
# Press Enter to stop (it also stops when logs\capture_stop.flag appears).

$logs = Join-Path $PSScriptRoot "logs"
New-Item -ItemType Directory -Force $logs | Out-Null
$name = "wifi_capture_" + (Get-Date -Format "yyyyMMdd_HHmmss")
$etl = Join-Path $logs "$name.etl"
$pcap = Join-Path $logs "$name.pcapng"
$running = Join-Path $logs "capture_running.flag"
$stop = Join-Path $logs "capture_stop.flag"
Remove-Item $running, $stop -ErrorAction SilentlyContinue

pktmon stop 2>&1 | Out-Null                       # in case an old capture is still running
pktmon filter remove | Out-Null
foreach ($p in 1883, 502, 6000, 5000) { pktmon filter add "TCP-$p" -t TCP -p $p | Out-Null }   # keep only our ports
pktmon filter add UDP-6001 -t UDP -p 6001 | Out-Null
pktmon start --capture --comp nics --pkt-size 0 --file-name $etl
if ($LASTEXITCODE -ne 0) {
    Write-Host "pktmon could not start. Is this PowerShell running as Administrator?"
    exit 1
}
Set-Content $running $pcap
Write-Host "`nCapturing MQTT 1883, Modbus 502, TCP 6000, UDP 6001 (gateway <-> ESP32 B). Press Enter to stop."
while (-not (Test-Path $stop) -and -not [Console]::KeyAvailable) { Start-Sleep -Milliseconds 300 }

pktmon stop | Out-Null
pktmon etl2pcap $etl --out $pcap
pktmon filter remove | Out-Null
Remove-Item $running, $stop -ErrorAction SilentlyContinue
Write-Host "`nSaved the raw capture: $pcap"

# Fix pktmon's labels, drop its duplicate copies and add comments (see annotate_capture.py)
$annotated = $pcap -replace '\.pcapng$', '_annotated.pcapng'
python (Join-Path $PSScriptRoot "annotate_capture.py") $pcap $annotated
Write-Host "Open $annotated in Wireshark."
