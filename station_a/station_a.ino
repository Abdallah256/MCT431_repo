// ESP32 A - PRODUCTION STATION (MCT431 Milestone 1)
//
// Makes one virtual part every cycleMs and hands it to the gateway over the USB cable.
// Every message is a short text (for example "PART 17") packed into an ATR frame:
//
//     test_id (2 bytes) | seq (4) | payload_len (2) | payload = the text | crc16 (2)      big-endian
//
// and the frame is wrapped with SLIP (byte 0xC0 at both ends) so the gateway can see where
// each frame starts and ends. The cable carries ONLY these frames, so this sketch never uses Serial.print.
//
// Messages from the gateway:  START id first_part count cycle_ms | PAUSE id | RESUME id | STOP id
//                             OK part | FULL part | BAD part        (answers to our PART messages)
// Messages we send:           PART part | HB | RCVD id | OK id | BAD id | DONE id

const unsigned long RETRY_MS = 300;       // no answer to PART after 300 ms -> send it again
const unsigned long FULL_RETRY_MS = 100;  // queue was full -> ask again after 100 ms
const int MAX_TRIES = 5;                  // bounded retries: after 5 unanswered sends, give up
const unsigned long HEARTBEAT_MS = 1000;  // "I am alive" message every second

const uint8_t SLIP_END = 0xC0, SLIP_ESC = 0xDB, SLIP_ESC_END = 0xDC, SLIP_ESC_ESC = 0xDD;

// Production state, set by the gateway's commands
bool running = false;
unsigned long cycleMs = 1000;
unsigned long nextPart = 1, lastPart = 0;  // parts still to make: nextPart .. lastPart
unsigned long heldPart = 0;                // finished part the gateway has not taken yet (0 = none)
unsigned long madeAt = 0, sentAt = 0, waitMs = RETRY_MS, heartbeatAt = 0;
int tries = 0;
unsigned long lastCmdId = 0;               // last command executed (to ignore duplicates)

uint32_t txSeq = 0;                        // sequence number of our next frame
uint8_t rx[80];                            // frame being received
size_t rxLen = 0;
bool rxEscaped = false;

// CRC-16/CCITT: polynomial 0x1021, start value 0xFFFF. Same function as crc16() in gateway.py.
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

// Pack a text into an ATR frame and send it SLIP-framed.
void sendFrame(const char *text) {
  uint8_t f[8 + 64 + 2];
  uint16_t len = strlen(text);
  if (len > 64) len = 64;
  f[0] = 0; f[1] = 0;                       // test_id 0 = production message (benchmarks come in Milestone 2)
  f[2] = txSeq >> 24; f[3] = txSeq >> 16; f[4] = txSeq >> 8; f[5] = txSeq;
  f[6] = len >> 8; f[7] = len;
  memcpy(f + 8, text, len);
  uint16_t crc = crc16(f, 8 + len);
  f[8 + len] = crc >> 8; f[9 + len] = crc;
  Serial.write(SLIP_END);
  for (int i = 0; i < 10 + len; i++) slipWrite(f[i]);
  Serial.write(SLIP_END);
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
  reply("RCVD", id);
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
  } else {
    reply("BAD", id);
    return;
  }
  lastCmdId = id;
  reply("DONE", id);
}

// A frame arrived: check its size and CRC, then pass the text on. Damaged frames are dropped.
void handleFrame(const uint8_t *f, size_t n) {
  if (n < 10) return;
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

void setup() {
  Serial.begin(115200);
}

void loop() {
  readSerial();
  unsigned long now = millis();

  if (heldPart == 0 && running && nextPart <= lastPart && now - madeAt >= cycleMs) {
    heldPart = nextPart++;  // a new virtual part is finished
    madeAt = now;
    tries = 0;
    sendPart();
  } else if (heldPart != 0 && now - sentAt >= waitMs) {
    if (tries >= MAX_TRIES) { heldPart = 0; running = false; }  // gateway not answering: stop production
    else sendPart();                                            // no answer yet, or queue was full: try again
  }

  if (now - heartbeatAt >= HEARTBEAT_MS) {
    sendFrame("HB");
    heartbeatAt = now;
  }
}
