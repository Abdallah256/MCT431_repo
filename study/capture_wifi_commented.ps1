# ================================================================================================================
# capture_wifi_commented.ps1: a copy of capture_wifi.ps1 with an explanation of the whole file, of every block
# and of every line. The CODE is exactly the same as in capture_wifi.ps1; only comment lines were added.
# Run the real capture_wifi.ps1 (it saves into the logs folder next to itself).
# Lines starting with # are comments: PowerShell ignores them.
#
# PART 1: THE SCRIPT IN GENERAL
# -----------------------------
# It records the Wi-Fi traffic between the gateway laptop and ESP32 B (TCP port 5000) as evidence, using
# pktmon, the packet monitor built into Windows, so nothing has to be installed. It:
#   1. prepares the file names in logs\ (wifi_capture_<date>_<time>.etl and .pcapng),
#   2. sets a pktmon filter (TCP port 5000 only) and starts recording,
#   3. waits until you press Enter (or until a file logs\capture_stop.flag appears),
#   4. stops, and converts pktmon's own .etl format into .pcapng, the format Wireshark opens,
#   5. runs annotate_capture.py, which writes a cleaned and commented copy: *_annotated.pcapng.
# pktmon needs administrator rights, so the script must run in an administrator PowerShell.
#
# PowerShell basics used here:
#   * $name is a variable. "text $name" (double quotes) puts the variable's value into the text.
#   * A command is Verb-Noun -Parameter value, e.g. New-Item -ItemType Directory.
#   * | (the pipe) passes one command's output to the next. | Out-Null throws the output away (keeps the
#     window quiet).
#   * 2>&1 sends error messages to the same place as normal output (so Out-Null hides them too).
#   * `n inside double quotes is a line break (the backtick is PowerShell's escape character).
#   * -ne means "not equal", -not means "not", -and means "and".
#
# PART 2: THE BLOCKS
# ------------------
#   Block 0  Description   how to run it
#   Block 1  File names    the folder, the capture files and the two "flag" files
#   Block 2  Start         clear old pktmon settings, filter on TCP 5000, start recording
#   Block 3  Wait          until Enter is pressed or the stop flag appears
#   Block 4  Stop + save   stop, convert to .pcapng, clean up
#   Block 5  Annotate      run annotate_capture.py on the new file
# ================================================================================================================

# ================================================================================================================
# BLOCK 0 - DESCRIPTION
# These lines were already comments in the original file. "-ExecutionPolicy Bypass" lets Windows run this one
# script even though running scripts is blocked by default.
# ================================================================================================================
# Capture the Wi-Fi TCP link between the gateway and ESP32 B (TCP port 5000) with Windows' built-in
# packet monitor (pktmon), and save it as a .pcapng file that Wireshark opens. No install needed.
#
# Run it in an ADMINISTRATOR PowerShell (Win+X > Terminal (Admin)):
#   powershell -ExecutionPolicy Bypass -File "<this folder>\capture_wifi.ps1"
# Press Enter to stop (it also stops when logs\capture_stop.flag appears).

# ================================================================================================================
# BLOCK 1 - FILE NAMES
# ================================================================================================================
# $PSScriptRoot = the folder this script is in. Join-Path adds "logs" to it with the right separator.
$logs = Join-Path $PSScriptRoot "logs"
# Create the logs folder. -Force: no error if it already exists. | Out-Null hides the printed result.
New-Item -ItemType Directory -Force $logs | Out-Null
# The base file name, e.g. wifi_capture_20261026_144240. Get-Date -Format gives the date and time as text;
# + joins two texts.
$name = "wifi_capture_" + (Get-Date -Format "yyyyMMdd_HHmmss")
# The raw recording: pktmon's own format (.etl, "event trace log").
$etl = Join-Path $logs "$name.etl"
# The converted recording that Wireshark can open.
$pcap = Join-Path $logs "$name.pcapng"
# A "flag" file that exists while the capture runs (it contains the .pcapng path). Another program can look
# for it to know that a capture is running.
$running = Join-Path $logs "capture_running.flag"
# If this file appears, the capture stops (a way to stop it from another program instead of pressing Enter).
$stop = Join-Path $logs "capture_stop.flag"
# Delete old flag files from an earlier run. -ErrorAction SilentlyContinue: no error if they do not exist.
Remove-Item $running, $stop -ErrorAction SilentlyContinue

# ================================================================================================================
# BLOCK 2 - START RECORDING
# ================================================================================================================
# Stop a capture that might still be running from before. 2>&1 | Out-Null hides any message (including the
# error "no capture running").
pktmon stop 2>&1 | Out-Null                       # in case an old capture is still running
# Remove old pktmon filters.
pktmon filter remove | Out-Null
# Add one filter, named ESP32-B: only packets of protocol TCP (-t) on port 5000 (-p) are kept.
pktmon filter add ESP32-B -t TCP -p 5000 | Out-Null   # keep only TCP port 5000
# Start recording: --capture = record the packets themselves; --comp nics = only at the network adapters;
# --pkt-size 0 = keep every packet whole (do not cut it short); --file-name = where to write.
pktmon start --capture --comp nics --pkt-size 0 --file-name $etl
# $LASTEXITCODE = the exit code of the last program (pktmon); 0 means success. If it is not 0:
if ($LASTEXITCODE -ne 0) {
    # explain the most likely reason (Write-Host prints a line)...
    Write-Host "pktmon could not start. Is this PowerShell running as Administrator?"
    # ...and end the script with exit code 1 (failure).
    exit 1
}
# Create the running flag; its content is the .pcapng path.
Set-Content $running $pcap
# Tell the user what is happening.
Write-Host "`nCapturing TCP port 5000 (gateway <-> ESP32 B). Press Enter to stop."
# ================================================================================================================
# BLOCK 3 - WAIT
# ================================================================================================================
# Repeat while the stop flag does not exist AND no key has been pressed ([Console]::KeyAvailable becomes true
# when a key is pressed): sleep 300 ms and check again. So the capture runs until Enter or the stop flag.
while (-not (Test-Path $stop) -and -not [Console]::KeyAvailable) { Start-Sleep -Milliseconds 300 }

# ================================================================================================================
# BLOCK 4 - STOP AND SAVE
# ================================================================================================================
# Stop recording.
pktmon stop | Out-Null
# Convert the .etl recording into a .pcapng file for Wireshark.
pktmon etl2pcap $etl --out $pcap
# Remove the filter again, so pktmon is left clean.
pktmon filter remove | Out-Null
# Delete the two flag files: the capture is finished.
Remove-Item $running, $stop -ErrorAction SilentlyContinue
# Say where the raw capture was saved.
Write-Host "`nSaved the raw capture: $pcap"

# ================================================================================================================
# BLOCK 5 - ANNOTATE
# ================================================================================================================
# Fix pktmon's labels, drop its duplicate copies and add comments (see annotate_capture.py)
# The output name: -replace swaps text matching a pattern ("regular expression"). '\.pcapng$' means
# ".pcapng at the end"; it becomes "_annotated.pcapng".
$annotated = $pcap -replace '\.pcapng$', '_annotated.pcapng'
# Run annotate_capture.py with Python: input = the raw .pcapng, output = the annotated copy. It uses only
# Python's standard library, so any Python works.
python (Join-Path $PSScriptRoot "annotate_capture.py") $pcap $annotated
# Tell the user which file to open.
Write-Host "Open $annotated in Wireshark."
