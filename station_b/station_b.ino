// ESP32 B - INSPECTION STATION (MCT431 V1.5)
//
// PRODUCTION over MQTT (QoS 1). The connection uses TLS, and every message below is also sealed with AES-256-GCM
// (secure.py explains the format), so nobody between this board and the gateway can read or change it:
//   .../b/cmd    from the gateway: CONFIG id N K inspect_ms | JOB part_id | BENCH id 1/0 | OTA id size sha256 |
//                                  DROP id ms (benchmark)
//   .../b/ota    from the gateway: one piece of new firmware: offset (4 bytes) + data
//   .../b/evt    to the gateway:   RCVD id | OK id | BAD id reason | DONE id [PASS|FAIL] | NEED id offset | FLASHED id
//   .../b/hb     to the gateway:   HB active|idle signal_dBm   every second, every 4 s while idle (QoS 0)
//   .../b/state  retained: "online s=... fw=... ip=..." when we connect, "sleeping s=... reason=sensor" before a sleep;
//                the broker publishes our LAST WILL "offline s=..." if we disappear without saying goodbye.
// Inspection rule (set at run time by CONFIG):  the part FAILS when (part_id + K) mod N == 0.
//
// TWO NETWORKS (secrets.h): at home we join the laptop's hotspot and its broker. If that network is not there, we join
// another hotspot and meet the gateway on a relay broker on the internet. The relay only sees sealed messages.
//
// SLEEP:  no work for 60 s                    -> IDLE: slower clock, radio naps, 4 s heartbeat. A command wakes us at once.
//         the inspection sensor failed        -> DEEP SLEEP until the sensor is good again (it wakes the chip itself).
//         no network for 20 s                 -> DEEP SLEEP 2, 5, 10, 20, 30, 30 ... s; after each nap one short look.
// The rule, the finished parts and the counters stay in RTC memory during a deep sleep, so no part is inspected twice.
// The sensor-OK input is SENSOR_PIN: HIGH = good, LOW = failed. It is the BOOT button: hold it to "break" the sensor.
//
// WIRELESS UPDATE (OTA): the gateway offers a new program, we fetch it piece by piece, check its SHA-256, restart into
// it, and keep it only if it reaches the gateway within 90 s; otherwise the bootloader goes back to the old one.
//
// BENCHMARK responders: the same check of a test record (ATR) on every protocol, answered with an ATR that
// has the same test_id and seq and a 1-byte status (0 = correct; 1 CRC bad, 2 length bad, 4 payload bad,
// 8 duplicate, 16 out of order, 32 gap):
//   MQTT    mct431/bench/req -> mct431/bench/resp (answered with the QoS it arrived with)
//   TCP     port 6000, 2-byte length + ATR
//   UDP     port 6001, one ATR per datagram
//   Modbus  port 502, our register map (see the Modbus block below and modbus.py)
// These records are a public test pattern and are not encrypted, so the three ports are open only during a benchmark.
// The Serial Monitor (115200 baud) shows the production messages: that is the serial log.

#include <WiFi.h>
#include <WiFiUdp.h>
#include <lwip/sockets.h>
#include <Preferences.h>
#include <Update.h>
#include "mqtt_client.h"
#include "esp_transport_ssl.h"
#include "esp_crt_bundle.h"
#include "esp_ota_ops.h"
#include "esp_sleep.h"
#include "driver/rtc_io.h"
#include "mbedtls/gcm.h"
#include "mbedtls/md.h"
#include "mbedtls/sha256.h"

#define FW_VERSION "1.5.0"
const char FW_TAG[] = "MCT431-FW:B:" FW_VERSION;      // the gateway finds the version in the .bin by this text

struct WifiNet { const char *ssid, *password, *uri, *user, *pass, *prefix; bool ownCert; };
#include "secrets.h"                                  // NETWORKS, LINK_SECRET, CA_CERT: written by make_keys.py
const int NETS = sizeof NETWORKS / sizeof NETWORKS[0];

const uint16_t TCP_BENCH_PORT = 6000, UDP_BENCH_PORT = 6001, MODBUS_PORT = 502;
const unsigned long HEARTBEAT_MS = 1000, IDLE_HEARTBEAT_MS = 4000;
const unsigned long IDLE_AFTER_MS = 60000;            // no command and no job for this long -> idle mode
const unsigned long NET_GRACE_MS = 20000;             // a shorter network drop is repaired without sleeping
const unsigned long OTA_TRIAL_MS = 90000;             // a new program must reach the gateway within this time
const uint32_t NAP_S[] = {2, 5, 10, 20, 30};          // deep sleep between two looks for the network, then 30 s each
const int SENSOR_PIN = 0;                             // sensor-OK input: LOW = failed (the BOOT button). Must be an RTC pin

// ---- what survives a deep sleep (RTC memory). Any other restart sets it back to these values.
RTC_DATA_ATTR uint32_t bootCount = 0;                 // from flash, +1 at every restart: our nonces never repeat
RTC_DATA_ATTR uint64_t txCount = 0;                   // messages sealed since then
RTC_DATA_ATTR uint16_t sessions = 0;                  // connections since then
RTC_DATA_ATTR uint8_t rxLast[2][12] = {};             // newest nonce accepted from the gateway: commands, firmware
// shortcut: after a power-up rxLast is 0, so one old recorded command would be accepted until the gateway's next one.
// Harmless today (ids are never reused, the gateway ignores answers it did not ask for); keep it in flash if a command
// ever moves something real.
RTC_DATA_ATTR uint8_t sleepReason = 0;                // 0 none, 1 sensor, 2 network
RTC_DATA_ATTR uint32_t naps = 0, sleptS = 0;          // network naps since the last connection, seconds slept
RTC_DATA_ATTR int firstNet = 0;                       // which network to look for first
const char *REASON[] = {"none", "sensor", "network"};

char tCmd[48], tOta[48], tBreq[48], tBresp[48];       // full topic names: prefix + "/b/cmd" ...
int net = -1;                                         // the network we are on (index in NETWORKS)
unsigned long lostAt = 0, workAt = 0, sensorLowAt = 0;
bool idle = false, benchOpen = false, otaTrial = false;

// ---- MQTT: the client runs in its own task; messages are handed to loop() through a queue ----
struct MqttIn { uint8_t kind; uint8_t qos; uint16_t len; uint8_t data[200]; uint8_t *big; };  // kind 0 = command,
                                                     // 1 = benchmark, 2 = firmware (in big, freed by loop())
esp_mqtt_client_handle_t mqtt = nullptr;
esp_transport_handle_t mqttTls = nullptr;            // the MQTT client's TLS connection
QueueHandle_t inbox;
volatile bool mqttConnected = false;
volatile bool announce = false;            // set when (re)connected: loop() publishes the online state
volatile int ackedId = -1;                 // the last publish the broker confirmed (PUBACK)

// ---- production state ----
RTC_DATA_ATTR unsigned long ruleN = 0, ruleK = 0, inspectMs = 0;  // ruleN 0 = not configured yet
RTC_DATA_ATTR unsigned long lastCmdId = 0;          // last CONFIG applied (to ignore duplicates)
unsigned long jobId = 0, jobStartedAt = 0;          // part being inspected now (0 = idle)
const int HISTORY = 16;                             // finished jobs, remembered for repeated JOBs
RTC_DATA_ATTR unsigned long doneIds[HISTORY] = {};
RTC_DATA_ATTR bool donePass[HISTORY] = {};
RTC_DATA_ATTR int doneNext = 0;
RTC_DATA_ATTR unsigned long jobsDone = 0, lastJob = 0;
RTC_DATA_ATTR uint8_t lastVerdict = 0;               // 0 none, 1 PASS, 2 FAIL (Modbus mirror)
unsigned long heartbeatAt = 0;

// ---- wireless update ----
unsigned long otaId = 0, otaSize = 0, otaAt = 0, otaAskedAt = 0, otaRestartAt = 0;   // otaId 0 = no update going on
int otaTries = 0;
uint8_t otaSha[32];
mbedtls_sha256_context otaHash;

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

// =========================================================================================== encryption (secure.py)
const size_t NONCE = 12, TAG = 16;
mbedtls_gcm_context txKey, rxKey;

void startCrypto() {
  const char *labels[] = {"b>gw", "gw>b"};
  mbedtls_gcm_context *keys[] = {&txKey, &rxKey};
  for (int i = 0; i < 2; i++) {
    uint8_t key[32];
    mbedtls_md_hmac(mbedtls_md_info_from_type(MBEDTLS_MD_SHA256), LINK_SECRET, sizeof LINK_SECRET,
                    (const uint8_t *)labels[i], strlen(labels[i]), key);
    mbedtls_gcm_init(keys[i]);
    mbedtls_gcm_setkey(keys[i], MBEDTLS_CIPHER_ID_AES, key, 256);
  }
}

// nonce | encrypted data | tag into out (needs len + 28 bytes); returns the length. leaf = the topic without its prefix.
size_t seal(const char *leaf, const char *data, size_t len, uint8_t *out) {
  uint64_t n = ++txCount;
  for (int i = 0; i < 4; i++) out[i] = bootCount >> (24 - 8 * i);
  for (int i = 0; i < 8; i++) out[4 + i] = n >> (56 - 8 * i);
  if (mbedtls_gcm_crypt_and_tag(&txKey, MBEDTLS_GCM_ENCRYPT, len, out, NONCE, (const uint8_t *)leaf, strlen(leaf),
                                (const uint8_t *)data, out + NONCE, TAG, out + NONCE + len) != 0) return 0;
  return NONCE + len + TAG;
}

// Checks and decrypts in[len] into out; returns the clear length, or -1 if it was altered, made with another key or
// sent before. slot: 0 = commands, 1 = firmware (each topic has its own newest nonce).
int unseal(const char *leaf, int slot, const uint8_t *in, size_t len, uint8_t *out) {
  if (len < NONCE + TAG || memcmp(in, rxLast[slot], NONCE) <= 0) return -1;
  size_t n = len - NONCE - TAG;
  if (mbedtls_gcm_auth_decrypt(&rxKey, n, in, NONCE, (const uint8_t *)leaf, strlen(leaf), in + NONCE + n, TAG,
                               in + NONCE, out) != 0) return -1;
  memcpy(rxLast[slot], in, NONCE);
  return n;
}

// =========================================================================================== MQTT
static void mqttEvent(void *arg, esp_event_base_t base, int32_t id, void *data) {
  esp_mqtt_event_handle_t e = (esp_mqtt_event_handle_t)data;
  switch ((esp_mqtt_event_id_t)id) {
    case MQTT_EVENT_CONNECTED: {
      int on = 1;                                    // send small packets at once (no Nagle delay), see broker.py
      setsockopt(esp_transport_get_socket(mqttTls), IPPROTO_TCP, TCP_NODELAY, &on, sizeof on);
      mqttConnected = true;
      esp_mqtt_client_subscribe(e->client, tCmd, 1);
      esp_mqtt_client_subscribe(e->client, tOta, 0);
      if (NETWORKS[net].ownCert) esp_mqtt_client_subscribe(e->client, tBreq, 1);   // no benchmark over the relay
      announce = true;
      break;
    }
    case MQTT_EVENT_DISCONNECTED:
      mqttConnected = false;
      break;
    case MQTT_EVENT_PUBLISHED:
      ackedId = e->msg_id;
      break;
    case MQTT_EVENT_DATA: {
      if (e->current_data_offset != 0 || e->data_len != e->total_data_len) break;
      MqttIn m = {};
      auto is = [&](const char *t) { return e->topic_len == (int)strlen(t) && memcmp(e->topic, t, e->topic_len) == 0; };
      if (is(tBreq)) m.kind = 1;
      else if (is(tCmd)) m.kind = 0;
      else if (is(tOta)) m.kind = 2;
      else break;
      m.qos = e->qos;
      m.len = e->data_len;
      if (m.kind == 2) {
        m.big = (uint8_t *)malloc(e->data_len);
        if (!m.big) break;                           // no memory now: loop() asks for this piece again
        memcpy(m.big, e->data, e->data_len);
      } else if (e->data_len > (int)sizeof m.data) break;
      else memcpy(m.data, e->data, e->data_len);
      if (xQueueSend(inbox, &m, 0) != pdTRUE) free(m.big);   // never block the MQTT task; a full queue drops it
      break;
    }
    default:
      break;
  }
}

// Publish a sealed message on <prefix>/<leaf>; returns the MQTT message id.
int publishSealed(const char *leaf, const char *text, int qos, int retain) {
  uint8_t out[256 + NONCE + TAG];
  char topic[48];
  size_t len = strlen(text);
  if (!mqtt || len > 256) return -1;
  snprintf(topic, sizeof topic, "%s/%s", NETWORKS[net].prefix, leaf);
  size_t n = seal(leaf, text, len, out);
  return n ? esp_mqtt_client_publish(mqtt, topic, (const char *)out, n, qos, retain) : -1;
}

unsigned long long session() { return ((unsigned long long)bootCount << 16) | sessions; }

void startMqtt() {
  static uint8_t will[80];
  static char tState[48], text[40];
  const WifiNet &w = NETWORKS[net];
  snprintf(tCmd, sizeof tCmd, "%s/b/cmd", w.prefix);
  snprintf(tOta, sizeof tOta, "%s/b/ota", w.prefix);
  snprintf(tState, sizeof tState, "%s/b/state", w.prefix);
  snprintf(tBreq, sizeof tBreq, "%s/bench/req", w.prefix);
  snprintf(tBresp, sizeof tBresp, "%s/bench/resp", w.prefix);
  sessions++;                                         // the gateway ignores states of older sessions
  snprintf(text, sizeof text, "offline s=%llu", session());

  esp_mqtt_client_config_t cfg = {};
  cfg.broker.address.uri = w.uri;
  cfg.credentials.client_id = w.ownCert ? "espb" : nullptr;   // on a shared relay: the chip's own id
  if (w.user[0]) {
    cfg.credentials.username = w.user;
    cfg.credentials.authentication.password = w.pass;
  }
  cfg.session.last_will.topic = tState;               // the broker announces us "offline" if we vanish
  cfg.session.last_will.msg_len = seal("b/state", text, strlen(text), will);
  cfg.session.last_will.msg = (const char *)will;
  cfg.session.last_will.qos = 1;
  cfg.session.last_will.retain = 1;
  // Seconds; the broker notices a silent client after 1.5x. Over the relay a phone's mobile internet sometimes stops for
  // more than 5 s: seen on the real board, it dropped a good connection every 20 s.
  cfg.session.keepalive = w.ownCert ? 5 : 15;
  mqttTls = esp_transport_ssl_init();                 // our own, so that we can set TCP_NODELAY on its socket
  if (w.ownCert) esp_transport_ssl_set_cert_data(mqttTls, CA_CERT, strlen(CA_CERT));   // only OUR broker is trusted
  else esp_transport_ssl_crt_bundle_attach(mqttTls, esp_crt_bundle_attach);            // the public web's authorities
  cfg.network.transport = mqttTls;
  cfg.network.reconnect_timeout_ms = 1000;            // try again every second after a connection loss
  cfg.network.timeout_ms = 5000;                      // a TLS handshake takes 1 to 2 s on this chip
  cfg.task.stack_size = 8192;
  cfg.buffer.size = 4096 + 256;                       // one piece of firmware fits in one message
  cfg.buffer.out_size = 1024;
  mqtt = esp_mqtt_client_init(&cfg);
  esp_mqtt_client_register_event(mqtt, MQTT_EVENT_ANY, mqttEvent, nullptr);
  esp_mqtt_client_start(mqtt);
}

void sendMsg(const char *text) {                     // a production event to the gateway, QoS 1
  publishSealed("b/evt", text, 1, 0);
  Serial.print("TX "); Serial.println(text);
}

void reply(const char *word, unsigned long id, const char *extra) {
  char text[100];
  if (extra[0]) snprintf(text, sizeof text, "%s %lu %s", word, id, extra);
  else snprintf(text, sizeof text, "%s %lu", word, id);
  sendMsg(text);
}

// =========================================================================================== sleep
void setIdle(bool on) {                               // IDLE: still connected, but slower and with radio naps
  if (on == idle) return;
  idle = on;
  WiFi.setSleep(on ? WIFI_PS_MIN_MODEM : WIFI_PS_NONE);
  setCpuFrequencyMhz(on ? 80 : 160);                  // never 240: see setup()
  heartbeatAt = millis() - IDLE_HEARTBEAT_MS;         // tell the gateway at once
  Serial.println(on ? "IDLE: no work for 60 s, saving power" : "ACTIVE again");
}

void working() {                                      // a command, a test record or a job: stay (or get) fully awake
  workAt = millis();
  if (idle) setIdle(false);
}

void deepSleep(uint8_t reason) {
  uint32_t nap = 0;
  sleepReason = reason;
  if (reason == 2) {
    nap = NAP_S[min((size_t)naps, sizeof NAP_S / sizeof NAP_S[0] - 1)];
    naps++;
    sleptS += nap;
    if (net >= 0) firstNet = (net + 1) % NETS;        // this one did not work: next time look for the other one first
    esp_sleep_enable_timer_wakeup(nap * 1000000ULL);
    Serial.printf("DEEP SLEEP: no network, next look in %lu s\n", (unsigned long)nap);
  } else {
    if (mqttConnected) {                              // say why, wait for the PUBACK, then leave without a last will
      char text[64];
      snprintf(text, sizeof text, "sleeping s=%llu reason=%s", session(), REASON[reason]);
      int id = publishSealed("b/state", text, 1, 1);
      for (unsigned long t = millis(); ackedId != id && millis() - t < 1500;) delay(5);
      esp_mqtt_client_disconnect(mqtt);
      delay(50);
    }
    rtc_gpio_pullup_en((gpio_num_t)SENSOR_PIN);
    rtc_gpio_pulldown_dis((gpio_num_t)SENSOR_PIN);
    esp_sleep_enable_ext0_wakeup((gpio_num_t)SENSOR_PIN, 1);   // HIGH = the sensor is good again
    Serial.println("DEEP SLEEP: the sensor failed, waiting until it is good again");
  }
  Serial.flush();
  WiFi.disconnect(true);
  esp_deep_sleep_start();                             // never returns: waking up starts the program from setup()
}

// Look which of our networks is in range, beginning with firstNet. Returns its index or -1.
int pickNetwork() {
  int found = WiFi.scanNetworks(), best = -1;
  for (int k = 0; k < NETS && best < 0; k++) {
    int i = (firstNet + k) % NETS;
    for (int j = 0; j < found; j++) if (WiFi.SSID(j) == NETWORKS[i].ssid) best = i;
  }
  WiFi.scanDelete();
  return best;
}

// =========================================================================================== wireless update
extern "C" bool verifyRollbackLater() { return true; }   // the Arduino core must not approve a new program by itself

void otaEnd(const char *why) {                        // give up: the running program stays as it is
  Update.abort();
  mbedtls_sha256_free(&otaHash);
  reply("BAD", otaId, why);
  otaId = 0;
}

void otaAsk() {
  char offset[16];
  snprintf(offset, sizeof offset, "%lu", otaAt);
  otaAskedAt = millis();
  reply("NEED", otaId, offset);
}

void handleOta(unsigned long id, unsigned long size, const char *sha) {
  if (id == otaId) { reply("OK", id, ""); reply("DONE", id, ""); return; }   // duplicate: already receiving it
  if (jobId || benchOpen || otaId || otaRestartAt) { reply("BAD", id, "busy"); return; }
  if (strlen(sha) != 64 || size < 100000) { reply("BAD", id, "need size and sha256"); return; }
  for (int i = 0; i < 32; i++) {
    unsigned v = 0;
    if (sscanf(sha + 2 * i, "%2x", &v) != 1) { reply("BAD", id, "bad sha256"); return; }
    otaSha[i] = v;
  }
  if (!Update.begin(size)) { reply("BAD", id, Update.errorString()); return; }   // no room for it
  reply("OK", id, "");
  mbedtls_sha256_init(&otaHash);
  mbedtls_sha256_starts(&otaHash, 0);
  otaId = id; otaSize = size; otaAt = 0; otaTries = 0;
  reply("DONE", id, "");                                  // ready to receive
  otaAsk();
}

void otaPiece(const uint8_t *sealed, size_t len) {
  static uint8_t clear[4 + 4096];
  if (len > sizeof clear + NONCE + TAG) return;
  int n = unseal("b/ota", 1, sealed, len, clear);
  if (!otaId || n <= 4) return;
  uint32_t offset = ((uint32_t)clear[0] << 24) | ((uint32_t)clear[1] << 16) | ((uint32_t)clear[2] << 8) | clear[3];
  n -= 4;
  if (offset != otaAt || otaAt + n > otaSize) return;     // an old answer to a repeated question
  working();
  if (Update.write(clear + 4, n) != (size_t)n) { otaEnd(Update.errorString()); return; }
  mbedtls_sha256_update(&otaHash, clear + 4, n);
  otaAt += n;
  otaTries = 0;
  if (otaAt < otaSize) { otaAsk(); return; }
  uint8_t sum[32];
  mbedtls_sha256_finish(&otaHash, sum);
  if (memcmp(sum, otaSha, 32) != 0) { otaEnd("sha256 does not match"); return; }
  if (!Update.end()) { otaEnd(Update.errorString()); return; }
  mbedtls_sha256_free(&otaHash);
  reply("FLASHED", otaId, "");
  otaId = 0;
  otaRestartAt = millis() + 800;                          // leave time for the answer to go out
}

void setBench(bool open) {                            // the plain TCP, UDP and Modbus test ports
  if (open == benchOpen) return;
  benchOpen = open;
  if (open) { tcpBench.begin(); mbServer.begin(); udp.begin(UDP_BENCH_PORT); }
  else { tcpClient.stop(); mbClient.stop(); tcpBench.end(); mbServer.end(); udp.stop(); }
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
  if (otaId || otaRestartAt) { reply("BAD", id, "updating"); return; }
  if (ruleN == 0) { reply("BAD", id, "not configured"); return; }
  if (jobId != 0) { reply("BAD", id, "busy"); return; }
  reply("OK", id, "");                                    // 2) ACCEPTANCE: inspection starts now
  jobId = id;
  jobStartedAt = millis();
}

void handleText(const char *text) {
  Serial.print("RX "); Serial.println(text);
  char word[8] = "", sha[65] = "";
  unsigned long id = 0, a = 0, b = 0, c = 0;
  int n = sscanf(text, "%7s %lu %lu %lu %lu", word, &id, &a, &b, &c);
  if (n < 2) return;
  working();
  reply("RCVD", id, "");                                  // 1) DELIVERY: the message arrived
  if (strcmp(word, "CONFIG") == 0) handleConfig(id, n, a, b, c);
  else if (strcmp(word, "JOB") == 0) handleJob(id);
  else if (strcmp(word, "BENCH") == 0 && n == 3) {        // open or close the test ports (and leave idle mode)
    reply("OK", id, "");
    setBench(a == 1);
    reply("DONE", id, "");
  } else if (strcmp(word, "OTA") == 0) {
    n = sscanf(text, "%*s %*u %lu %64s", &a, sha);
    handleOta(id, n == 2 ? a : 0, sha);
  } else if (strcmp(word, "DROP") == 0 && n >= 3 && a <= 30000) {   // benchmark: drop the Wi-Fi for a ms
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
  working();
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
//   0 heartbeat s | 1 firmware 0x0150 | 2 N | 3 K | 4 inspect_ms | 5 jobs done | 6-7 last job | 8 last verdict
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
  setCpuFrequencyMhz(160);    // 160 and 80 MHz share one clock (320 MHz PLL). 240 needs another one, and changing the PLL
                              // stops the Wi-Fi radio: we lost the link for 10 s at every change to idle
  Serial.begin(115200);
#if ARDUINO_USB_CDC_ON_BOOT
  Serial.setTxTimeoutMs(1);   // ESP32-S3 native USB: do not wait for a PC that stopped reading. NOT 0: in core 3.3.4
                              // 0 makes its retry counter wrap around and the print then waits for ever
#endif
  rtc_gpio_deinit((gpio_num_t)SENSOR_PIN);                // after a deep sleep the pin still belongs to the RTC
  pinMode(SENSOR_PIN, INPUT_PULLUP);
  bool wokeUp = esp_reset_reason() == ESP_RST_DEEPSLEEP;
  Serial.printf("\n%s, %s\n", FW_TAG, wokeUp ? "awake after a deep sleep" : "started");
  if (!wokeUp) {                                          // a new start: a new range of nonces, never used before
    Preferences store;
    store.begin("mct431", false);
    bootCount = store.getUInt("boots", 0) + 1;
    store.putUInt("boots", bootCount);
    store.end();
  }
  if (wokeUp && sleepReason == 1)                         // the sensor must be good for 1 s without a break
    for (unsigned long t = millis(); millis() - t < 1000; delay(10))
      if (digitalRead(SENSOR_PIN) == LOW) deepSleep(1);

  esp_ota_img_states_t st;
  otaTrial = esp_ota_get_state_partition(esp_ota_get_running_partition(), &st) == ESP_OK && st == ESP_OTA_IMG_PENDING_VERIFY;
  if (otaTrial) Serial.println("NEW PROGRAM on trial: it must reach the gateway within 90 s");

  startCrypto();
  inbox = xQueueCreate(24, sizeof(MqttIn));
  regs[1] = 0x0150;
  WiFi.mode(WIFI_STA);
  while ((net = pickNetwork()) < 0) {
    Serial.println("None of our Wi-Fi networks is in range. Is the laptop's Mobile hotspot ON, on 2.4 GHz?");
    if (!otaTrial) deepSleep(2);
    if (millis() > OTA_TRIAL_MS) esp_ota_mark_app_invalid_rollback_and_reboot();
  }
  WiFi.setSleep(WIFI_PS_NONE);                            // keep the radio awake: steadier timing
  WiFi.begin(NETWORKS[net].ssid, NETWORKS[net].password);
  Serial.printf("Connecting to Wi-Fi %s ", NETWORKS[net].ssid);
  for (unsigned long t = millis(); WiFi.status() != WL_CONNECTED; delay(100))
    if (millis() - t > 15000) {
      Serial.println("- no answer (wrong password?)");
      if (otaTrial) esp_ota_mark_app_invalid_rollback_and_reboot();
      deepSleep(2);
    }
  Serial.print("\nWi-Fi OK, my IP is ");
  Serial.print(WiFi.localIP());
  Serial.printf(", channel %d, signal %d dBm\n", (int)WiFi.channel(), (int)WiFi.RSSI());
  startMqtt();
  workAt = millis();
}

void loop() {
  unsigned long now = millis();

  // ---- faults that end in a deep sleep
  if (digitalRead(SENSOR_PIN) == HIGH) sensorLowAt = 0;
  else if (!sensorLowAt) sensorLowAt = now;
  else if (now - sensorLowAt >= 300 && !otaId && !otaRestartAt && !otaTrial) deepSleep(1);   // a part in progress gets no
                                                          // verdict: the gateway sends it again after the repair
  if (mqttConnected || dropping || dropAt) lostAt = 0;
  else if (!lostAt) lostAt = now;
  else if (now - lostAt >= NET_GRACE_MS && jobId == 0 && !otaTrial) deepSleep(2);
  if (otaTrial && now > OTA_TRIAL_MS) {
    Serial.println("NEW PROGRAM did not reach the gateway: back to the old one");
    esp_ota_mark_app_invalid_rollback_and_reboot();
  }
  if (otaRestartAt && now >= otaRestartAt) {
    esp_mqtt_client_disconnect(mqtt);
    delay(100);
    ESP.restart();
  }
  if (otaId && now - otaAskedAt > 1500) {                 // the piece did not come: ask again, 15 times at most
    if (++otaTries > 15) otaEnd("the firmware stopped coming");
    else otaAsk();
  }
  if (!idle && now - workAt >= IDLE_AFTER_MS && mqttConnected && jobId == 0 && !otaId && !benchOpen) setIdle(true);
  if (idle) delay(20);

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
    WiFi.begin(NETWORKS[net].ssid, NETWORKS[net].password);
    Serial.println("DROP: Wi-Fi on again");
  }

  if (announce && mqttConnected) {                        // tell the gateway we are here and where
    announce = false;
    char state[256];
    snprintf(state, sizeof state, "online s=%llu fw=%s app=%s net=%d ip=%s tcp=%u udp=%u modbus=%u woke=%s naps=%lu slept=%lu",
             session(), FW_VERSION, esp_ota_get_running_partition()->label, net, WiFi.localIP().toString().c_str(), TCP_BENCH_PORT, UDP_BENCH_PORT, MODBUS_PORT,
             REASON[sleepReason], (unsigned long)naps, (unsigned long)sleptS);
    publishSealed("b/state", state, 1, 1);
    sleepReason = 0; naps = 0; sleptS = 0; firstNet = 0;
    heartbeatAt = now - IDLE_HEARTBEAT_MS;
    Serial.printf("Connected to %s (TLS)\n", NETWORKS[net].uri);
    if (otaTrial) {
      otaTrial = false;
      esp_ota_mark_app_valid_cancel_rollback();
      Serial.println("NEW PROGRAM works: it stays");
    }
  }

  MqttIn m;
  while (xQueueReceive(inbox, &m, 0) == pdTRUE) {
    if (m.kind == 1) {                                    // MQTT benchmark record
      uint8_t out[11];
      size_t k = benchAnswer(m.data, m.len, out);
      if (k) esp_mqtt_client_publish(mqtt, tBresp, (const char *)out, k, m.qos, 0);
    } else if (m.kind == 2) {
      otaPiece(m.big, m.len);
      free(m.big);
    } else {                                              // production command
      uint8_t text[sizeof m.data + 1];
      int len = unseal("b/cmd", 0, m.data, m.len, text);
      if (len < 0) { Serial.println("REFUSED a command: wrong key, altered or sent before"); continue; }
      text[len] = 0;
      handleText((const char *)text);
    }
  }

  if (benchOpen) {
    serviceTcpBench();
    serviceUdp();
    serviceModbus();
  }

  if (jobId != 0 && millis() - jobStartedAt >= inspectMs) {
    bool pass = (jobId + ruleK) % ruleN != 0;             // THE INSPECTION RULE
    doneIds[doneNext] = jobId;
    donePass[doneNext] = pass;
    doneNext = (doneNext + 1) % HISTORY;
    jobsDone++; lastJob = jobId; lastVerdict = pass ? 1 : 2;
    reply("DONE", jobId, pass ? "PASS" : "FAIL");         // 3) COMPLETION with the verdict
    jobId = 0;
    working();
  }

  regs[0] = millis() / 1000; regs[2] = ruleN; regs[3] = ruleK; regs[4] = inspectMs; regs[5] = jobsDone;
  regs[6] = lastJob >> 16; regs[7] = lastJob; regs[8] = lastVerdict; regs[9] = benchCount;

  if (millis() - heartbeatAt >= (idle ? IDLE_HEARTBEAT_MS : HEARTBEAT_MS)) {
    heartbeatAt = millis();
    char hb[32];
    snprintf(hb, sizeof hb, "HB %s %d", idle ? "idle" : "active", (int)WiFi.RSSI());
    if (mqttConnected) publishSealed("b/hb", hb, 0, 0);
  }
}
