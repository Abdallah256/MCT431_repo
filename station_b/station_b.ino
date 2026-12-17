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

#include <WiFi.h>

// ---- the gateway laptop's Windows Mobile hotspot (must match its Settings page) ----
const char *WIFI_SSID = "MCT431-GW";
const char *WIFI_PASSWORD = "mct431pass";
const char *GATEWAY_IP = "192.168.137.1";  // Windows always gives itself this address on its own hotspot
const uint16_t GATEWAY_PORT = 5000;

const unsigned long HEARTBEAT_MS = 1000;

WiFiClient gateway;

unsigned long ruleN = 0, ruleK = 0, inspectMs = 0;  // ruleN 0 = not configured yet
unsigned long lastCmdId = 0;                        // last CONFIG applied (to ignore duplicates)
unsigned long jobId = 0, jobStartedAt = 0;          // part being inspected now (0 = idle)

// Finished jobs, remembered so a repeated JOB gets the same answer without a second inspection
const int HISTORY = 16;
unsigned long doneIds[HISTORY];
bool donePass[HISTORY];
int doneNext = 0;

uint8_t rx[2 + 64];  // message being received
size_t rxLen = 0;
unsigned long heartbeatAt = 0, connectTriedAt = 0;

void sendMsg(const char *text) {
  uint8_t buf[2 + 64];
  uint16_t len = strlen(text);
  if (len > 64) len = 64;
  buf[0] = len >> 8; buf[1] = len;
  memcpy(buf + 2, text, len);
  gateway.write(buf, 2 + len);  // one write = one TCP segment, easy to read in Wireshark
  if (strcmp(text, "HB") != 0) { Serial.print("TX "); Serial.println(text); }
}

void reply(const char *word, unsigned long id, const char *extra) {
  char text[64];
  if (extra[0]) snprintf(text, sizeof text, "%s %lu %s", word, id, extra);
  else snprintf(text, sizeof text, "%s %lu", word, id);
  sendMsg(text);
}

void handleConfig(unsigned long id, int n, unsigned long N, unsigned long K, unsigned long ms) {
  if (id == lastCmdId) { reply("OK", id, ""); reply("DONE", id, ""); return; }  // duplicate: already applied
  if (n != 5) { reply("BAD", id, "need N K inspect_ms"); return; }
  if (N < 1 || N > 10000) { reply("BAD", id, "N must be 1..10000"); return; }
  if (K > 10000) { reply("BAD", id, "K must be 0..10000"); return; }
  if (ms > 60000) { reply("BAD", id, "inspect_ms must be 0..60000"); return; }
  reply("OK", id, "");                                    // 2) ACCEPTANCE
  ruleN = N; ruleK = K; inspectMs = ms;
  for (int i = 0; i < HISTORY; i++) doneIds[i] = 0;       // new batch: forget old jobs
  lastCmdId = id;
  reply("DONE", id, "");                                  // 3) COMPLETION: rule is now active
}

void handleJob(unsigned long id) {
  for (int i = 0; i < HISTORY; i++)
    if (doneIds[i] == id) {                               // duplicate of a finished job: resend its result
      reply("OK", id, "");
      reply("DONE", id, donePass[i] ? "PASS" : "FAIL");
      return;
    }
  if (id == jobId) { reply("OK", id, ""); return; }       // duplicate of the job in progress
  if (ruleN == 0) { reply("BAD", id, "not configured"); return; }
  if (jobId != 0) { reply("BAD", id, "busy"); return; }
  reply("OK", id, "");                                    // 2) ACCEPTANCE: inspection starts now
  jobId = id;
  jobStartedAt = millis();
}

// A complete message arrived from the gateway.
void handleText(const char *text) {
  Serial.print("RX "); Serial.println(text);
  char word[8] = "";
  unsigned long id = 0, a = 0, b = 0, c = 0;
  int n = sscanf(text, "%7s %lu %lu %lu %lu", word, &id, &a, &b, &c);
  if (n < 2) return;
  reply("RCVD", id, "");                                  // 1) DELIVERY: the message arrived
  if (strcmp(word, "CONFIG") == 0) handleConfig(id, n, a, b, c);
  else if (strcmp(word, "JOB") == 0) handleJob(id);
  else reply("BAD", id, "unknown command");
}

// Undo the length-prefix framing: 2 bytes of length, then that many bytes of text.
void readGateway() {
  while (gateway.available()) {
    rx[rxLen++] = gateway.read();
    if (rxLen < 2) continue;
    size_t need = 2 + ((rx[0] << 8) | rx[1]);
    if (need > sizeof rx) { gateway.stop(); rxLen = 0; return; }  // too long: not our protocol
    if (rxLen == need) {
      char text[65];
      memcpy(text, rx + 2, need - 2);
      text[need - 2] = 0;
      rxLen = 0;
      handleText(text);
    }
  }
}

void setup() {
  Serial.begin(115200);
  WiFi.mode(WIFI_STA);
  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
  Serial.print("\nConnecting to Wi-Fi ");
  Serial.print(WIFI_SSID);
  unsigned long waitStart = millis();
  while (WiFi.status() != WL_CONNECTED) {
    delay(500);
    Serial.print(".");
    if (millis() - waitStart >= 15000) {                  // a hint every 15 s
      Serial.println("\nStill not connected. Is the laptop's Mobile hotspot ON, named MCT431-GW, on 2.4 GHz?");
      waitStart = millis();
    }
  }
  Serial.print("\nWi-Fi OK, my IP is ");
  Serial.println(WiFi.localIP());
}

void loop() {
  if (!gateway.connected()) {
    if (millis() - connectTriedAt >= 2000) {             // try to (re)connect every 2 s
      connectTriedAt = millis();
      Serial.print("Connecting to gateway ");
      Serial.println(GATEWAY_IP);
      if (gateway.connect(GATEWAY_IP, GATEWAY_PORT)) {
        gateway.setNoDelay(true);                         // send small messages at once
        rxLen = 0;
        Serial.println("Connected to gateway");
      }
    }
    return;
  }

  readGateway();

  if (jobId != 0 && millis() - jobStartedAt >= inspectMs) {
    bool pass = (jobId + ruleK) % ruleN != 0;             // THE INSPECTION RULE
    doneIds[doneNext] = jobId;
    donePass[doneNext] = pass;
    doneNext = (doneNext + 1) % HISTORY;
    reply("DONE", jobId, pass ? "PASS" : "FAIL");         // 3) COMPLETION with the verdict
    jobId = 0;
  }

  if (millis() - heartbeatAt >= HEARTBEAT_MS) {
    heartbeatAt = millis();
    sendMsg("HB");
  }
}
