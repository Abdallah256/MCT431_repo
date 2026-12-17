// ================================================================================================================
// station_a_commented.ino: a copy of station_a/station_a.ino with an explanation of the whole file, of every
// block and of every line. The CODE is exactly the same as in station_a.ino; only comment lines were added.
// This copy is for reading. To flash the board, use station_a/station_a.ino (the Arduino IDE wants a sketch
// to sit in a folder with the same name as the file).
//
// PART 1: THE SKETCH IN GENERAL
// -----------------------------
// This is the program of ESP32 A, the PRODUCTION STATION of the pretend factory.
// * It makes "virtual" parts: there is no real machine, a part is just a number (1, 2, 3, ...) that becomes
//   "finished" every cycleMs milliseconds.
// * It talks ONLY to the gateway laptop, over the USB cable (a serial link, 115200 bits per second). It never
//   talks to ESP32 B.
// * Every message is a short text such as "PART 17". The text is packed into an ATR frame:
//       test_id (2 bytes) | seq (4 bytes) | payload_len (2 bytes) | the text | CRC-16 (2 bytes)
//   and the frame is wrapped with SLIP: byte 0xC0 at both ends, so the gateway sees where a frame starts and
//   ends. The CRC lets the receiver detect a damaged frame; seq lets the gateway detect lost or repeated frames.
// * Handing a part to the gateway: A sends "PART n" and holds the part until the gateway answers:
//       OK n    = the part is in the gateway's queue: hand-off done, A may make the next part
//       FULL n  = the queue is full: A keeps the part and asks again every 100 ms ("block production")
//       BAD n   = refused: A drops the part and stops producing
//   No answer within 300 ms: A sends PART n again. After 5 unanswered sends A gives up and stops.
// * Commands from the gateway: START, PAUSE, RESUME, STOP, each with an id. A answers every command with
//   RCVD id (it arrived), then OK id or BAD id (accepted or refused), then DONE id (finished). If the same id
//   comes again (because an answer got lost and the gateway sent the command again), A answers again but does
//   NOT execute the command a second time.
// * A heartbeat "HB" every second tells the gateway that A is alive.
// * A never waits inside loop() (no delay()). Instead it looks at the clock (millis()) and does whatever is due.
//   That is how it can read the cable, make parts, resend and send heartbeats "at the same time".
//
// How an Arduino sketch runs: the board calls setup() once after power-on or reset, then calls loop() again
// and again, forever (thousands of times per second here).
//
// C++ in 10 lines (the language of Arduino sketches):
// * // starts a comment: everything after it on that line is ignored by the compiler.
// * Every statement ends with ;   Curly braces { } group statements (a function body, an if, a loop).
// * A variable has a TYPE, written before its name:
//       bool = true/false, int = whole number (can be negative), unsigned long = whole number 0..4,294,967,295,
//       uint8_t = 1 byte (0..255), uint16_t = 2 bytes, uint32_t = 4 bytes, size_t = a size or count,
//       char = one character. "const" means the value can never change.
// * A function: <type it returns> name(parameters) { body }. "void" means it returns nothing.
// * = stores a value; == compares. && is "and", || is "or", ! is "not".
//
// PART 2: THE BLOCKS, IN FILE ORDER
// ---------------------------------
//   Block 0  Description       the original comment at the top of the file
//   Block 1  Settings          time limits and the SLIP byte values
//   Block 2  State             the variables that remember what A is doing
//   Block 3  CRC-16            the checksum function (same as crc16() in gateway.py)
//   Block 4  Sending           slipWrite(), sendFrame(), reply(), sendPart()
//   Block 5  Messages in       handleText(): answers to PART, and the four commands
//   Block 6  Receiving         handleFrame() checks a frame; readSerial() removes SLIP
//   Block 7  setup() + loop()  start the serial port; the main loop: make, resend, heartbeat
//
// PART 3 is the code: every block starts with a box, and every line has a comment just above it.
// ================================================================================================================

// ================================================================================================================
// BLOCK 0 - DESCRIPTION
// The lines below were already comments in the original file (they start with //). They summarise the frame
// format and the list of messages. The compiler ignores them.
// ================================================================================================================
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

// ================================================================================================================
// BLOCK 1 - SETTINGS
// Fixed numbers used in several places. Names in CAPITALS are constants by convention: set once, never changed.
// ================================================================================================================
// const = never changes. unsigned long = whole number from 0 up (the type that millis() uses).
// After sending PART, wait 300 ms for OK/FULL/BAD; if no answer comes, send PART again.
const unsigned long RETRY_MS = 300;       // no answer to PART after 300 ms -> send it again
// When the gateway answered FULL (its queue is full), keep the part and ask again after 100 ms.
// This is our full-queue policy, "block production": no part is lost, A simply waits.
const unsigned long FULL_RETRY_MS = 100;  // queue was full -> ask again after 100 ms
// int = whole number. Bounded retries: after 5 unanswered sends of the same part A gives up and stops,
// because the gateway is clearly not there.
const int MAX_TRIES = 5;                  // bounded retries: after 5 unanswered sends, give up
// Send the heartbeat "HB" every 1000 ms (the gateway calls A offline after 3 s without any message).
const unsigned long HEARTBEAT_MS = 1000;  // "I am alive" message every second

// The four special SLIP bytes, as uint8_t (one byte). 0x.. is hexadecimal (0xC0 = 192). Several constants
// can be declared in one line, separated by commas.
//   SLIP_END 0xC0      marks the start and the end of every frame
//   SLIP_ESC 0xDB      "escape": the next byte must be translated
//   SLIP_ESC_END 0xDC  DB DC inside a frame means a data byte C0
//   SLIP_ESC_ESC 0xDD  DB DD inside a frame means a data byte DB
const uint8_t SLIP_END = 0xC0, SLIP_ESC = 0xDB, SLIP_ESC_END = 0xDC, SLIP_ESC_ESC = 0xDD;

// ================================================================================================================
// BLOCK 2 - STATE
// "Global" variables: declared outside every function, so every function can read and change them, and they
// keep their values between two runs of loop(). They get the start values written here after every reset.
// ================================================================================================================
// Production state, set by the gateway's commands
// bool = true or false. running is true while A should produce (after START or RESUME), false otherwise.
bool running = false;
// Time between two parts in milliseconds. START replaces it with the operator's cycle time.
unsigned long cycleMs = 1000;
// The parts still to make are nextPart, nextPart+1, ..., lastPart. Production is finished when nextPart is
// bigger than lastPart. Start values 1 and 0 mean "nothing to make" until START arrives.
unsigned long nextPart = 1, lastPart = 0;  // parts still to make: nextPart .. lastPart
// The finished part A is holding until the gateway takes it (answers OK). 0 means A holds nothing.
// While A holds a part it does not make a new one, so at most one part ever waits inside A.
unsigned long heldPart = 0;                // finished part the gateway has not taken yet (0 = none)
// Four clock readings in milliseconds (from millis()):
//   madeAt = when the last part was made, sentAt = when PART was last sent,
//   waitMs = how long to wait before sending PART again (300, or 100 after FULL),
//   heartbeatAt = when the last HB was sent.
unsigned long madeAt = 0, sentAt = 0, waitMs = RETRY_MS, heartbeatAt = 0;
// How many times the held part has been sent so far (compared with MAX_TRIES).
int tries = 0;
// The id of the last command A executed. The same id arriving again means a repeated command.
unsigned long lastCmdId = 0;               // last command executed (to ignore duplicates)

// uint32_t = 4-byte number. The sequence number written into the next frame A sends; +1 after every frame.
// The gateway uses it to notice a lost or repeated frame.
uint32_t txSeq = 0;                        // sequence number of our next frame
// An array: 80 bytes in a row, rx[0] .. rx[79]. It collects the frame that is arriving now (after SLIP is
// removed). The longest valid frame is 8 + 64 + 2 = 74 bytes, so 80 is enough.
uint8_t rx[80];                            // frame being received
// How many bytes are in rx so far. size_t is the usual type for sizes and counts.
size_t rxLen = 0;
// true when the previous byte was the escape byte 0xDB, so the next byte must be translated.
bool rxEscaped = false;

// ================================================================================================================
// BLOCK 3 - CRC-16/CCITT (the checksum)
// A CRC is a 16-bit number computed from all the bytes of a frame. The sender puts it at the end of the frame;
// the receiver computes it again from the bytes it got. If the two numbers differ, a byte was damaged on the
// way and the frame is thrown away. Parameters: polynomial 0x1021, start value 0xFFFF, no bit reversal, no
// final XOR. Both sides must compute it the same way: this function and crc16() in gateway.py give the same
// result (the CRC of the text "123456789" is 0x29B1).
// ================================================================================================================
// CRC-16/CCITT: polynomial 0x1021, start value 0xFFFF. Same function as crc16() in gateway.py.
// A function that returns a uint16_t (the CRC). data is a POINTER: the memory address of the first byte
// (the * means "address of a ..."), and const means the function only reads those bytes. len = how many bytes.
uint16_t crc16(const uint8_t *data, size_t len) {
  // Start value: 0xFFFF, all 16 bits set to 1.
  uint16_t crc = 0xFFFF;
  // A for loop: for (start; keep going while; step). i starts at 0, the body runs while i < len, and i++ adds 1
  // after every round. So the body runs once for every byte.
  for (size_t i = 0; i < len; i++) {
    // Mix the next byte into the top half of crc. (uint16_t) widens the byte to 16 bits, << 8 shifts it 8 bits
    // to the left (into the high byte), and ^= is "XOR into": each bit flips where the byte has a 1.
    crc ^= (uint16_t)data[i] << 8;
    // Eight rounds, one per bit. With no braces, a loop's body is just the next statement.
    for (int bit = 0; bit < 8; bit++)
      // cond ? x : y means "x if cond is true, else y". If the top bit (0x8000) is 1: shift left by one and XOR with
      // the polynomial 0x1021; otherwise just shift left. This is binary long division, one bit at a time.
      crc = (crc & 0x8000) ? (crc << 1) ^ 0x1021 : crc << 1;
  }
  // Hand the finished CRC back to the caller.
  return crc;
}

// ================================================================================================================
// BLOCK 4 - SENDING
// slipWrite() sends one byte with SLIP escaping, sendFrame() builds and sends a whole ATR frame,
// reply() turns a word and a number into a text and sends it, sendPart() offers the held part to the gateway.
// ================================================================================================================
// Send one byte, escaping the two SLIP special bytes so they never appear inside a frame.
// void = returns nothing. slipWrite sends one byte over the USB cable; a byte that looks special is escaped.
void slipWrite(uint8_t b) {
  // If the byte is C0 (it would look like the end of the frame), send the two bytes DB DC instead.
  // Serial.write(x) sends one raw byte over the USB serial port.
  if (b == SLIP_END) { Serial.write(SLIP_ESC); Serial.write(SLIP_ESC_END); }
  // If the byte is DB (the escape byte itself), send DB DD instead.
  else if (b == SLIP_ESC) { Serial.write(SLIP_ESC); Serial.write(SLIP_ESC_ESC); }
  // Any other byte is sent as it is.
  else Serial.write(b);
}

// Pack a text into an ATR frame and send it SLIP-framed.
// Pack a text into an ATR frame and send it. A text in C is a row of characters ending with a 0 byte;
// "const char *text" is the address of its first character.
void sendFrame(const char *text) {
  // The frame being built: 8 header bytes + at most 64 text bytes + 2 CRC bytes = 74 bytes.
  uint8_t f[8 + 64 + 2];
  // strlen() counts the characters of the text (up to the 0 that ends it).
  uint16_t len = strlen(text);
  // Texts longer than 64 characters are cut to 64 (our texts are always much shorter).
  if (len > 64) len = 64;
  // Bytes 0-1: test_id = 0. Big-endian means the most significant byte comes first.
  f[0] = 0; f[1] = 0;                       // test_id 0 = production message (benchmarks come in Milestone 2)
  // Bytes 2-5: the 4-byte sequence number, most significant byte first. >> 24 shifts the number 24 bits to the
  // right, so its top byte lands in the lowest 8 bits; storing into a uint8_t keeps only those 8 bits.
  f[2] = txSeq >> 24; f[3] = txSeq >> 16; f[4] = txSeq >> 8; f[5] = txSeq;
  // Bytes 6-7: the length of the text, high byte first.
  f[6] = len >> 8; f[7] = len;
  // memcpy(destination, source, n) copies n bytes: the text goes in from byte 8 on (f + 8 is the address of f[8]).
  memcpy(f + 8, text, len);
  // The CRC is computed over the header and the text: 8 + len bytes.
  uint16_t crc = crc16(f, 8 + len);
  // The 2 CRC bytes go right after the text, high byte first.
  f[8 + len] = crc >> 8; f[9 + len] = crc;
  // SLIP: a C0 byte marks the start of the frame (it also ends any half-received garbage at the gateway).
  Serial.write(SLIP_END);
  // Send all 10 + len frame bytes, each through slipWrite() so special bytes get escaped.
  for (int i = 0; i < 10 + len; i++) slipWrite(f[i]);
  // SLIP: a C0 byte marks the end of the frame.
  Serial.write(SLIP_END);
  // ++ adds 1: the next frame gets the next sequence number.
  txSeq++;
}

// reply("OK", 7) sends the text "OK 7". word is the message word, id the number after it.
void reply(const char *word, unsigned long id) {
  // Room for the text: 32 characters.
  char text[32];
  // snprintf() "prints" into the text variable: in the format "%s %lu", %s is replaced by word and %lu by id
  // (lu = unsigned long). sizeof text (32) stops it from ever writing past the end of the variable.
  snprintf(text, sizeof text, "%s %lu", word, id);
  // Send it as an ATR frame.
  sendFrame(text);
}

// (Re)send the part A is holding, and start the answer timer.
void sendPart() {
  // The text "PART <number>".
  reply("PART", heldPart);
  // millis() = milliseconds since the board started. Remember when PART went out.
  sentAt = millis();
  // Normally wait 300 ms for the answer.
  waitMs = RETRY_MS;
  // Count this send.
  tries++;
}

// ================================================================================================================
// BLOCK 5 - A MESSAGE FROM THE GATEWAY (handleText)
// Two kinds of messages arrive:
// * answers to our PART: OK / FULL / BAD followed by the PART number. These get no answer back.
// * commands: START / PAUSE / RESUME / STOP followed by a command id. Each gets RCVD, then OK or BAD, then DONE.
// ================================================================================================================
// A complete, checked message arrived from the gateway.
// Called with the text of a frame that passed the checks, for example "START 12 1 10 1000".
void handleText(const char *text) {
  // Room for the first word: up to 7 letters plus the 0 that ends a text. "" = starts empty.
  char word[8] = "";
  // Up to four numbers can follow the word: id, a, b, c. All start at 0.
  unsigned long id = 0, a = 0, b = 0, c = 0;
  // sscanf() reads the text using a format: %7s = a word of at most 7 characters, %lu = a number.
  // &id is the address of id, so sscanf can write the number into it. n = how many items it managed to read.
  int n = sscanf(text, "%7s %lu %lu %lu %lu", word, &id, &a, &b, &c);
  // Every message we understand has at least a word and a number; otherwise ignore it. return leaves the function.
  if (n < 2) return;  // every message we understand has a word and an id

  // Answers to our PART messages
  // strcmp() compares two texts and gives 0 when they are equal. OK n: the gateway queued part n. If that is
  // the part we hold, we hold nothing now (heldPart = 0) and loop() may make the next part. An OK for some
  // other, older part is ignored: it is a stale reply.
  if (strcmp(word, "OK") == 0) { if (id == heldPart) heldPart = 0; return; }   // queued: hand-off done
  // FULL n: the gateway's queue is full.
  if (strcmp(word, "FULL") == 0) {                                             // queue full: keep the part, ask again soon
    // Keep the part. FULL is an answer (the gateway is alive), so the send counter restarts at 0; sentAt = now and
    // waitMs = 100 make loop() send PART again 100 ms from now.
    if (id == heldPart) { tries = 0; sentAt = millis(); waitMs = FULL_RETRY_MS; }
    // Done with this message.
    return;
  }
  // BAD n: the gateway refused the part (for example no batch is running). Drop the part and stop producing.
  if (strcmp(word, "BAD") == 0) { if (id == heldPart) { heldPart = 0; running = false; } return; }  // refused: stop

  // Commands: answer DELIVERY, then ACCEPTANCE, then COMPLETION
  // Everything else is a command. First answer RCVD id: "your message arrived" (DELIVERY), before any checks.
  reply("RCVD", id);
  // Same id as the last executed command: the gateway sent it again because our answers were lost. Send OK and
  // DONE again so the gateway is satisfied, but do NOT execute the command twice.
  if (id == lastCmdId) { reply("OK", id); reply("DONE", id); return; }  // duplicate: already done, do not repeat
  // START is valid only with 4 numbers (n == 5 items in total), a count b of at least 1 and a cycle c of at
  // least 10 ms. The numbers are: id, a = first part id, b = how many parts, c = cycle time in ms.
  if (strcmp(word, "START") == 0 && n == 5 && b >= 1 && c >= 10) {      // START id first count cycle_ms
    // Accepted: OK id (ACCEPTANCE).
    reply("OK", id);
    // The batch is parts a .. a+b-1, made every c ms.
    nextPart = a; lastPart = a + b - 1; cycleMs = c;
    // Hold nothing, start producing, and start the cycle clock now (so the first part comes one cycle later).
    heldPart = 0; running = true; madeAt = millis();
  // else if: only checked when the conditions above were false. PAUSE id:
  } else if (strcmp(word, "PAUSE") == 0) {
    // Accepted.
    reply("OK", id);
    // Stop making new parts. A part already held is still delivered (loop() keeps resending it).
    running = false;
  // RESUME id:
  } else if (strcmp(word, "RESUME") == 0) {
    // Accepted.
    reply("OK", id);
    // Make parts again. nextPart was kept, so production continues where it stopped.
    running = true;
  // STOP id:
  } else if (strcmp(word, "STOP") == 0) {
    // Accepted.
    reply("OK", id);
    // Stop, drop the held part, and jump nextPart past lastPart so no parts remain (RESUME would make nothing).
    running = false; heldPart = 0; nextPart = lastPart + 1;
  // Anything else (an unknown word, or START with wrong numbers):
  } else {
    // BAD id: refused.
    reply("BAD", id);
    // Leave without DONE and without remembering the id.
    return;
  }
  // Remember the id of the command just executed (for the duplicate check above).
  lastCmdId = id;
  // DONE id (COMPLETION). These commands take effect at once, so DONE comes right after OK.
  reply("DONE", id);
}

// ================================================================================================================
// BLOCK 6 - RECEIVING
// readSerial() reads the bytes from the USB cable, removes the SLIP framing and collects one frame;
// handleFrame() checks the frame's size and CRC and passes the text to handleText().
// (A does not check the sequence number of incoming frames: the command ids already catch repeats.)
// ================================================================================================================
// A frame arrived: check its size and CRC, then pass the text on. Damaged frames are dropped.
// f = the frame bytes without SLIP, n = how many.
void handleFrame(const uint8_t *f, size_t n) {
  // Shorter than 10 bytes (8 header + 2 CRC) cannot be a frame: drop it.
  if (n < 10) return;
  // The text length from bytes 6-7: the high byte shifted 8 bits left, joined with | (bitwise OR) to the low byte.
  uint16_t len = (f[6] << 8) | f[7];
  // || = or. Drop the frame if the length is impossible or the frame size does not match header + text + CRC.
  if (len > 64 || n != 10 + len) return;
  // The CRC that came in the frame's last two bytes.
  uint16_t crc = (f[8 + len] << 8) | f[9 + len];
  // Compute the CRC again; if it differs, the frame was damaged: drop it silently. The gateway sends again
  // after its 1 s timeout, so nothing is lost.
  if (crc != crc16(f, 8 + len)) return;
  // Room for 64 characters plus the 0 that ends a text.
  char text[65];
  // Copy the text out of the frame.
  memcpy(text, f + 8, len);
  // Put the 0 at the end so it is a proper C text.
  text[len] = 0;
  // Pass it on.
  handleText(text);
}

// Undo the SLIP framing: collect bytes until 0xC0, un-escaping ESC sequences.
// Read every byte that has arrived and rebuild frames from it.
void readSerial() {
  // while (condition) repeats its body as long as the condition is true. Serial.available() = how many
  // received bytes are waiting to be read.
  while (Serial.available()) {
    // Take one byte.
    uint8_t b = Serial.read();
    // C0 is a frame boundary.
    if (b == SLIP_END) {
      // If bytes were collected, they form one complete frame: check and handle it. (Two C0 in a row = empty, ignored.)
      if (rxLen > 0) handleFrame(rx, rxLen);
      // Start collecting the next frame from zero.
      rxLen = 0; rxEscaped = false;
    // Any other byte is part of a frame:
    } else {
      // The previous byte was the escape byte: translate DC back to C0 and DD back to DB, then clear the flag.
      if (rxEscaped) { b = (b == SLIP_ESC_END) ? SLIP_END : (b == SLIP_ESC_ESC) ? SLIP_ESC : b; rxEscaped = false; }
      // This byte is the escape byte: remember that, and continue = jump to the next round of the while loop
      // without storing anything.
      else if (b == SLIP_ESC) { rxEscaped = true; continue; }
      // Store the byte if there is room. rx[rxLen++] = b stores it at position rxLen, then adds 1 to rxLen.
      // A frame that is too long is cut here and later fails the size check.
      if (rxLen < sizeof rx) rx[rxLen++] = b;  // too long = not ours; the size check will drop it
    }
  }
}

// ================================================================================================================
// BLOCK 7 - setup() AND loop()
// ================================================================================================================
// setup() runs once after power-on or reset.
void setup() {
  // Open the USB serial port at 115200 bits per second; the gateway opens it at the same speed.
  Serial.begin(115200);
}

// loop() runs again and again, forever. It never waits; it checks the clock and does what is due.
void loop() {
  // First read and handle anything the gateway sent.
  readSerial();
  // The time now, in milliseconds.
  unsigned long now = millis();

  // Make a new part when: A holds no part, production is on, parts are left, and one cycle has passed since
  // the last part. (now - madeAt still works when millis() wraps around to 0 after 49 days.)
  if (heldPart == 0 && running && nextPart <= lastPart && now - madeAt >= cycleMs) {
    // A new virtual part is finished: hold its id. nextPart++ uses the value, then adds 1.
    heldPart = nextPart++;  // a new virtual part is finished
    // Restart the cycle clock.
    madeAt = now;
    // A new part has not been sent yet.
    tries = 0;
    // Offer it to the gateway: PART n.
    sendPart();
  // Otherwise: A holds a part, and the waiting time passed without an OK.
  } else if (heldPart != 0 && now - sentAt >= waitMs) {
    // Already sent 5 times with no answer at all: drop the part and stop producing.
    if (tries >= MAX_TRIES) { heldPart = 0; running = false; }  // gateway not answering: stop production
    // Not yet: send PART again (after a timeout, or 100 ms after FULL).
    else sendPart();                                            // no answer yet, or queue was full: try again
  }

  // Every second:
  if (now - heartbeatAt >= HEARTBEAT_MS) {
    // send the heartbeat "HB".
    sendFrame("HB");
    // and remember when.
    heartbeatAt = now;
  }
}
