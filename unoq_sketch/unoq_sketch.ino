// SURVIVE-X STM32 Companion Firmware for Arduino UNO Q (STM32U585)
//
// Hardware Interfaces:
// - ILI9341 2.8" SPI TFT (320x240 landscape): CS=D10, DC=D9, RST=D8, SCK=D13, MOSI=D11
// - 2-Axis Analog Joystick: X=A0 (ADC), Y=A1 (ADC), SW=D4 (INPUT_PULLUP)
// - Tactile Back Button: D2 (INPUT_PULLUP)
// - QMC5883P I2C Magnetometer: dedicated SDA/SCL header (3.3V, 100kHz), Address 0x2C (Chip ID 0x80)
// - Host Communication: Arduino_RouterBridge RPC (MessagePack over internal router)

#include <Arduino.h>
#include <zephyr/kernel.h>
#include <SPI.h>
#include <Wire.h>
#include <Adafruit_GFX.h>
#include <Adafruit_ILI9341.h>
#include <Arduino_RouterBridge.h>
#include <ArduinoJson.h>

// ---------------------------------------------------------------------------
// Thread Synchronization Mutexes (Zephyr RTOS)
// ---------------------------------------------------------------------------
K_MUTEX_DEFINE(recordMutex);
K_MUTEX_DEFINE(telemetryMutex);

// ---------------------------------------------------------------------------
// Hardware Pin Assignments (Strictly 3.3V Logic)
// ---------------------------------------------------------------------------
#define TFT_CS       10  // D10 (SPI2_NSS)
#define TFT_DC        9  // D9 (Command/Data)
#define TFT_RST       8  // D8 (Hardware Reset)

#define JOY_X_PIN    A0  // Analog X-axis (ADC1_IN1)
#define JOY_Y_PIN    A1  // Analog Y-axis (ADC1_IN2)
#define JOY_SEL_PIN   4  // D4 (Joystick Click Switch, Active LOW)
#define ENC_SW_PIN    2  // D2 (Rotary Encoder Push Switch / Back-Cancel, Active LOW)
#define ENC_CLK_PIN   3  // D3 (Rotary Encoder CLK / Phase A, Active LOW)
#define ENC_DT_PIN    5  // D5 (Rotary Encoder DT / Phase B, Active LOW)

#define QMC5883P_ADDR        0x2C  // I2C Address (CAD0 = GND)
#define QMC_REG_CHIP_ID      0x00  // Chip ID register (returns 0x80 on QMC5883P)
#define QMC_REG_DATA         0x01  // Data output starting at X LSB (0x01 to 0x06)
#define QMC_REG_STATUS       0x09  // Status register: Bit 0 = DRDY, Bit 1 = OVL
#define QMC_REG_CTL1         0x0A  // Control register 1 (Mode, ODR, RNG, OSR)
#define QMC_REG_CTL2         0x0B  // Control register 2 (Soft reset)

Adafruit_ILI9341 tft = Adafruit_ILI9341(TFT_CS, TFT_DC, TFT_RST);

// ---------------------------------------------------------------------------
// Protocol Constants & Buffers (Profile 3 Incremental Rendering)
// ---------------------------------------------------------------------------
// Protocol Constants & Double-Buffer Queue (Profile 3 Incremental Rendering)
// ---------------------------------------------------------------------------
constexpr unsigned MaxRecord = 639;
constexpr unsigned MaxPart = 80;
constexpr unsigned MaxParts = 8;
constexpr unsigned MaxChunks = 128;
constexpr unsigned MaxPayload = 160;

struct RecordSlot {
  char buffer[MaxRecord + 1];
  unsigned length;
  unsigned nextPart;
  unsigned partCount;
  unsigned lastPartLen;
  uint32_t lastPartMillis;
  volatile bool ready;
};

RecordSlot recordSlots[2] = {};
int activeSlot = 0; // Slot currently being assembled by acceptPart
int drainSlot = 0;  // Slot to be drained/processed by loop()

char activeSession[24] = "sx-init";
uint32_t currentFrameId = 0;
uint32_t acknowledgedFrameId = 0;
uint32_t eventSeq = 0;
bool guiActive = false;
bool controlsEnabled = false; // Suppresses floating pin noise until explicitly configured

// Frame Integrity & Validation State (Profile 3 CRC-32 & Chunk Accounting)
enum FrameState {
  FRAME_IDLE,
  FRAME_RECEIVING,
  FRAME_CORRUPT
};

FrameState frameState = FRAME_IDLE;
uint32_t activeFrameId = 0;
uint32_t expectedBaseId = 0;
unsigned expectedChunks = 0;
unsigned receivedChunks = 0;
uint32_t runningCrc = 0;
bool activeIsDelta = false;
char activeScreen[20] = "NAVIGATION";

// Standard IEEE 802.3 CRC-32 (identical to Python zlib.crc32)
uint32_t crc32Update(uint32_t crc, const char *data, size_t len) {
  crc = ~crc;
  for (size_t i = 0; i < len; ++i) {
    crc ^= (uint8_t)data[i];
    for (int k = 0; k < 8; ++k) {
      crc = (crc >> 1) ^ (0xEDB88320U & -(crc & 1));
    }
  }
  return ~crc;
}

// ---------------------------------------------------------------------------
// Input Debouncing & Joystick / Rotary Encoder State
// ---------------------------------------------------------------------------
uint32_t lastJoySample = 0;
bool joyArmed = true;
int lastSelState = HIGH;
int lastBackState = HIGH;
uint8_t lastClkState = HIGH;
uint32_t lastEncoderEvent = 0;
uint32_t lastDebounceTime = 0;

// ---------------------------------------------------------------------------
// QMC5883P Magnetometer State & Telemetry
// ---------------------------------------------------------------------------
enum QmcPhase { Probe, Configure, Settle, Sampling };
QmcPhase qmcPhase = Probe;
uint32_t qmcNext = 0, lastValidVector = 0, hostTick = 0;
bool hostSession = false;

uint8_t detectedChipId = 0;
uint32_t i2cErrors = 0;
uint32_t drdyCount = 0;
uint32_t overflowCount = 0;
uint32_t validSampleCount = 0;
uint32_t emittedCount = 0;
uint32_t recoveryAttempts = 0;
int16_t lastAxes[3] = {0, 0, 0};

// ---------------------------------------------------------------------------
// Bridge RPC Callback: Reassembles ASCII fragments into full JSON record
// ---------------------------------------------------------------------------
String acceptPart(int index, int count, String fragment) {
  if (index < 0 || count < 1 || count > MaxParts || index >= count || fragment.length() > MaxPart) {
    return String("ERR:ARGS");
  }

  // Acquire record mutex with bounded timeout (30ms)
  if (k_mutex_lock(&recordMutex, K_MSEC(30)) != 0) {
    return String("ERR:LOCK");
  }

  uint32_t now = millis();
  int s = activeSlot;

  // If the active slot is already marked ready (unconsumed), check if alternate slot is free
  if (recordSlots[s].ready) {
    int alt = 1 - s;
    if (recordSlots[alt].ready) {
      // Both double-buffer slots are full waiting for main loop to process
      k_mutex_unlock(&recordMutex);
      return String("ERR:BUSY");
    }
    // Switch active assembly to the free alternate slot
    activeSlot = alt;
    s = alt;
  }

  // Partial-record recovery: reset stale uncompleted fragments (>1000ms old)
  if (recordSlots[s].nextPart > 0 && recordSlots[s].nextPart < recordSlots[s].partCount &&
      (now - recordSlots[s].lastPartMillis > 1000)) {
    recordSlots[s].length = recordSlots[s].nextPart = recordSlots[s].partCount = recordSlots[s].lastPartLen = 0;
  }

  // Content-aware fragment retry idempotency:
  // Case A: Host retries the exact fragment just accepted into the active slot
  if (index == int(recordSlots[s].nextPart) - 1 && unsigned(count) == recordSlots[s].partCount) {
    unsigned flen = fragment.length();
    if (flen == recordSlots[s].lastPartLen && recordSlots[s].lastPartLen <= recordSlots[s].length &&
        memcmp(&recordSlots[s].buffer[recordSlots[s].length - recordSlots[s].lastPartLen], fragment.c_str(), recordSlots[s].lastPartLen) == 0) {
      recordSlots[s].lastPartMillis = now;
      k_mutex_unlock(&recordMutex);
      return String("OK");
    }
    recordSlots[s].length = recordSlots[s].nextPart = recordSlots[s].partCount = recordSlots[s].lastPartLen = 0;
    k_mutex_unlock(&recordMutex);
    return String("ERR:DUP_MISMATCH");
  }

  // Case B: Host retries the final fragment of the just-completed alternate slot
  int prev = 1 - s;
  if (recordSlots[prev].ready && index == int(recordSlots[prev].partCount) - 1 && unsigned(count) == recordSlots[prev].partCount) {
    unsigned flen = fragment.length();
    if (flen == recordSlots[prev].lastPartLen && recordSlots[prev].lastPartLen <= recordSlots[prev].length &&
        memcmp(&recordSlots[prev].buffer[recordSlots[prev].length - recordSlots[prev].lastPartLen], fragment.c_str(), recordSlots[prev].lastPartLen) == 0) {
      k_mutex_unlock(&recordMutex);
      return String("OK:READY");
    }
  }

  // Record boundary: start of a new record (index 0)
  if (index == 0) {
    recordSlots[s].length = 0;
    recordSlots[s].nextPart = 0;
    recordSlots[s].partCount = count;
    recordSlots[s].lastPartLen = 0;
  } else if (unsigned(index) != recordSlots[s].nextPart || unsigned(count) != recordSlots[s].partCount) {
    recordSlots[s].length = recordSlots[s].nextPart = recordSlots[s].partCount = recordSlots[s].lastPartLen = 0;
    k_mutex_unlock(&recordMutex);
    return String("ERR:SEQ");
  }

  unsigned len = fragment.length();
  if (recordSlots[s].length + len > MaxRecord) {
    recordSlots[s].length = recordSlots[s].nextPart = recordSlots[s].partCount = recordSlots[s].lastPartLen = 0;
    k_mutex_unlock(&recordMutex);
    return String("ERR:OVERFLOW");
  }

  for (unsigned i = 0; i < len; ++i) {
    char c = fragment[i];
    if (c < 32 || c > 126) {
      recordSlots[s].length = recordSlots[s].nextPart = recordSlots[s].partCount = recordSlots[s].lastPartLen = 0;
      k_mutex_unlock(&recordMutex);
      return String("ERR:ASCII");
    }
    recordSlots[s].buffer[recordSlots[s].length++] = c;
  }

  recordSlots[s].lastPartLen = len;
  recordSlots[s].lastPartMillis = now;
  ++recordSlots[s].nextPart;

  if (recordSlots[s].nextPart == recordSlots[s].partCount) {
    recordSlots[s].buffer[recordSlots[s].length] = '\0';
    recordSlots[s].ready = true;
    activeSlot = 1 - s; // Advance active slot to alternate buffer for the next record
    k_mutex_unlock(&recordMutex);
    return String("OK:READY");
  }

  k_mutex_unlock(&recordMutex);
  return String("OK");
}

// ---------------------------------------------------------------------------
// Rasterizer: Polygon Scanline Fill for Navigation Arrow
// ---------------------------------------------------------------------------
void fillArrowPolygon(JsonArrayConst op) {
  int x[7], y[7], lo = 239, hi = 0;
  for (int i = 0; i < 7; ++i) {
    x[i] = op[i + 2][0];
    y[i] = op[i + 2][1];
    lo = min(lo, y[i]);
    hi = max(hi, y[i]);
  }
  for (int row = lo; row <= hi; ++row) {
    int cuts[7], count = 0;
    for (int i = 0, j = 6; i < 7; j = i++) {
      if ((y[i] > row) == (y[j] > row)) continue;
      int cross = x[i] + (row - y[i]) * (x[j] - x[i]) / (y[j] - y[i]);
      int pos = count++;
      while (pos && cuts[pos - 1] > cross) { cuts[pos] = cuts[pos - 1]; --pos; }
      cuts[pos] = cross;
    }
    for (int k = 1; k < count; k += 2) {
      tft.drawFastHLine(cuts[k - 1], row, cuts[k] - cuts[k - 1] + 1, op[1].as<int>());
    }
  }
}

// ---------------------------------------------------------------------------
// Draw Primitive Dispatcher
// ---------------------------------------------------------------------------
bool renderPrimitive(const char *payload) {
  JsonDocument doc;
  if (deserializeJson(doc, payload)) return false;
  JsonArrayConst op = doc.as<JsonArrayConst>();
  if (op.isNull()) return false;

  // Bundled draw primitives ["b", op1, op2, ...]
  if (op[0] == "b" && op.size() >= 2) {
    for (unsigned i = 1; i < op.size(); ++i) {
      char child[MaxPayload + 1];
      serializeJson(op[i], child, sizeof(child));
      if (!renderPrimitive(child)) return false;
    }
    return true;
  }

  // Rectangle ["r", x, y, w, h, fillColor, strokeColor]
  if (op[0] == "r" && op.size() == 7) {
    int x = op[1], y = op[2], w = op[3], h = op[4];
    if (w <= 0 || h <= 0 || x + w > 320 || y + h > 240) return false;
    tft.fillRect(x, y, w, h, op[5].as<int>());
    if (!op[6].isNull()) {
      tft.drawRect(x, y, w, h, op[6].as<int>());
    }
    return true;
  }

  // Line ["l", x1, y1, x2, y2, color]
  if (op[0] == "l" && op.size() == 6) {
    tft.drawLine(op[1], op[2], op[3], op[4], op[5].as<int>());
    return true;
  }

  // Navigation Arrow Polygon ["p", color, [x0,y0], [x1,y1], ...]
  if (op[0] == "p" && op.size() == 9) {
    fillArrowPolygon(op);
    return true;
  }

  // Text ["t", x, y, size, color, "string"]
  if (op[0] == "t" && op.size() == 6) {
    int x = op[1], y = op[2], sz = op[3];
    int color = op[4].as<int>();
    const char *textStr = op[5];
    tft.setCursor(x, y);
    tft.setTextSize(sz);
    tft.setTextColor(color);
    tft.print(textStr);
    return true;
  }

  return false;
}

// ---------------------------------------------------------------------------
// Protocol Parser for Assembled Profile 3 Records
// ---------------------------------------------------------------------------
void processProtocolRecord(const char *buf) {
  JsonDocument doc;
  if (deserializeJson(doc, buf)) return;

  const char *kind = doc["kind"];
  if (!kind) return;

  const char *sess = doc["session"];
  if (strcmp(kind, "hello") != 0 && sess && strcmp(activeSession, sess) != 0) {
    return; // Ignore stale session records
  }

  if (k_mutex_lock(&telemetryMutex, K_MSEC(20)) == 0) {
    if (strcmp(kind, "hello") == 0 || (sess && strcmp(activeSession, sess) == 0))
      hostTick = doc["t_ms"] | 0U;

    if (strcmp(kind, "hello") == 0) {
      guiActive = true;
      if (sess) {
        hostSession = true;
        strncpy(activeSession, sess, sizeof(activeSession) - 1);
      }
    }
    k_mutex_unlock(&telemetryMutex);
  }

  if (strcmp(kind, "hello") == 0) {
    controlsEnabled = doc["body"]["controls"] | false;
    if (k_mutex_lock(&recordMutex, K_MSEC(20)) == 0) {
      for (int i = 0; i < 2; ++i) {
        recordSlots[i].length = recordSlots[i].nextPart = recordSlots[i].partCount = recordSlots[i].lastPartLen = 0;
        recordSlots[i].ready = false;
      }
      activeSlot = drainSlot = 0;
      k_mutex_unlock(&recordMutex);
    }
    acknowledgedFrameId = 0;
    activeFrameId = 0;
    frameState = FRAME_IDLE;
    Bridge.notify("sx_event", "ack", String(activeSession), 0, "", ++eventSeq);
    return;
  }

  if (strcmp(kind, "ping") == 0) {
    Bridge.notify("sx_event", "ack", String(activeSession), acknowledgedFrameId, "", ++eventSeq);
    return;
  }

  if (strcmp(kind, "frame_begin") == 0) {
    uint32_t fid = doc["body"]["frame_id"];
    const char *mode = doc["body"]["mode"];
    const char *scr = doc["body"]["screen"];
    unsigned chunks = doc["body"]["chunks"] | 0U;
    uint32_t baseId = doc["body"]["base_frame_id"] | 0U;

    // Enforce strictly increasing frame ID and bounded chunk counts
    if (fid <= acknowledgedFrameId || chunks < 1 || chunks > MaxChunks) {
      frameState = FRAME_CORRUPT;
      Bridge.notify("sx_event", "resync", String(activeSession), acknowledgedFrameId, "FRAME REJECTED", ++eventSeq);
      return;
    }

    if (mode && strcmp(mode, "DELTA") == 0) {
      // Validate DELTA base frame identity against currently acknowledged baseline
      if (baseId != acknowledgedFrameId) {
        frameState = FRAME_CORRUPT;
        Bridge.notify("sx_event", "resync", String(activeSession), acknowledgedFrameId, "WAITING FOR FULL", ++eventSeq);
        return;
      }
      activeIsDelta = true;
      expectedBaseId = baseId;
    } else {
      activeIsDelta = false;
      expectedBaseId = 0;
    }

    activeFrameId = fid;
    expectedChunks = chunks;
    receivedChunks = 0;
    frameState = FRAME_RECEIVING;
    if (scr) strncpy(activeScreen, scr, sizeof(activeScreen) - 1);

    // Initialize running CRC-32 with exact Profile 3 prefix: screen\nmode\nbase\n
    char prefix[64];
    snprintf(prefix, sizeof(prefix), "%s\n%s\n%lu\n", activeScreen, activeIsDelta ? "DELTA" : "FULL", (unsigned long)expectedBaseId);
    runningCrc = crc32Update(0, prefix, strlen(prefix));
    return;
  }

  if (strcmp(kind, "draw") == 0) {
    if (frameState != FRAME_RECEIVING) return;
    uint32_t fid = doc["body"]["frame_id"];
    unsigned idx = doc["body"]["index"] | 0U;
    const char *payload = doc["body"]["payload"];

    if (fid != activeFrameId || idx != receivedChunks || !payload) {
      // Chunk out of order, missing, or frame ID mismatch -> mark corrupt
      frameState = FRAME_CORRUPT;
      return;
    }

    // Accumulate payload and delimiter into CRC-32
    runningCrc = crc32Update(runningCrc, payload, strlen(payload));
    runningCrc = crc32Update(runningCrc, "\n", 1);

    // Render primitive to TFT display
    renderPrimitive(payload);
    ++receivedChunks;
    return;
  }

  if (strcmp(kind, "frame_end") == 0) {
    uint32_t fid = doc["body"]["frame_id"];
    unsigned chunks = doc["body"]["chunks"] | 0U;
    uint32_t expectedCrc = doc["body"]["checksum"] | 0U;

    if (frameState != FRAME_RECEIVING || fid != activeFrameId) {
      frameState = FRAME_IDLE;
      Bridge.notify("sx_event", "resync", String(activeSession), acknowledgedFrameId, "FRAME REJECTED", ++eventSeq);
      return;
    }

    if (receivedChunks != expectedChunks || chunks != expectedChunks) {
      frameState = FRAME_IDLE;
      Bridge.notify("sx_event", "resync", String(activeSession), acknowledgedFrameId, "CHUNK COUNT MISMATCH", ++eventSeq);
      return;
    }

    if (runningCrc != expectedCrc) {
      frameState = FRAME_IDLE;
      Bridge.notify("sx_event", "resync", String(activeSession), acknowledgedFrameId, "CRC MISMATCH", ++eventSeq);
      return;
    }

    // Frame completely verified and rendered with CRC integrity
    acknowledgedFrameId = activeFrameId;
    frameState = FRAME_IDLE;
    Bridge.notify("sx_event", "ack", String(activeSession), acknowledgedFrameId, "", ++eventSeq);
    return;
  }
}

// ---------------------------------------------------------------------------
// Joystick & Rotary Encoder Sampling Loop
// ---------------------------------------------------------------------------
void pollInputs() {
  if (!guiActive || !controlsEnabled) return; // Prevent unconnected floating analog pins from flooding bridge
  uint32_t now = millis();

  // 1. Rotary Encoder Quadrature Decoding (Sampled every loop)
  uint8_t clk = digitalRead(ENC_CLK_PIN);
  if (clk != lastClkState) {
    if (clk == LOW) { // Falling edge on CLK
      uint8_t dt = digitalRead(ENC_DT_PIN);
      // Debounce & rate limiting: enforce >= 20ms between distinct detents
      if (now - lastEncoderEvent >= 20) {
        if (dt != clk) {
          // Clockwise rotation -> scroll forward (DOWN)
          Bridge.notify("sx_event", "action", String(activeSession), acknowledgedFrameId, "DOWN", ++eventSeq);
        } else {
          // Counter-clockwise rotation -> scroll backward (UP)
          Bridge.notify("sx_event", "action", String(activeSession), acknowledgedFrameId, "UP", ++eventSeq);
        }
        lastEncoderEvent = now;
      }
    }
    lastClkState = clk;
  }

  // 2. 50 Hz Joystick & Push Button Sampling
  if (now - lastJoySample < 20) return;
  lastJoySample = now;

  int rawX = analogRead(JOY_X_PIN);
  int rawY = analogRead(JOY_Y_PIN);
  int sel = digitalRead(JOY_SEL_PIN);
  int back = digitalRead(ENC_SW_PIN);

  // 12-bit ADC (0 - 4095). Neutral center range: 1200 - 2800
  const char *action = nullptr;

  if (sel == LOW && lastSelState == HIGH) {
    action = "SELECT"; // Joystick Click -> Select
  } else if (back == LOW && lastBackState == HIGH) {
    action = "BACK";   // Encoder Push -> Back/Cancel
  } else if (joyArmed) {
    if (rawX < 800) {
      action = "LEFT";
      joyArmed = false;
    } else if (rawX > 3200) {
      action = "RIGHT";
      joyArmed = false;
    } else if (rawY < 800) {
      action = "UP";
      joyArmed = false;
    } else if (rawY > 3200) {
      action = "DOWN";
      joyArmed = false;
    }
  }

  // Re-arm joystick when returned to neutral deadzone
  if (!joyArmed && rawX >= 1200 && rawX <= 2800 && rawY >= 1200 && rawY <= 2800) {
    joyArmed = true;
  }

  lastSelState = sel;
  lastBackState = back;

  if (action) {
    Bridge.notify("sx_event", "action", String(activeSession), acknowledgedFrameId, String(action), ++eventSeq);
  }
}

// ---------------------------------------------------------------------------
// QMC5883P Magnetometer Sampling & RPC Callbacks
// ---------------------------------------------------------------------------
bool qmcWrite(uint8_t reg, uint8_t value) {
  Wire.beginTransmission(QMC5883P_ADDR);
  size_t written = Wire.write(reg);
  written += Wire.write(value);
  bool ok = (Wire.endTransmission() == 0 && written == 2);
  if (!ok) ++i2cErrors;
  return ok;
}

bool qmcRead(uint8_t reg, uint8_t *data, uint8_t count) {
  Wire.beginTransmission(QMC5883P_ADDR);
  size_t written = Wire.write(reg);
  if (Wire.endTransmission(false) != 0 || written != 1) {
    ++i2cErrors;
    return false;
  }
  uint8_t readCount = Wire.requestFrom((uint8_t)QMC5883P_ADDR, count);
  if (readCount != count) {
    ++i2cErrors;
    return false;
  }
  for (unsigned i = 0; i < count; ++i) {
    int value = Wire.read();
    if (value < 0) {
      ++i2cErrors;
      return false;
    }
    data[i] = (uint8_t)value;
  }
  return true;
}

void pollMagnetometer() {
  uint32_t now = millis();
  if (int32_t(now - qmcNext) < 0) return;
  uint8_t status, bytes[6];
  switch (qmcPhase) {
    case Probe:
      if (!qmcRead(QMC_REG_CHIP_ID, &status, 1) || status != 0x80) {
        break;
      }
      detectedChipId = status;
      if (!qmcWrite(QMC_REG_CTL2, 0x80)) {
        break;
      }
      qmcPhase = Configure;
      qmcNext = now + 20;
      return;

    case Configure:
      if (!qmcWrite(0x29, 0x06) || !qmcWrite(QMC_REG_CTL2, 0x08) ||
          !qmcWrite(QMC_REG_CTL1, 0xC3)) {
        break;
      }
      qmcPhase = Settle;
      qmcNext = now + 100;
      return;

    case Settle:
      lastValidVector = now;
      qmcPhase = Sampling;
      // fall through

    case Sampling:
      if (now - lastValidVector > 3000) {
        ++recoveryAttempts;
        break;
      }
      if (!qmcRead(QMC_REG_STATUS, &status, 1)) {
        break;
      }
      if (!(status & 1)) {
        qmcNext = now + 10; // Check again in 10ms if conversion not complete yet
        return;
      }
      ++drdyCount;
      if (!qmcRead(QMC_REG_DATA, bytes, 6)) {
        break;
      }
      if (status & 2) {
        ++overflowCount;
        qmcNext = now + 90;
        return;
      }
      int16_t x = int16_t(bytes[0] | (uint16_t(bytes[1]) << 8));
      int16_t y = int16_t(bytes[2] | (uint16_t(bytes[3]) << 8));
      int16_t z = int16_t(bytes[4] | (uint16_t(bytes[5]) << 8));
      if (!(x || y || z)) {
        qmcNext = now + 90;
        return;
      }
      bool emitNow = false;
      char snapSession[24] = {0};
      uint32_t snapTick = 0;

      if (k_mutex_lock(&telemetryMutex, K_MSEC(20)) == 0) {
        lastAxes[0] = x;
        lastAxes[1] = y;
        lastAxes[2] = z;
        lastValidVector = now;
        ++validSampleCount;
        if (hostSession) {
          emitNow = true;
          strncpy(snapSession, activeSession, sizeof(snapSession) - 1);
          snapTick = hostTick;
        }
        k_mutex_unlock(&telemetryMutex);
      }
      qmcNext = now + 90; // Maintain steady ~10Hz rate

      if (emitNow) {
        char payload[32];
        snprintf(payload, sizeof(payload), "%d,%d,%d", x, y, z);
        Bridge.notify("sx_event", "compass", String(snapSession), snapTick, String(payload), ++eventSeq);
        if (k_mutex_lock(&telemetryMutex, K_MSEC(20)) == 0) {
          ++emittedCount;
          k_mutex_unlock(&telemetryMutex);
        }
      }
      return;
  }
  qmcPhase = Probe;
  qmcNext = now + 1000;
}

// ---------------------------------------------------------------------------
// Dedicated Lightweight RPCs for Navigation-Only / Sensor-Only Operation
// ---------------------------------------------------------------------------
String onSensorHeartbeat(String session, uint32_t tick) {
  uint32_t now = millis();
  uint32_t vCount = 0;
  uint32_t ageMs = 999999;
  int16_t ax[3] = {0, 0, 0};

  if (k_mutex_lock(&telemetryMutex, K_MSEC(50)) == 0) {
    if (session.length() > 0 && session.length() < sizeof(activeSession)) {
      strncpy(activeSession, session.c_str(), sizeof(activeSession) - 1);
      hostSession = true;
    }
    hostTick = tick;
    vCount = validSampleCount;
    if (lastValidVector > 0 && now >= lastValidVector) {
      ageMs = now - lastValidVector;
    }
    ax[0] = lastAxes[0];
    ax[1] = lastAxes[1];
    ax[2] = lastAxes[2];
    k_mutex_unlock(&telemetryMutex);
  }

  char buf[80];
  snprintf(buf, sizeof(buf), "OK,%lu,%lu,%d,%d,%d",
           (unsigned long)vCount, (unsigned long)ageMs, ax[0], ax[1], ax[2]);
  return String(buf);
}

String onMagTelemetry() {
  uint32_t now = millis();
  uint8_t chipId = 0;
  unsigned phase = 0;
  uint32_t err = 0, drdy = 0, ovl = 0, valid = 0, emit = 0, rec = 0, age = 999999;

  if (k_mutex_lock(&telemetryMutex, K_MSEC(50)) == 0) {
    chipId = detectedChipId;
    phase = (unsigned)qmcPhase;
    err = i2cErrors;
    drdy = drdyCount;
    ovl = overflowCount;
    valid = validSampleCount;
    emit = emittedCount;
    rec = recoveryAttempts;
    if (lastValidVector > 0 && now >= lastValidVector) {
      age = now - lastValidVector;
    }
    k_mutex_unlock(&telemetryMutex);
  }

  char buf[160];
  snprintf(buf, sizeof(buf),
           "{\"id\":%u,\"phase\":%u,\"err\":%lu,\"drdy\":%lu,\"ovl\":%lu,\"valid\":%lu,\"emit\":%lu,\"rec\":%lu,\"age\":%lu}",
           chipId, phase, (unsigned long)err, (unsigned long)drdy,
           (unsigned long)ovl, (unsigned long)valid, (unsigned long)emit,
           (unsigned long)rec, (unsigned long)age);
  return String(buf);
}

// ---------------------------------------------------------------------------
// Setup & Main Loop
// ---------------------------------------------------------------------------
char dispatchBuffer[MaxRecord + 1];

void setup() {
  // Pin Modes
  pinMode(JOY_SEL_PIN, INPUT_PULLUP);
  pinMode(ENC_SW_PIN, INPUT_PULLUP);
  pinMode(ENC_CLK_PIN, INPUT_PULLUP);
  pinMode(ENC_DT_PIN, INPUT_PULLUP);
  lastClkState = digitalRead(ENC_CLK_PIN);
  analogReadResolution(12);

  // Initialize Display with hardware reset pulse and SPI remux
  pinMode(TFT_CS, OUTPUT);
  digitalWrite(TFT_CS, HIGH); // Deselect
  pinMode(TFT_DC, OUTPUT);
  digitalWrite(TFT_DC, HIGH);
  pinMode(TFT_RST, OUTPUT);
  digitalWrite(TFT_RST, HIGH);
  delay(10);
  digitalWrite(TFT_RST, LOW);  // Active LOW reset pulse
  delay(20);
  digitalWrite(TFT_RST, HIGH);
  delay(120);

  SPI.begin();
  tft.begin();
  tft.setRotation(1); // 320x240 landscape
  tft.fillScreen(0x10A2); // Charcoal background #101820
  tft.setCursor(8, 8);
  tft.setTextSize(2);
  tft.setTextColor(0x2CF2); // Teal
  tft.println("SURVIVE-X");
  tft.setTextSize(1);
  tft.setTextColor(0xF79E); // Ivory
  tft.println("STM32 Companion Booted");
  tft.println("Awaiting Host Link...");

  // Initialize I2C for Magnetometer (100kHz standard mode)
  Wire.begin();
  Wire.setClock(100000);

  // Initialize Router Bridge RPC
  for (int i = 0; i < 2; ++i) {
    recordSlots[i].length = recordSlots[i].nextPart = recordSlots[i].partCount = recordSlots[i].lastPartLen = 0;
    recordSlots[i].ready = false;
  }
  activeSlot = drainSlot = 0;

  Bridge.begin();
  Bridge.provide("sx_part", acceptPart);
  Bridge.provide_safe("sx_sensor_heartbeat", onSensorHeartbeat);
  Bridge.provide_safe("sx_mag_telemetry", onMagTelemetry);

  // Notify Linux Host that MCU has booted
  Bridge.notify("sx_event", "boot", "", 0, "", 1);
}

void loop() {
  for (int d = 0; d < 2; ++d) {
    bool hasRecord = false;
    if (recordSlots[drainSlot].ready) {
      if (k_mutex_lock(&recordMutex, K_MSEC(10)) == 0) {
        if (recordSlots[drainSlot].ready) {
          memcpy(dispatchBuffer, recordSlots[drainSlot].buffer, recordSlots[drainSlot].length);
          dispatchBuffer[recordSlots[drainSlot].length] = '\0';
          recordSlots[drainSlot].ready = false;
          recordSlots[drainSlot].length = recordSlots[drainSlot].nextPart = 0;
          recordSlots[drainSlot].partCount = recordSlots[drainSlot].lastPartLen = 0;
          drainSlot = 1 - drainSlot;
          hasRecord = true;
        }
        k_mutex_unlock(&recordMutex);
      }
    }

    if (hasRecord) {
      processProtocolRecord(dispatchBuffer);
      pollMagnetometer(); // Interleave sensor polling after each record to guarantee responsiveness
    } else {
      break;
    }
  }

  pollInputs();
  pollMagnetometer();
}
