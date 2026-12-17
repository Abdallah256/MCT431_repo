// ESP32 B - INSPECTION STATION (MCT431 Milestone 2)
//
// PRODUCTION over MQTT (QoS 1) through the broker on the gateway laptop (192.168.137.1:1883, user espb):
//   mct431/b/cmd    from the gateway: CONFIG id N K inspect_ms | JOB part_id | DROP id ms (benchmark)
//   mct431/b/evt    to the gateway:   RCVD id | OK id | BAD id reason | DONE id [PASS|FAIL]
//   mct431/b/hb     to the gateway:   HB, every second (QoS 0)
//   mct431/b/state  retained: "online ip=... tcp=6000 udp=6001 modbus=502" when we connect;
//                   the broker publishes our LAST WILL "offline" if we disappear without saying goodbye.
// Inspection rule (set at run time by CONFIG):  the part FAILS when (part_id + K) mod N == 0.
//
// BENCHMARK responders: the same check of a test record (ATR) on every protocol, answered with an ATR that
// has the same test_id and seq and a 1-byte status (0 = correct; 1 CRC bad, 2 length bad, 4 payload bad,
// 8 duplicate, 16 out of order, 32 gap):
//   MQTT    mct431/bench/req -> mct431/bench/resp (answered with the QoS it arrived with)
//   TCP     port 6000, 2-byte length + ATR
//   UDP     port 6001, one ATR per datagram
//   Modbus  port 502, our register map (see the Modbus block below and modbus.py)
// The Serial Monitor (115200 baud) shows the production messages: that is the serial log.

#include <WiFi.h>
#include <WiFiUdp.h>
#include <lwip/sockets.h>
#include "mqtt_client.h"
#include "esp_transport_tcp.h"

// ---- the gateway laptop's Windows Mobile hotspot and its MQTT broker (must match the laptop) ----
const char *WIFI_SSID = "MCT431-GW";
const char *WIFI_PASSWORD = "mct431pass";
const char *MQTT_URI = "mqtt://192.168.137.1:1883";
const char *MQTT_USER = "espb";
const char *MQTT_PASS = "espb-pass";

const char *T_CMD = "mct431/b/cmd", *T_EVT = "mct431/b/evt", *T_HB = "mct431/b/hb", *T_STATE = "mct431/b/state";
const char *T_BREQ = "mct431/bench/req", *T_BRESP = "mct431/bench/resp";
const uint16_t TCP_BENCH_PORT = 6000, UDP_BENCH_PORT = 6001, MODBUS_PORT = 502;
const unsigned long HEARTBEAT_MS = 1000;

// ---- MQTT: the client runs in its own task; messages are handed to loop() through a queue ----
struct MqttIn { uint8_t kind; uint8_t qos; uint16_t len; uint8_t data[160]; };  // kind 0 = command, 1 = benchmark
esp_mqtt_client_handle_t mqtt = nullptr;
esp_transport_handle_t mqttTcp = nullptr;            // the MQTT client's TCP connection
QueueHandle_t inbox;
volatile bool mqttConnected = false;
volatile bool announce = false;            // set when (re)connected: loop() publishes the online state

// ---- production state (same as Milestone 1) ----
unsigned long ruleN = 0, ruleK = 0, inspectMs = 0;  // ruleN 0 = not configured yet
unsigned long lastCmdId = 0;                        // last CONFIG applied (to ignore duplicates)
unsigned long jobId = 0, jobStartedAt = 0;          // part being inspected now (0 = idle)
const int HISTORY = 16;                             // finished jobs, remembered for repeated JOBs
unsigned long doneIds[HISTORY];
bool donePass[HISTORY];
int doneNext = 0;
unsigned long heartbeatAt = 0, jobsDone = 0, lastJob = 0;
uint8_t lastVerdict = 0;                             // 0 none, 1 PASS, 2 FAIL (Modbus mirror)

// ---- benchmark state ----
uint16_t benchTest = 0;
uint8_t benchSeen[128];                              // 1024 bits: one per seq 0..1023
uint32_t benchExpected = 0;
uint16_t benchCount = 0;
WiFiServer tcpBench(TCP_BENCH_PORT), mbServer(MODBUS_PORT);
WiFiClient tcpClient, mbClient;
WiFiUDP udp;
uint8_t tcpBuf[2 + 160], mbBuf[300];
size_t tcpLen = 0, mbLen = 0;
uint16_t regs[256];                                  // Modbus holding registers
unsigned long dropAt = 0, dropMs = 0, dropUntil = 0; // DROP: controlled Wi-Fi interruption
bool dropping = false;

uint16_t crc16(const uint8_t *data, size_t len) {
  uint16_t crc = 0xFFFF;
  for (size_t i = 0; i < len; i++) {
    crc ^= (uint16_t)data[i] << 8;
    for (int bit = 0; bit < 8; bit++) crc = (crc & 0x8000) ? (crc << 1) ^ 0x1021 : crc << 1;
  }
  return crc;
}

// =========================================================================================== MQTT
static void mqttEvent(void *arg, esp_event_base_t base, int32_t id, void *data) {
  esp_mqtt_event_handle_t e = (esp_mqtt_event_handle_t)data;
  switch ((esp_mqtt_event_id_t)id) {
    case MQTT_EVENT_CONNECTED: {
      int on = 1;                                    // send small packets at once (no Nagle delay), see broker.py
      setsockopt(esp_transport_get_socket(mqttTcp), IPPROTO_TCP, TCP_NODELAY, &on, sizeof on);
      mqttConnected = true;
      esp_mqtt_client_subscribe(e->client, T_CMD, 1);
      esp_mqtt_client_subscribe(e->client, T_BREQ, 1);
      announce = true;
      break;
    }
    case MQTT_EVENT_DISCONNECTED:
      mqttConnected = false;
      break;
    case MQTT_EVENT_DATA: {
      if (e->current_data_offset != 0 || e->data_len != e->total_data_len || e->data_len > 160) break;
      MqttIn m;
      if (e->topic_len == (int)strlen(T_BREQ) && memcmp(e->topic, T_BREQ, e->topic_len) == 0) m.kind = 1;
      else if (e->topic_len == (int)strlen(T_CMD) && memcmp(e->topic, T_CMD, e->topic_len) == 0) m.kind = 0;
      else break;
      m.qos = e->qos;
      m.len = e->data_len;
      memcpy(m.data, e->data, e->data_len);
      xQueueSend(inbox, &m, 0);                      // never block the MQTT task; a full queue drops it
      break;
    }
    default:
      break;
  }
}

void startMqtt() {
  esp_mqtt_client_config_t cfg = {};
  cfg.broker.address.uri = MQTT_URI;
  cfg.credentials.client_id = "espb";
  cfg.credentials.username = MQTT_USER;
  cfg.credentials.authentication.password = MQTT_PASS;
  cfg.session.last_will.topic = T_STATE;              // the broker announces us "offline" if we vanish
  cfg.session.last_will.msg = "offline";
  cfg.session.last_will.msg_len = 7;
  cfg.session.last_will.qos = 1;
  cfg.session.last_will.retain = 1;
  cfg.session.keepalive = 5;                          // seconds; the broker notices a silent client after 1.5x
  mqttTcp = esp_transport_tcp_init();                 // our own, so that we can set TCP_NODELAY on its socket
  cfg.network.transport = mqttTcp;
  cfg.network.reconnect_timeout_ms = 1000;            // try again every second after a connection loss
  cfg.network.timeout_ms = 2000;
  mqtt = esp_mqtt_client_init(&cfg);
  esp_mqtt_client_register_event(mqtt, MQTT_EVENT_ANY, mqttEvent, nullptr);
  esp_mqtt_client_start(mqtt);
}

void sendMsg(const char *text) {                     // a production event to the gateway, QoS 1
  if (mqtt) esp_mqtt_client_publish(mqtt, T_EVT, text, 0, 1, 0);
  Serial.print("TX "); Serial.println(text);
}

void reply(const char *word, unsigned long id, const char *extra) {
  char text[64];
  if (extra[0]) snprintf(text, sizeof text, "%s %lu %s", word, id, extra);
  else snprintf(text, sizeof text, "%s %lu", word, id);
  sendMsg(text);
}

// =========================================================================================== production
void handleConfig(unsigned long id, int n, unsigned long N, unsigned long K, unsigned long ms) {
  if (id == lastCmdId) { reply("OK", id, ""); reply("DONE", id, ""); return; }  // duplicate: already applied
  if (n != 5) { reply("BAD", id, "need N K inspect_ms"); return; }
  if (N < 1 || N > 10000) { reply("BAD", id, "N must be 1..10000"); return; }
  if (K > 10000) { reply("BAD", id, "K must be 0..10000"); return; }
  if (ms > 60000) { reply("BAD", id, "inspect_ms must be 0..60000"); return; }
  reply("OK", id, "");                                    // 2) ACCEPTANCE
  ruleN = N; ruleK = K; inspectMs = ms;
  // The list of finished jobs is NOT cleared: after a disconnection the gateway sends CONFIG again and
  // then repeats the job that was in progress. If we finished it during the outage, we must answer it from
  // the list instead of inspecting it twice. Part ids never repeat, so old entries can never be confused.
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

void handleText(const char *text) {
  Serial.print("RX "); Serial.println(text);
  char word[8] = "";
  unsigned long id = 0, a = 0, b = 0, c = 0;
  int n = sscanf(text, "%7s %lu %lu %lu %lu", word, &id, &a, &b, &c);
  if (n < 2) return;
  reply("RCVD", id, "");                                  // 1) DELIVERY: the message arrived
  if (strcmp(word, "CONFIG") == 0) handleConfig(id, n, a, b, c);
  else if (strcmp(word, "JOB") == 0) handleJob(id);
  else if (strcmp(word, "DROP") == 0 && n >= 3 && a <= 30000) {   // benchmark: drop the Wi-Fi for a ms
    reply("OK", id, "");
    reply("DONE", id, "");
    dropMs = a;
    dropAt = millis() + 100;                              // leave time for the answers to go out
  } else reply("BAD", id, "unknown command");
}

// =========================================================================================== benchmark
// Check one test record; write the answer (an 11-byte ATR) into out and return its length (0 = no answer).
size_t benchAnswer(const uint8_t *f, size_t n, uint8_t *out) {
  if (n < 10) return 0;
  uint16_t testId = (f[0] << 8) | f[1];
  uint32_t seq = ((uint32_t)f[2] << 24) | ((uint32_t)f[3] << 16) | ((uint32_t)f[4] << 8) | f[5];
  uint16_t len = (f[6] << 8) | f[7];
  uint8_t status = 0;
  if ((len != 16 && len != 64 && len != 128) || n != 10u + len) status |= 2;
  else if (crc16(f, 8 + len) != (uint16_t)((f[8 + len] << 8) | f[9 + len])) status |= 1;
  else
    for (uint16_t i = 0; i < len; i++)
      if (f[8 + i] != (uint8_t)((seq + i) & 0xFF)) { status |= 4; break; }
  if (status == 0) {
    if (testId != benchTest) { benchTest = testId; memset(benchSeen, 0, sizeof benchSeen); benchExpected = 0; }
    bool seen = seq < 1024 && (benchSeen[seq / 8] & (1 << (seq % 8)));
    if (seen) status |= 8;
    else {
      if (seq < benchExpected) status |= 16;
      else if (seq > benchExpected) status |= 32;
      if (seq < 1024) benchSeen[seq / 8] |= 1 << (seq % 8);
      if (seq + 1 > benchExpected) benchExpected = seq + 1;
    }
  }
  benchCount++;
  out[0] = testId >> 8; out[1] = testId;
  out[2] = seq >> 24; out[3] = seq >> 16; out[4] = seq >> 8; out[5] = seq;
  out[6] = 0; out[7] = 1; out[8] = status;
  uint16_t crc = crc16(out, 9);
  out[9] = crc >> 8; out[10] = crc;
  return 11;
}

void serviceTcpBench() {
  if (!tcpClient.connected()) {
    WiFiClient c = tcpBench.accept();
    if (c) { tcpClient = c; tcpClient.setNoDelay(true); tcpLen = 0; }
  }
  while (tcpClient.connected() && tcpClient.available()) {
    size_t need = tcpLen < 2 ? 2 : 2 + ((tcpBuf[0] << 8) | tcpBuf[1]);
    if (need > sizeof tcpBuf) { tcpClient.stop(); tcpLen = 0; return; }   // not our protocol
    int k = tcpClient.read(tcpBuf + tcpLen, need - tcpLen);
    if (k <= 0) return;
    tcpLen += k;
    if (tcpLen >= 2 && tcpLen == 2 + (size_t)((tcpBuf[0] << 8) | tcpBuf[1])) {
      uint8_t out[2 + 11];
      size_t m = benchAnswer(tcpBuf + 2, tcpLen - 2, out + 2);
      if (m) { out[0] = 0; out[1] = m; tcpClient.write(out, 2 + m); }
      tcpLen = 0;
    }
  }
}

void serviceUdp() {
  for (int packets = 0; packets < 8; packets++) {
    int n = udp.parsePacket();
    if (n <= 0) return;
    uint8_t buf[160], out[11];
    int k = udp.read(buf, sizeof buf);
    size_t m = benchAnswer(buf, k > 0 ? k : 0, out);
    if (m) { udp.beginPacket(udp.remoteIP(), udp.remotePort()); udp.write(out, m); udp.endPacket(); }
  }
}

// ---- Modbus TCP server. Register map (holding registers, all 16-bit):
//   0 heartbeat s | 1 firmware 0x0200 | 2 N | 3 K | 4 inspect_ms | 5 jobs done | 6-7 last job | 8 last verdict
//   9 benchmark count | 100 REQ_LEN | 101-169 REQ_DATA (the ATR, 2 bytes per register) |
//   200 RES_TEST_ID | 201-202 RES_SEQ | 203 RES_STATUS | 204 RES_COUNT (+1 per processed request)
size_t modbusPdu(const uint8_t *pdu, size_t n, uint8_t *resp) {
  uint8_t fc = pdu[0];
  if (fc == 3 && n >= 5) {                                        // Read Holding Registers
    uint16_t addr = (pdu[1] << 8) | pdu[2], count = (pdu[3] << 8) | pdu[4];
    if (count < 1 || count > 125 || addr + count > 256) { resp[0] = fc | 0x80; resp[1] = 2; return 2; }
    resp[0] = fc; resp[1] = 2 * count;
    for (uint16_t i = 0; i < count; i++) { resp[2 + 2 * i] = regs[addr + i] >> 8; resp[3 + 2 * i] = regs[addr + i]; }
    return 2 + 2 * count;
  }
  if (fc == 16 && n >= 6) {                                       // Write Multiple Registers
    uint16_t addr = (pdu[1] << 8) | pdu[2], count = (pdu[3] << 8) | pdu[4];
    uint8_t bytes = pdu[5];
    if (addr != 100 || count < 1 || count > 70 || bytes != 2 * count || n < 6u + bytes) {
      resp[0] = fc | 0x80; resp[1] = 2; return 2;                // only the request block is writable
    }
    for (uint16_t i = 0; i < count; i++) regs[addr + i] = (pdu[6 + 2 * i] << 8) | pdu[7 + 2 * i];
    uint16_t len = regs[100];
    if (len > 2 * (count - 1)) { resp[0] = fc | 0x80; resp[1] = 3; return 2; }
    uint8_t frame[140], out[11];
    for (uint16_t i = 0; i < len; i++) frame[i] = (i % 2 == 0) ? regs[101 + i / 2] >> 8 : regs[101 + i / 2] & 0xFF;
    if (benchAnswer(frame, len, out)) {                          // the result block: test_id, seq, status, count
      regs[200] = (out[0] << 8) | out[1];
      regs[201] = (out[2] << 8) | out[3];
      regs[202] = (out[4] << 8) | out[5];
      regs[203] = out[8];
      regs[204]++;
    }
    resp[0] = fc; resp[1] = pdu[1]; resp[2] = pdu[2]; resp[3] = pdu[3]; resp[4] = pdu[4];
    return 5;
  }
  resp[0] = fc | 0x80; resp[1] = (fc == 6) ? 2 : 1;             // 06 is known but not allowed; others unknown
  return 2;
}

void serviceModbus() {
  if (!mbClient.connected()) {
    WiFiClient c = mbServer.accept();
    if (c) { mbClient = c; mbClient.setNoDelay(true); mbLen = 0; }
  }
  while (mbClient.connected() && mbClient.available()) {
    int k = mbClient.read(mbBuf + mbLen, sizeof mbBuf - mbLen);
    if (k <= 0) return;
    mbLen += k;
    while (mbLen >= 7) {
      size_t total = 6 + ((mbBuf[4] << 8) | mbBuf[5]);
      if (total > sizeof mbBuf || total < 8) { mbClient.stop(); mbLen = 0; return; }
      if (mbLen < total) break;
      uint8_t resp[7 + 260];
      size_t r = modbusPdu(mbBuf + 7, total - 7, resp + 7);
      resp[0] = mbBuf[0]; resp[1] = mbBuf[1]; resp[2] = 0; resp[3] = 0;   // same transaction id
      resp[4] = (r + 1) >> 8; resp[5] = r + 1; resp[6] = mbBuf[6];
      mbClient.write(resp, 7 + r);
      memmove(mbBuf, mbBuf + total, mbLen - total);
      mbLen -= total;
    }
  }
}

// =========================================================================================== setup, loop
void setup() {
  Serial.begin(115200);
#if ARDUINO_USB_CDC_ON_BOOT
  Serial.setTxTimeoutMs(1);   // ESP32-S3 native USB: do not wait for a PC that stopped reading. NOT 0: in core 3.3.4
                              // 0 makes its retry counter wrap around and the print then waits for ever
#endif
  inbox = xQueueCreate(24, sizeof(MqttIn));
  regs[1] = 0x0200;
  WiFi.mode(WIFI_STA);
  WiFi.setSleep(false);                                   // keep the radio awake: steadier timing
  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
  Serial.print("\nConnecting to Wi-Fi ");
  Serial.print(WIFI_SSID);
  unsigned long waitStart = millis();
  while (WiFi.status() != WL_CONNECTED) {
    delay(500);
    Serial.print(".");
    if (millis() - waitStart >= 15000) {
      Serial.println("\nStill not connected. Is the laptop's Mobile hotspot ON, named MCT431-GW, on 2.4 GHz?");
      waitStart = millis();
    }
  }
  Serial.print("\nWi-Fi OK, my IP is ");
  Serial.print(WiFi.localIP());
  Serial.printf(", channel %d, signal %d dBm\n", (int)WiFi.channel(), (int)WiFi.RSSI());
  tcpBench.begin();
  mbServer.begin();
  udp.begin(UDP_BENCH_PORT);
  startMqtt();
}

void loop() {
  unsigned long now = millis();

  // controlled interruption for the benchmark (DROP): Wi-Fi off for dropMs, then on again
  if (dropAt && now >= dropAt) {
    dropAt = 0;
    Serial.println("DROP: Wi-Fi off");
    WiFi.setAutoReconnect(false);
    WiFi.disconnect(false);
    dropping = true;
    dropUntil = now + dropMs;
  }
  if (dropping) {
    if (now < dropUntil) return;
    dropping = false;
    WiFi.setAutoReconnect(true);
    WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
    Serial.println("DROP: Wi-Fi on again");
  }

  if (announce && mqttConnected) {                        // tell the gateway we are here and where
    announce = false;
    char state[96];
    snprintf(state, sizeof state, "online ip=%s tcp=%u udp=%u modbus=%u", WiFi.localIP().toString().c_str(),
             TCP_BENCH_PORT, UDP_BENCH_PORT, MODBUS_PORT);
    esp_mqtt_client_publish(mqtt, T_STATE, state, 0, 1, 1);
    Serial.println("Connected to the MQTT broker");
  }

  MqttIn m;
  while (xQueueReceive(inbox, &m, 0) == pdTRUE) {
    if (m.kind == 1) {                                    // MQTT benchmark record
      uint8_t out[11];
      size_t k = benchAnswer(m.data, m.len, out);
      if (k) esp_mqtt_client_publish(mqtt, T_BRESP, (const char *)out, k, m.qos, 0);
    } else {                                              // production command
      char text[65];
      size_t len = m.len < 64 ? m.len : 64;
      memcpy(text, m.data, len);
      text[len] = 0;
      handleText(text);
    }
  }

  serviceTcpBench();
  serviceUdp();
  serviceModbus();

  if (jobId != 0 && millis() - jobStartedAt >= inspectMs) {
    bool pass = (jobId + ruleK) % ruleN != 0;             // THE INSPECTION RULE
    doneIds[doneNext] = jobId;
    donePass[doneNext] = pass;
    doneNext = (doneNext + 1) % HISTORY;
    jobsDone++; lastJob = jobId; lastVerdict = pass ? 1 : 2;
    reply("DONE", jobId, pass ? "PASS" : "FAIL");         // 3) COMPLETION with the verdict
    jobId = 0;
  }

  regs[0] = millis() / 1000; regs[2] = ruleN; regs[3] = ruleK; regs[4] = inspectMs; regs[5] = jobsDone;
  regs[6] = lastJob >> 16; regs[7] = lastJob; regs[8] = lastVerdict; regs[9] = benchCount;

  if (millis() - heartbeatAt >= HEARTBEAT_MS) {
    heartbeatAt = millis();
    if (mqttConnected) esp_mqtt_client_publish(mqtt, T_HB, "HB", 2, 0, 0);
  }
}
