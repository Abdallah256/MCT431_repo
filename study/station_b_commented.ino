// ================================================================================================================
// station_b_commented.ino: a copy of station_b/station_b.ino with an explanation of the whole file, of every
// block and of every line. The CODE is exactly the same as in station_b.ino; only comment lines were added.
// This copy is for reading. To flash the board, use station_b/station_b.ino.
// (The C++ basics are explained at the top of station_a_commented.ino.)
//
// PART 1: THE SKETCH IN GENERAL
// -----------------------------
// This is the program of ESP32 B, the INSPECTION STATION.
// * It joins the gateway laptop's Wi-Fi hotspot "MCT431-GW" and opens a TCP connection to the gateway
//   (192.168.137.1, port 5000). B is the TCP CLIENT, the gateway is the SERVER. If the connection is lost,
//   B tries again every 2 seconds by itself.
// * TCP delivers a stream of bytes, not separate messages. So every message is sent as
//       length (2 bytes, big-endian) | text
//   and the receiver first reads the 2 length bytes, then exactly that many text bytes ("length-prefix
//   framing"). TCP itself already checks and resends data, so no CRC is needed on this link.
// * Messages from the gateway:
//       CONFIG id N K inspect_ms   = the rule for this batch and how long one inspection takes
//       JOB part_id                = inspect this part (the part id is also the command id)
// * B answers every message with RCVD id (it arrived), then OK id or BAD id reason (accepted or refused),
//   then DONE id (finished). For a JOB, DONE carries the verdict: DONE 25 PASS or DONE 25 FAIL.
// * THE INSPECTION RULE (from the examiner): the part FAILS when (part_id + K) mod N == 0, otherwise it
//   PASSES. "mod" is the remainder of a division: 7 mod 5 = 2.
// * An inspection takes inspect_ms milliseconds. B does not wait with delay() during it: it notes the start
//   time and loop() checks the clock, so it keeps reading messages and sending heartbeats meanwhile.
// * B remembers its last 16 finished jobs. If the gateway sends a JOB again (because B's answer was lost), B
//   sends the same verdict again without inspecting a second time.
// * A heartbeat "HB" every second tells the gateway that B is alive.
// * Everything B sends (except HB) and receives is also printed on the USB Serial Monitor (115200 baud).
//   That printout is B's serial log, used as evidence (logs/espB_serial_*.txt).
//
// PART 2: THE BLOCKS, IN FILE ORDER
// ---------------------------------
//   Block 0  Description       the original comment at the top of the file
//   Block 1  Settings          Wi-Fi name and password, the gateway's address and port, heartbeat period
//   Block 2  State             the TCP connection, the rule, the job in progress, the job history
//   Block 3  Sending           sendMsg() adds the length prefix; reply() builds "WORD id extra"
//   Block 4  The two commands  handleConfig() and handleJob()
//   Block 5  Messages in       handleText() answers RCVD and picks the command; readGateway() removes framing
//   Block 6  setup()           join the Wi-Fi network
//   Block 7  loop()            (re)connect, read messages, finish the inspection, heartbeat
//
// PART 3 is the code: every block starts with a box, and every line has a comment just above it.
// ================================================================================================================

// ================================================================================================================
// BLOCK 0 - DESCRIPTION
// These lines were already comments in the original file. Note the order in CONFIG: N first, then K.
// ================================================================================================================
// ESP32 B - INSPECTION STATION (MCT431 Milestone 1)
//
// Connects over Wi-Fi to the gateway's TCP server (port 5000) and inspects parts.
// Every message is a short text with a 2-byte length in front (length-prefix framing):
//
//     length (2 bytes, big-endian) | text
//
// Messages from the gateway:  CONFIG id N K inspect_ms | JOB part_id
// Messages we send:           HB | RCVD id | OK id | BAD id reason | DONE id [PASS|FAIL]
//
// Inspection rule (set at run time by CONFIG):  the part FAILS when (part_id + K) mod N == 0.
// The Serial Monitor (115200 baud) shows every message sent and received: that is the serial log.

// ================================================================================================================
// BLOCK 1 - SETTINGS
// ================================================================================================================
// #include copies in a library before compiling. WiFi.h is the ESP32's Wi-Fi library: WiFi.begin(),
// WiFi.status() and WiFiClient (a TCP connection) come from it.
#include <WiFi.h>

// ---- the gateway laptop's Windows Mobile hotspot (must match its Settings page) ----
// The hotspot's name (SSID). It must be exactly the name set in Windows' Mobile hotspot settings.
// const char * = a fixed text.
const char *WIFI_SSID = "MCT431-GW";
// The hotspot's password.
const char *WIFI_PASSWORD = "mct431pass";
// The gateway's address. Windows always uses 192.168.137.1 for itself on its own hotspot.
const char *GATEWAY_IP = "192.168.137.1";  // Windows always gives itself this address on its own hotspot
// The TCP port the gateway listens on (TCP_PORT in gateway.py). uint16_t holds 0..65535, like a port number.
const uint16_t GATEWAY_PORT = 5000;

// Send "HB" every 1000 ms.
const unsigned long HEARTBEAT_MS = 1000;

// ================================================================================================================
// BLOCK 2 - STATE
// Global variables that remember the connection, the rule, the job in progress and the finished jobs.
// ================================================================================================================
// WiFiClient = one TCP connection. The variable "gateway" is our connection to the gateway: we can
// connect(), write(), read() and stop() it.
WiFiClient gateway;

// The inspection rule (N and K) and the inspection time. ruleN = 0 means "no CONFIG received yet", and jobs
// are refused until one arrives (N = 0 would also mean dividing by zero).
unsigned long ruleN = 0, ruleK = 0, inspectMs = 0;  // ruleN 0 = not configured yet
// The id of the last CONFIG applied: the same id arriving again is a repeated message.
unsigned long lastCmdId = 0;                        // last CONFIG applied (to ignore duplicates)
// jobId = the part being inspected now (0 = B is free), jobStartedAt = when that inspection started.
unsigned long jobId = 0, jobStartedAt = 0;          // part being inspected now (0 = idle)

// Finished jobs, remembered so a repeated JOB gets the same answer without a second inspection
// The history size: B remembers its last 16 finished jobs.
const int HISTORY = 16;
// An array of 16 part ids: the finished jobs.
unsigned long doneIds[HISTORY];
// 16 verdicts to go with them: true = PASS, false = FAIL. doneIds[i] and donePass[i] belong together.
bool donePass[HISTORY];
// Where the next finished job will be written (0..15). After 15 it goes back to 0, overwriting the oldest
// entry: a "ring buffer".
int doneNext = 0;

// Collects the message being received: 2 length bytes + at most 64 text bytes.
uint8_t rx[2 + 64];  // message being received
// How many bytes are in rx so far.
size_t rxLen = 0;
// Clock readings: when the last HB was sent, and when B last tried to connect to the gateway.
unsigned long heartbeatAt = 0, connectTriedAt = 0;

// ================================================================================================================
// BLOCK 3 - SENDING
// sendMsg() puts the 2-byte length in front of a text and writes it to the TCP connection.
// reply() builds texts like "OK 25" or "DONE 25 PASS" or "BAD 25 busy" and sends them with sendMsg().
// ================================================================================================================
// Send one text as one length-prefixed message.
void sendMsg(const char *text) {
  // The message being built: 2 length bytes + at most 64 text bytes.
  uint8_t buf[2 + 64];
  // strlen() counts the characters of the text.
  uint16_t len = strlen(text);
  // At most 64 characters (ours are much shorter).
  if (len > 64) len = 64;
  // The length as 2 bytes, high byte first (big-endian).
  buf[0] = len >> 8; buf[1] = len;
  // memcpy() copies the text in behind the 2 length bytes (buf + 2 is the address of buf[2]).
  memcpy(buf + 2, text, len);
  // Write the whole message to the TCP connection in one call.
  gateway.write(buf, 2 + len);  // one write = one TCP segment, easy to read in Wireshark
  // Print what was sent on the Serial Monitor, except the heartbeats (one every second would flood the log).
  // Serial.print() prints without a line break, Serial.println() prints and ends the line.
  if (strcmp(text, "HB") != 0) { Serial.print("TX "); Serial.println(text); }
}

// reply(word, id, extra) sends "word id extra", or just "word id" when extra is the empty text "".
void reply(const char *word, unsigned long id, const char *extra) {
  // Room for the text: 64 characters.
  char text[64];
  // extra[0] is the first character of extra. An empty text starts with the 0 byte, which counts as false.
  // So: if there is an extra word, the format has three parts...
  if (extra[0]) snprintf(text, sizeof text, "%s %lu %s", word, id, extra);
  // ...otherwise only two. %s = a text, %lu = an unsigned long number.
  else snprintf(text, sizeof text, "%s %lu", word, id);
  // Send it.
  sendMsg(text);
}

// ================================================================================================================
// BLOCK 4 - THE TWO COMMANDS
// handleConfig() checks and applies a new rule. handleJob() starts an inspection, or handles a repeat.
// Each check that fails answers BAD with a reason and leaves the function at once (return).
// ================================================================================================================
// Called for "CONFIG id N K inspect_ms". n = how many items sscanf read (5 when all numbers were there).
void handleConfig(unsigned long id, int n, unsigned long N, unsigned long K, unsigned long ms) {
  // Same id as the last applied CONFIG: it is a repeat. Answer OK and DONE again but apply nothing.
  if (id == lastCmdId) { reply("OK", id, ""); reply("DONE", id, ""); return; }  // duplicate: already applied
  // Not all three numbers present: refuse.
  if (n != 5) { reply("BAD", id, "need N K inspect_ms"); return; }
  // N must be 1..10000 (|| = or). N = 0 would mean dividing by zero in the rule.
  if (N < 1 || N > 10000) { reply("BAD", id, "N must be 1..10000"); return; }
  // K must be at most 10000 (it cannot be negative: unsigned).
  if (K > 10000) { reply("BAD", id, "K must be 0..10000"); return; }
  // An inspection may take at most 60 s.
  if (ms > 60000) { reply("BAD", id, "inspect_ms must be 0..60000"); return; }
  // All checks passed: OK id (ACCEPTANCE).
  reply("OK", id, "");                                    // 2) ACCEPTANCE
  // Store the new rule and inspection time.
  ruleN = N; ruleK = K; inspectMs = ms;
  // A new batch starts: clear the job history, so an old part id is not answered from memory.
  for (int i = 0; i < HISTORY; i++) doneIds[i] = 0;       // new batch: forget old jobs
  // Remember this CONFIG's id for the duplicate check.
  lastCmdId = id;
  // DONE id (COMPLETION): the new rule is now in force.
  reply("DONE", id, "");                                  // 3) COMPLETION: rule is now active
}

// Called for "JOB id". The id is the part number.
void handleJob(unsigned long id) {
  // Look through all 16 remembered jobs. (No braces: the loop's body is the whole if statement below.)
  for (int i = 0; i < HISTORY; i++)
    // This part was already inspected: its DONE must have been lost on the way. Answer again from memory...
    if (doneIds[i] == id) {                               // duplicate of a finished job: resend its result
      // ...OK...
      reply("OK", id, "");
      // ...and DONE with the same verdict as before, without inspecting again.
      reply("DONE", id, donePass[i] ? "PASS" : "FAIL");
      // Done with this message.
      return;
    }
  // The job being inspected right now arrived again: confirm OK again; DONE follows when the inspection ends.
  if (id == jobId) { reply("OK", id, ""); return; }       // duplicate of the job in progress
  // No CONFIG yet: B does not know the rule, so refuse.
  if (ruleN == 0) { reply("BAD", id, "not configured"); return; }
  // Already inspecting another part: refuse ("busy"). The gateway only sends one job at a time, so this should
  // not happen.
  if (jobId != 0) { reply("BAD", id, "busy"); return; }
  // Accepted: OK id (ACCEPTANCE). The inspection starts now.
  reply("OK", id, "");                                    // 2) ACCEPTANCE: inspection starts now
  // Remember which part is being inspected.
  jobId = id;
  // And when it started. loop() sends DONE once inspectMs milliseconds have passed.
  jobStartedAt = millis();
}

// ================================================================================================================
// BLOCK 5 - MESSAGES IN
// readGateway() reads the TCP bytes and cuts them into messages using the 2-byte length.
// handleText() answers RCVD and hands the message to the right function.
// ================================================================================================================
// A complete message arrived from the gateway.
// Called with the text of one complete message, for example "JOB 25".
void handleText(const char *text) {
  // Print it on the Serial Monitor (the serial log): "RX JOB 25".
  Serial.print("RX "); Serial.println(text);
  // Room for the first word (up to 7 letters + the 0 at the end).
  char word[8] = "";
  // Up to four numbers after the word.
  unsigned long id = 0, a = 0, b = 0, c = 0;
  // sscanf() reads the word and the numbers from the text; n = how many items it read.
  int n = sscanf(text, "%7s %lu %lu %lu %lu", word, &id, &a, &b, &c);
  // Not even a word and an id: ignore.
  if (n < 2) return;
  // 1) DELIVERY: answer RCVD id first, before any checks.
  reply("RCVD", id, "");                                  // 1) DELIVERY: the message arrived
  // strcmp() == 0 means the texts are equal. CONFIG: a = N, b = K, c = inspect_ms.
  if (strcmp(word, "CONFIG") == 0) handleConfig(id, n, a, b, c);
  // JOB:
  else if (strcmp(word, "JOB") == 0) handleJob(id);
  // Any other word: refuse.
  else reply("BAD", id, "unknown command");
}

// Undo the length-prefix framing: 2 bytes of length, then that many bytes of text.
// Read all bytes that arrived and cut them into messages.
void readGateway() {
  // As long as bytes are waiting on the TCP connection...
  while (gateway.available()) {
    // ...take one and append it to rx.
    rx[rxLen++] = gateway.read();
    // We need the 2 length bytes first: continue = go back to the top of the while loop.
    if (rxLen < 2) continue;
    // The full message size: 2 + the length written in the first two bytes.
    size_t need = 2 + ((rx[0] << 8) | rx[1]);
    // Longer than rx can hold: this is not our protocol. Close the connection (loop() reconnects) and start fresh.
    if (need > sizeof rx) { gateway.stop(); rxLen = 0; return; }  // too long: not our protocol
    // All bytes of the message are here:
    if (rxLen == need) {
      // Room for the text plus the 0 at the end.
      char text[65];
      // Copy the text (everything after the 2 length bytes).
      memcpy(text, rx + 2, need - 2);
      // End it with 0 so it is a proper C text.
      text[need - 2] = 0;
      // Empty rx for the next message (before handling, in case handling sends something).
      rxLen = 0;
      // Handle the message.
      handleText(text);
    }
  }
}

// ================================================================================================================
// BLOCK 6 - setup(): JOIN THE WI-FI NETWORK
// Runs once after power-on or reset. It waits until the Wi-Fi works (delay() is fine here: nothing else
// needs to run yet).
// ================================================================================================================
// setup() runs once.
void setup() {
  // Open the USB serial port for the Serial Monitor at 115200 bits per second.
  Serial.begin(115200);
  // Station mode (STA): B joins an existing network as a client; it does not create its own.
  WiFi.mode(WIFI_STA);
  // Start joining the hotspot with its name and password.
  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
  // Print a message. "\n" is a line break.
  Serial.print("\nConnecting to Wi-Fi ");
  // Then the network name.
  Serial.print(WIFI_SSID);
  // Remember when we started waiting (for the hint below).
  unsigned long waitStart = millis();
  // Repeat while the Wi-Fi is not connected yet (!= means "is not equal to").
  while (WiFi.status() != WL_CONNECTED) {
    // Wait half a second. (In setup() this is fine; loop() never uses delay().)
    delay(500);
    // Print a dot every half second, to show it is still trying.
    Serial.print(".");
    // After 15 s without success...
    if (millis() - waitStart >= 15000) {                  // a hint every 15 s
      // ...print a hint about the usual causes: hotspot off, wrong name, or 5 GHz (the ESP32 only has 2.4 GHz Wi-Fi).
      Serial.println("\nStill not connected. Is the laptop's Mobile hotspot ON, named MCT431-GW, on 2.4 GHz?");
      // And start counting the next 15 s.
      waitStart = millis();
    }
  }
  // Connected: print B's own address on the hotspot network (given by the laptop, for example 192.168.137.36).
  Serial.print("\nWi-Fi OK, my IP is ");
  // WiFi.localIP() = that address.
  Serial.println(WiFi.localIP());
}

// ================================================================================================================
// BLOCK 7 - loop()
// Runs again and again: keep the TCP connection up, read messages, finish the inspection when its time is up,
// and send the heartbeat. It never waits.
// ================================================================================================================
// loop() runs forever.
void loop() {
  // ! = not. If there is no TCP connection to the gateway (not yet, or it was lost):
  if (!gateway.connected()) {
    // try to connect at most once every 2 s (connecting too often would flood the network)...
    if (millis() - connectTriedAt >= 2000) {             // try to (re)connect every 2 s
      // ...note the time of this try...
      connectTriedAt = millis();
      // ...print what we are doing...
      Serial.print("Connecting to gateway ");
      // ...and to which address.
      Serial.println(GATEWAY_IP);
      // connect() opens the TCP connection to 192.168.137.1:5000; it gives true when it worked.
      if (gateway.connect(GATEWAY_IP, GATEWAY_PORT)) {
        // Turn off Nagle's algorithm: send each small message at once instead of waiting to bundle several.
        gateway.setNoDelay(true);                         // send small messages at once
        // Start with an empty receive buffer on the new connection.
        rxLen = 0;
        // Print the good news.
        Serial.println("Connected to gateway");
      }
    }
    // Not connected: nothing else to do in this round of loop().
    return;
  }

  // Connected: read and handle all messages that arrived.
  readGateway();

  // An inspection is running and its time is up:
  if (jobId != 0 && millis() - jobStartedAt >= inspectMs) {
    // THE INSPECTION RULE. % is the remainder ("mod"). PASS when (part_id + K) mod N is not 0; FAIL when it is 0.
    // Example: N = 5, K = 2, part 3: (3 + 2) mod 5 = 0, so part 3 FAILS.
    bool pass = (jobId + ruleK) % ruleN != 0;             // THE INSPECTION RULE
    // Remember the finished job in the history: its id...
    doneIds[doneNext] = jobId;
    // ...and its verdict.
    donePass[doneNext] = pass;
    // Move to the next history slot; % HISTORY wraps 16 back to 0 (the ring buffer).
    doneNext = (doneNext + 1) % HISTORY;
    // 3) COMPLETION: DONE id PASS or DONE id FAIL.
    reply("DONE", jobId, pass ? "PASS" : "FAIL");         // 3) COMPLETION with the verdict
    // B is free again.
    jobId = 0;
  }

  // Every second:
  if (millis() - heartbeatAt >= HEARTBEAT_MS) {
    // note the time...
    heartbeatAt = millis();
    // ...and send the heartbeat "HB".
    sendMsg("HB");
  }
}
