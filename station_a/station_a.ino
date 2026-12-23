// ESP32 A - PRODUCTION STATION (MCT431 V1.5)
//
// Makes one virtual part every cycleMs and hands it to the gateway over the USB cable.
// Every message is a short text (for example "PART 17") packed into an ATR frame:
//
//     test_id (2 bytes) | seq (4) | payload_len (2) | payload = the text | crc16 (2)      big-endian
//
// and the frame is wrapped with SLIP (byte 0xC0 at both ends) so the gateway can see where
// each frame starts and ends. The cable carries ONLY these frames, so this sketch never uses Serial.print.
//
// Messages from the gateway:  START id first_part count cycle_ms | PAUSE id | RESUME id | STOP id | WAKE id
//                             OK part | FULL part | BAD part        (answers to our PART messages)
// Messages we send:           PART part | HB active/idle/sensor | RCVD id | OK id | BAD id | DONE id
//
// SLEEP (light sleep: memory is kept, the chip stops between heartbeats):
//   no work for 60 s              -> idle: heartbeat every 4 s. Activity on the cable wakes the chip; the bytes that
//                                    wake it are lost, so the gateway sends a few empty ones first.
//   the production sensor failed  -> production stops, "HB sensor" every 4 s until the sensor is good again.
// The sensor-OK input is SENSOR_PIN: HIGH = good, LOW = failed. It is the BOOT button: hold it to "break" the sensor.
//
// BENCHMARK: a frame with test_id != 0 is a benchmark record (payload 16/64/128 bytes,
// payload[i] = (seq + i) mod 256). We check it and answer with an ATR that has the SAME test_id and seq
// and a 1-byte payload: the status flags (0 = correct; 1 CRC bad, 2 length bad, 4 payload bad,
// 8 duplicate, 16 out of order, 32 gap = an earlier record is missing).

#include "driver/gpio.h"
#include "driver/uart.h"
#include "esp_sleep.h"

const unsigned long RETRY_MS = 300;       // no answer to PART after 300 ms -> send it again
const unsigned long FULL_RETRY_MS = 100;  // queue was full -> ask again after 100 ms
const int MAX_TRIES = 5;                  // bounded retries: after 5 unanswered sends, give up
const unsigned long HEARTBEAT_MS = 1000;  // "I am alive" message every second
const unsigned long QUIET_HEARTBEAT_MS = 4000;  // the same while idle or while the sensor is broken
const unsigned long IDLE_AFTER_MS = 60000;      // no work for this long -> idle mode
const int SENSOR_PIN = 0;                 // sensor-OK input: LOW = failed (the BOOT button)

const uint8_t SLIP_END = 0xC0, SLIP_ESC = 0xDB, SLIP_ESC_END = 0xDC, SLIP_ESC_ESC = 0xDD;

// Production state, set by the gateway's commands
bool running = false;
unsigned long cycleMs = 1000;
unsigned long nextPart = 1, lastPart = 0;  // parts still to make: nextPart .. lastPart
unsigned long heldPart = 0;                // finished part the gateway has not taken yet (0 = none)
unsigned long madeAt = 0, sentAt = 0, waitMs = RETRY_MS, heartbeatAt = 0;
int tries = 0;
unsigned long lastCmdId = 0;               // last command executed (to ignore duplicates)

bool sensorBad = false;
unsigned long sensorSame = 0;              // last time the pin agreed with sensorBad (to ignore short spikes)
unsigned long workAt = 0, awakeUntil = 0;

uint32_t txSeq = 0;                        // sequence number of our next frame
uint8_t rx[160];                           // frame being received (a 128-byte benchmark record is 138 bytes)
size_t rxLen = 0;
bool rxEscaped = false;

// Benchmark receiver: which records of the current run (test_id) we have seen
uint16_t benchTest = 0;
uint8_t benchSeen[128];                    // 1024 bits: one per seq 0..1023
uint32_t benchExpected = 0;

// CRC-16/CCITT: polynomial 0x1021, start value 0xFFFF. Same function as crc16() in atr.py.
uint16_t crc16(const uint8_t *data, size_t len) {
  uint16_t crc = 0xFFFF;
  for (size_t i = 0; i < len; i++) {
    crc ^= (uint16_t)data[i] << 8;
    for (int bit = 0; bit < 8; bit++)
      crc = (crc & 0x8000) ? (crc << 1) ^ 0x1021 : crc << 1;
  }
  return crc;
}

// Send one byte, escaping the two SLIP special bytes so they never appear inside a frame.
void slipWrite(uint8_t b) {
  if (b == SLIP_END) { Serial.write(SLIP_ESC); Serial.write(SLIP_ESC_END); }
  else if (b == SLIP_ESC) { Serial.write(SLIP_ESC); Serial.write(SLIP_ESC_ESC); }
  else Serial.write(b);
}

// Pack test_id, seq and a payload into an ATR frame and send it SLIP-framed.
void sendATR(uint16_t testId, uint32_t seq, const uint8_t *data, uint16_t len) {
  uint8_t f[8 + 64 + 2];
  if (len > 64) len = 64;
  f[0] = testId >> 8; f[1] = testId;
  f[2] = seq >> 24; f[3] = seq >> 16; f[4] = seq >> 8; f[5] = seq;
  f[6] = len >> 8; f[7] = len;
  memcpy(f + 8, data, len);
  uint16_t crc = crc16(f, 8 + len);
  f[8 + len] = crc >> 8; f[9 + len] = crc;
  Serial.write(SLIP_END);
  for (int i = 0; i < 10 + len; i++) slipWrite(f[i]);
  Serial.write(SLIP_END);
}

// A production message: test_id 0 and our own sequence number.
void sendFrame(const char *text) {
  sendATR(0, txSeq, (const uint8_t *)text, strlen(text));
  txSeq++;
}

void reply(const char *word, unsigned long id) {
  char text[32];
  snprintf(text, sizeof text, "%s %lu", word, id);
  sendFrame(text);
}

void sendPart() {
  reply("PART", heldPart);
  sentAt = millis();
  waitMs = RETRY_MS;
  tries++;
}

// A complete, checked message arrived from the gateway.
void handleText(const char *text) {
  char word[8] = "";
  unsigned long id = 0, a = 0, b = 0, c = 0;
  int n = sscanf(text, "%7s %lu %lu %lu %lu", word, &id, &a, &b, &c);
  if (n < 2) return;  // every message we understand has a word and an id

  // Answers to our PART messages
  if (strcmp(word, "OK") == 0) { if (id == heldPart) heldPart = 0; return; }   // queued: hand-off done
  if (strcmp(word, "FULL") == 0) {                                             // queue full: keep the part, ask again soon
    if (id == heldPart) { tries = 0; sentAt = millis(); waitMs = FULL_RETRY_MS; }
    return;
  }
  if (strcmp(word, "BAD") == 0) { if (id == heldPart) { heldPart = 0; running = false; } return; }  // refused: stop

  // Commands: answer DELIVERY, then ACCEPTANCE, then COMPLETION
  workAt = millis();
  reply("RCVD", id);
  if (sensorBad && (strcmp(word, "START") == 0 || strcmp(word, "RESUME") == 0)) { reply("BAD", id); return; }
  if (id == lastCmdId) { reply("OK", id); reply("DONE", id); return; }  // duplicate: already done, do not repeat
  if (strcmp(word, "START") == 0 && n == 5 && b >= 1 && c >= 10) {      // START id first count cycle_ms
    reply("OK", id);
    nextPart = a; lastPart = a + b - 1; cycleMs = c;
    heldPart = 0; running = true; madeAt = millis();
  } else if (strcmp(word, "PAUSE") == 0) {
    reply("OK", id);
    running = false;
  } else if (strcmp(word, "RESUME") == 0) {
    reply("OK", id);
    running = true;
  } else if (strcmp(word, "STOP") == 0) {
    reply("OK", id);
    running = false; heldPart = 0; nextPart = lastPart + 1;
  } else if (strcmp(word, "WAKE") == 0) {   // before a benchmark: leave idle mode
    reply("OK", id);
  } else {
    reply("BAD", id);
    return;
  }
  lastCmdId = id;
  reply("DONE", id);
}

// A benchmark record arrived: check it and answer with its status flags.
void handleBench(const uint8_t *f, size_t n) {
  uint16_t testId = (f[0] << 8) | f[1];
  uint32_t seq = ((uint32_t)f[2] << 24) | ((uint32_t)f[3] << 16) | ((uint32_t)f[4] << 8) | f[5];
  uint16_t len = (f[6] << 8) | f[7];
  uint8_t status = 0;
  workAt = millis();
  if ((len != 16 && len != 64 && len != 128) || n != 10u + len) status |= 2;            // length bad
  else if (crc16(f, 8 + len) != (uint16_t)((f[8 + len] << 8) | f[9 + len])) status |= 1;  // CRC bad
  else
    for (uint16_t i = 0; i < len; i++)
      if (f[8 + i] != (uint8_t)((seq + i) & 0xFF)) { status |= 4; break; }              // payload bad
  if (status == 0) {                                     // the header can be trusted: track the sequence
    if (testId != benchTest) { benchTest = testId; memset(benchSeen, 0, sizeof benchSeen); benchExpected = 0; }
    bool seen = seq < 1024 && (benchSeen[seq / 8] & (1 << (seq % 8)));
    if (seen) status |= 8;                                // duplicate
    else {
      if (seq < benchExpected) status |= 16;             // out of order
      else if (seq > benchExpected) status |= 32;        // gap: something before it is missing
      if (seq < 1024) benchSeen[seq / 8] |= 1 << (seq % 8);
      if (seq + 1 > benchExpected) benchExpected = seq + 1;
    }
  }
  sendATR(testId, seq, &status, 1);
}

// A frame arrived: route benchmark records; check production frames' size and CRC. Damaged ones are dropped.
void handleFrame(const uint8_t *f, size_t n) {
  if (n < 10) return;
  if (f[0] != 0 || f[1] != 0) { handleBench(f, n); return; }   // test_id != 0
  uint16_t len = (f[6] << 8) | f[7];
  if (len > 64 || n != 10 + len) return;
  uint16_t crc = (f[8 + len] << 8) | f[9 + len];
  if (crc != crc16(f, 8 + len)) return;
  char text[65];
  memcpy(text, f + 8, len);
  text[len] = 0;
  handleText(text);
}

// Undo the SLIP framing: collect bytes until 0xC0, un-escaping ESC sequences.
void readSerial() {
  while (Serial.available()) {
    uint8_t b = Serial.read();
    if (b == SLIP_END) {
      if (rxLen > 0) handleFrame(rx, rxLen);
      rxLen = 0; rxEscaped = false;
    } else {
      if (rxEscaped) { b = (b == SLIP_ESC_END) ? SLIP_END : (b == SLIP_ESC_ESC) ? SLIP_ESC : b; rxEscaped = false; }
      else if (b == SLIP_ESC) { rxEscaped = true; continue; }
      if (rxLen < sizeof rx) rx[rxLen++] = b;  // too long = not ours; the size check will drop it
    }
  }
}

// Light sleep until the next heartbeat is due, the gateway sends something, or the sensor pin changes.
void nap(unsigned long ms) {
  Serial.flush();                          // the last heartbeat must be on the wire first
  gpio_wakeup_enable((gpio_num_t)SENSOR_PIN, sensorBad ? GPIO_INTR_HIGH_LEVEL : GPIO_INTR_LOW_LEVEL);
  esp_sleep_enable_gpio_wakeup();
  uart_set_wakeup_threshold(UART_NUM_0, 3);
  esp_sleep_enable_uart_wakeup(UART_NUM_0);
  esp_sleep_enable_timer_wakeup(ms * 1000ULL);
  esp_light_sleep_start();
  if (esp_sleep_get_wakeup_cause() != ESP_SLEEP_WAKEUP_TIMER) awakeUntil = millis() + 400;   // listen to what comes
}

void setup() {
  pinMode(SENSOR_PIN, INPUT_PULLUP);
  Serial.setRxBufferSize(1024);  // room for several 138-byte benchmark records at 50 per second
  Serial.begin(115200);
}

void loop() {
  readSerial();
  unsigned long now = millis();

  bool low = digitalRead(SENSOR_PIN) == LOW;
  if (low == sensorBad) sensorSame = now;
  else if (now - sensorSame >= (sensorBad ? 1000 : 300)) {   // really changed, not a spike
    sensorBad = low;
    if (sensorBad) { running = false; heldPart = 0; }        // the gateway restarts us at the right part later
    workAt = now;
    heartbeatAt = now - QUIET_HEARTBEAT_MS;                  // tell the gateway at once
  }
  if (heldPart != 0 || (running && nextPart <= lastPart)) workAt = now;
  bool quiet = sensorBad || now - workAt >= IDLE_AFTER_MS;

  if (heldPart == 0 && running && nextPart <= lastPart && now - madeAt >= cycleMs) {
    heldPart = nextPart++;  // a new virtual part is finished
    madeAt = now;
    tries = 0;
    sendPart();
  } else if (heldPart != 0 && now - sentAt >= waitMs) {
    if (tries >= MAX_TRIES) { heldPart = 0; running = false; }  // gateway not answering: stop production
    else sendPart();                                            // no answer yet, or queue was full: try again
  }

  static bool wasQuiet = false;
  if (now - heartbeatAt >= (quiet ? QUIET_HEARTBEAT_MS : HEARTBEAT_MS) || quiet != wasQuiet) {
    sendFrame(sensorBad ? "HB sensor" : quiet ? "HB idle" : "HB active");
    heartbeatAt = now;
    wasQuiet = quiet;
  }
  if (quiet && low == sensorBad && (long)(now - awakeUntil) >= 0 && rxLen == 0 && !Serial.available())
    nap(QUIET_HEARTBEAT_MS - (now - heartbeatAt));
}
