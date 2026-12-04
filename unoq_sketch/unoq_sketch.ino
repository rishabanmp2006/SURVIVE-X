// SURVIVE-X STM32 Companion Firmware for Arduino UNO Q (STM32U585)
//
// Hardware Interfaces:
// - ILI9341 2.8" SPI TFT (320x240 landscape): CS=D10, DC=D9, RST=D8, SCK=D13, MOSI=D11
// - 2-Axis Analog Joystick: X=A0 (ADC), Y=A1 (ADC), SW=D4 (INPUT_PULLUP)
// - Tactile Back Button: D2 (INPUT_PULLUP)
// - QMC5883P I2C Magnetometer: dedicated SDA/SCL header (3.3V, 100kHz), Address 0x2C (Chip ID 0x80)
// - Host Communication: Arduino_RouterBridge RPC (MessagePack over internal router)

#include <Arduino.h>
#include "dial_motion.h"
#include "neon_wallpaper.h"
#include "tft_transfer.h"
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

// Touch Controller (XPT2046) SPI Backend Selection (Stage 6.1.1)
// 1 = Software SPI (Default for demo build - dedicated wiring)
// 0 = Hardware SPI (Shared SPI bus for future perfboard assembly)
#ifndef TOUCH_USE_SOFT_SPI
#define TOUCH_USE_SOFT_SPI 1
#endif

#define TOUCH_CS_PIN    6   // D6 (Dedicated Touch Chip Select, Active LOW)
#define TOUCH_CLK_PIN   7   // D7 (Software SPI Clock)
#define TOUCH_MOSI_PIN  A2  // A2 (Software SPI MOSI / T_DIN)
#define TOUCH_MISO_PIN  A3  // A3 (Software SPI MISO / T_DO)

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
bool touchEnabled=false;
bool controlsEnabled = false; // Suppresses floating pin noise until explicitly configured
bool joystickEnabled = false;
bool encoderEnabled = false;

// Boot Screen & Structured Handshake State (Stage 6.3.1)
bool bootScreenActive = true;
bool firstFrameDrawn = false;
bool bootDirty = false;
uint32_t bootStartMs = 0;
uint32_t lastBootAnimMs = 0;
int bootAnimPos = 0;
int bootAnimDir = 1;
char bootHostStage[24] = "LINUX RUNTIME";
char bootHostDetail[36] = "Awaiting host...";
bool bootHostReady = false;
uint8_t lastBootQmcPhase = 255;
bool lastBootHostSession = false;
bool lastBootDelayed = false;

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
// Input Debouncing & Peripheral Fault Tolerance State (Stage 6.6.3.1)
// ---------------------------------------------------------------------------
enum PeriphHealth {
  PERIPH_DISABLED = 0,
  PERIPH_WARMING = 1,
  PERIPH_OK = 2,
  PERIPH_FAULT_UNSTABLE = 3,
  PERIPH_FAULT_RANGE = 4,
  PERIPH_FAULT_STUCK = 5,
  PERIPH_FAULT_NOISE = 6
};

const char *periphHealthStr(uint8_t h) {
  switch ((PeriphHealth)h) {
    case PERIPH_OK: return "OK";
    case PERIPH_WARMING: return "WARMING";
    case PERIPH_FAULT_UNSTABLE: return "FAULT_UNSTABLE";
    case PERIPH_FAULT_RANGE: return "FAULT_RANGE";
    case PERIPH_FAULT_STUCK: return "FAULT_STUCK";
    case PERIPH_FAULT_NOISE: return "FAULT_NOISE";
    default: return "DISABLED";
  }
}

uint32_t lastJoySample = 0;
bool joyArmed = false;
int lastSelState = HIGH;
int lastBackState = HIGH;
uint8_t lastClkState = HIGH;
uint32_t lastEncoderEvent = 0;
uint32_t lastDebounceTime = 0;

// Joystick calibration, health & diagnostic telemetry
int joyCenterX = 2048, joyCenterY = 2048;
int joyCalMinX = 0, joyCalMaxX = 4095, joyCalMinY = 0, joyCalMaxY = 4095;
int joyMinX = 4095, joyMaxX = 0, joyMinY = 4095, joyMaxY = 0;
int joyLastX = 2048, joyLastY = 2048;
int joyLastSpreadX = 0, joyLastSpreadY = 0;
int joyDeadzone = 450;
int joyTrigger = 950;
bool joyInvertX = false, joyInvertY = false, joySwapAxes = false;
uint32_t joySamples = 0, joyEventsEmitted = 0;
uint32_t joyHoldStart = 0, joyLastRepeat = 0;
uint8_t joyHoldRepeats = 0;
const char *joyHeldDir = nullptr;
bool joyDiagActive = false;

PeriphHealth joyHealth = PERIPH_DISABLED;
PeriphHealth encHealth = PERIPH_DISABLED;
uint8_t joyNeutralCount = 0;
uint8_t joyInstabilityStreak = 0;
uint8_t joyRangeStreak = 0;
uint32_t joyFaultCount = 0, joyRecoveryCount = 0, joySuppressedCount = 0;
uint32_t encFaultCount = 0, encSuppressedCount = 0;
uint32_t lastPeriphNotifyMs = 0;
uint32_t encCooldownUntil = 0;
uint32_t encStableHighSince = 0;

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
// Rasterizer: Polygon Scanline Fill & Pre-Parsed Draw Primitives (Stage 6.2.3)
// ---------------------------------------------------------------------------
constexpr unsigned MaxParsedOps = 320;
constexpr unsigned MaxTextPool = 4096;
constexpr unsigned MaxPolyPool = 16;

ParsedOp parsedOps[MaxParsedOps];
unsigned parsedCount = 0;
char textPool[MaxTextPool];
unsigned textPoolLen = 0;
int16_t polyPool[MaxPolyPool][14];
unsigned polyPoolCount = 0;

void fillParsedPolygon(int polyIdx, uint16_t color, Adafruit_GFX &surface, int top, int bandH) {
  const int16_t *pts = polyPool[polyIdx];
  int x[7], y[7], lo = 239, hi = 0;
  for (int i = 0; i < 7; ++i) {
    x[i] = pts[i * 2];
    y[i] = pts[i * 2 + 1];
    lo = min(lo, y[i]);
    hi = max(hi, y[i]);
  }
  for (int row = lo; row <= hi; ++row) {
    if (row < top || row >= top + bandH) continue;
    int cuts[7], count = 0;
    for (int i = 0, j = 6; i < 7; j = i++) {
      if ((y[i] > row) == (y[j] > row)) continue;
      int cross = x[i] + (row - y[i]) * (x[j] - x[i]) / (y[j] - y[i]);
      int pos = count++;
      while (pos && cuts[pos - 1] > cross) { cuts[pos] = cuts[pos - 1]; --pos; }
      cuts[pos] = cross;
    }
    for (int k = 1; k < count; k += 2) {
      surface.drawFastHLine(cuts[k - 1], row - top, cuts[k] - cuts[k - 1] + 1, color);
    }
  }
}

// ---------------------------------------------------------------------------
// Draw Primitive Dispatcher
// ---------------------------------------------------------------------------
// Validated commands occupy only the bounded primitive, text and polygon pools.
GFXcanvas16 band(320, 16);
uint32_t maxRenderMs = 0, maxMagGapMs = 0;
void pollMagnetometer();
void pollInputs();
void pollTouch();

GFXcanvas16 dial(81,81);
int dialX = 120, dialY = 60;
bool animating=false;
float shownAngle=0, targetAngle=0;
uint16_t dialColor=0, dialBg=0;
uint32_t arrowDeadline=0, lastStep=0, commitMillis=0, commitTick=0;

enum ArrowDisappearReason {
  ARROW_REASON_NONE = 0,
  ARROW_REASON_LEASE_EXPIRED = 1,
  ARROW_REASON_EXPLICIT_CLEAR = 2
};
uint32_t leaseExpirationCount = 0;
uint32_t dialFramesRendered = 0;
uint8_t lastArrowDisappearReason = ARROW_REASON_NONE;
bool arrowPendingRenewal = false;
uint32_t arrowPendingTtl = 0;
bool pendingLeaseUpdate = false;
bool pendingLeaseClear = false;
float pendingLeaseTarget = 0.0f;
uint32_t pendingLeaseDeadline = 0;

// Touch calibration affine parameters for local instant feedback
bool hasTouchCal = false;
float calA0 = 0.0f, calA1 = 0.0f, calA2 = 0.0f;
float calB0 = 0.0f, calB1 = 0.0f, calB2 = 0.0f;

// Touch diagnostic counters
uint32_t touchTotalSamples = 0, touchMaxGapUs = 0;
uint32_t touchStartUs = 0, touchDrawUs = 0, touchReleaseUs = 0;
uint32_t touchDownSeq = 0, touchUpSeq = 0;
bool touchDown = false;

uint32_t touchDownCount = 0;
uint32_t touchUpCount = 0;
uint32_t touchShortTapCount = 0;
int touchZMin = 4095;
int touchZMax = 0;
int touchLastRaw[3] = {0, 0, 0};

void paintDial(bool valid) {
  dial.fillScreen(dialBg);
  dial.drawCircle(40,40,39,0x3188);
  if (valid) {
    float t=shownAngle*PI/180, sn=sin(t), cs=cos(t);
    int x[4],y[4];
    const int px[]={0,17,0,-17}, py[]={-34,20,11,20};
    for(int i=0;i<4;i++) {
      x[i]=40+lround(px[i]*cs-py[i]*sn);
      y[i]=40+lround(px[i]*sn+py[i]*cs);
    }
    dial.fillTriangle(x[0],y[0],x[1],y[1],x[2],y[2],dialColor);
    dial.fillTriangle(x[0],y[0],x[2],y[2],x[3],y[3],dialColor);
  }
}

void transferRegion(int x, int y, int width, int rows, const uint16_t *pixels, int stride) {
  static uint8_t wire[640];
  tft.startWrite();
  tft.setAddrWindow(x, y, width, rows);
  transferPixelRows(SPI, pixels, stride, width, rows, wire);
  tft.endWrite();
}

void animateDial() {
  uint32_t now = millis();
  bool applyLease = false;
  bool clearLease = false;
  float newTarget = 0.0f;
  uint32_t newDeadline = 0;
  if (pendingLeaseUpdate && k_mutex_lock(&telemetryMutex, K_MSEC(5)) == 0) {
    if (pendingLeaseUpdate) {
      applyLease = true;
      clearLease = pendingLeaseClear;
      newTarget = pendingLeaseTarget;
      newDeadline = pendingLeaseDeadline;
      pendingLeaseUpdate = false;
    }
    k_mutex_unlock(&telemetryMutex);
  }
  bool navScreen = (guiActive && strcmp(activeScreen, "NAVIGATION") == 0);
  if (applyLease) {
    if (clearLease) {
      animating = false;
      lastArrowDisappearReason = ARROW_REASON_EXPLICIT_CLEAR;
      if (navScreen) {
        paintDial(false);
        transferRegion(dialX, dialY, 81, 81, dial.getBuffer(), 81);
      }
      return;
    }
    bool wasAnimating = animating;
    targetAngle = dialNorm360(newTarget);
    arrowDeadline = newDeadline;
    bool fresh = dialFresh(arrowDeadline, now);
    if (!wasAnimating && fresh) {
      shownAngle = targetAngle;
      if (navScreen) {
        paintDial(true);
        transferRegion(dialX, dialY, 81, 81, dial.getBuffer(), 81);
      }
      ++dialFramesRendered;
      lastStep = now;
    }
    animating = fresh;
  }
  if (!animating) return;
  bool fresh = dialFresh(arrowDeadline, now);
  if (!fresh) {
    animating = false;
    ++leaseExpirationCount;
    lastArrowDisappearReason = ARROW_REASON_LEASE_EXPIRED;
    if (navScreen) {
      paintDial(false);
      transferRegion(dialX, dialY, 81, 81, dial.getBuffer(), 81);
    }
    return;
  }
  if (now - lastStep < 32) return;
  float diff = dialDifference(targetAngle, shownAngle);
  if (fabsf(diff) < 0.05f) {
    shownAngle = targetAngle;
    return;
  }

  // Proportional easing with shortest-arc stepping
  shownAngle = dialStep(targetAngle, shownAngle, min(now-lastStep, (uint32_t)64));
  if (navScreen) {
    paintDial(true);
    // The rotating needle lies within 34 pixels of centre. The outer ring is static.
    transferRegion(dialX+6, dialY+6, 69, 69, dial.getBuffer()+6*81+6, 81);
  }
  ++dialFramesRendered;
  lastStep = now;
}

bool parseOp(JsonArrayConst op) {
  if (op[0] == "b") {
    for (unsigned i = 1; i < op.size(); ++i)
      if (!parseOp(op[i])) return false;
    return true;
  }
  if (parsedCount >= MaxParsedOps) return false;
  ParsedOp &p = parsedOps[parsedCount];
  memset(&p, 0, sizeof(p));

  if (op[0] == "a" && (op.size() == 5 || op.size() >= 7) && dial.getBuffer()) {
    p.kind = 'a';
    p.a = op[1].as<int>();
    p.color = op[2].as<uint16_t>();
    p.color2 = op[3].as<uint16_t>();
    p.expiry = op[4].as<uint32_t>();
    if (op.size() >= 7) {
      p.b = constrain(op[5].as<int>() - 40, 0, 239);
      p.c = constrain(op[6].as<int>() - 40, 0, 159);
    } else {
      p.b = 219;
      p.c = 60;
    }
    p.minY = p.c;
    p.maxY = p.c + 80;
    ++parsedCount;
    return true;
  }
  if (op[0] == "w" && op.size() == 5) {
    int x = op[1], y = op[2], w = op[3], h = op[4];
    if (x < 0 || y < 0 || w <= 0 || h <= 0 || x + w > 320 || y + h > 240) return false;
    p.kind = 'w';
    p.a = x; p.b = y; p.c = w; p.d = h;
    p.minY = y;
    p.maxY = y + h - 1;
    ++parsedCount;
    return true;
  }
  if ((op[0] == "r" && op.size() == 7) || (op[0] == "R" && op.size() == 8)) {
    int x = op[1], y = op[2], w = op[3], h = op[4];
    if (x < 0 || y < 0 || w <= 0 || h <= 0 || x + w > 320 || y + h > 240) return false;
    p.kind = 'r';
    p.a = x; p.b = y; p.c = w; p.d = h;
    p.color = op[5].as<uint16_t>();
    uint8_t hasStroke = op[6].isNull() ? 0 : 1;
    uint8_t rad = (op.size() == 8) ? (uint8_t)constrain(op[7].as<int>(), 0, 15) : 0;
    p.flags = (uint8_t)(hasStroke | (rad << 1));
    p.color2 = hasStroke ? op[6].as<uint16_t>() : 0;
    p.minY = y;
    p.maxY = y + h - 1;
    ++parsedCount;
    return true;
  }
  if (op[0] == "l" && op.size() == 6) {
    int x1 = op[1], y1 = op[2], x2 = op[3], y2 = op[4];
    p.kind = 'l';
    p.a = x1; p.b = y1; p.c = x2; p.d = y2;
    p.color = op[5].as<uint16_t>();
    p.minY = min(y1, y2);
    p.maxY = max(y1, y2);
    ++parsedCount;
    return true;
  }
  if (op[0] == "p" && op.size() == 9) {
    if (polyPoolCount >= MaxPolyPool) return false;
    int16_t lo = 239, hi = 0;
    for (int i = 0; i < 7; ++i) {
      int16_t px = op[i + 2][0];
      int16_t py = op[i + 2][1];
      polyPool[polyPoolCount][i * 2] = px;
      polyPool[polyPoolCount][i * 2 + 1] = py;
      lo = min(lo, py);
      hi = max(hi, py);
    }
    p.kind = 'p';
    p.a = polyPoolCount++;
    p.color = op[1].as<uint16_t>();
    p.minY = lo;
    p.maxY = hi;
    ++parsedCount;
    return true;
  }
  if (op[0] == "t" && op.size() == 6) {
    const char *textStr = op[5];
    if (!textStr) return false;
    size_t len = strlen(textStr);
    if (textPoolLen + len + 1 > MaxTextPool) return false;
    p.kind = 't';
    p.a = op[1].as<int>();
    p.b = op[2].as<int>();
    p.flags = (uint8_t)op[3].as<int>();
    p.color = op[4].as<uint16_t>();
    p.c = (int16_t)textPoolLen;
    p.d = (int16_t)len;
    memcpy(textPool + textPoolLen, textStr, len + 1);
    textPoolLen += len + 1;
    p.minY = p.b;
    p.maxY = p.b + 8 * max(1, (int)p.flags) - 1;
    ++parsedCount;
    return true;
  }
  return false;
}

void drawParsedOp(const ParsedOp &p, Adafruit_GFX &surface, int top, bool buffered) {
  if (p.kind == 'a') {
    if (!buffered || top <= p.c) {
      dialX = p.b;
      dialY = p.c;
      targetAngle = dialNorm360((float)p.a);
      dialColor = p.color;
      dialBg = p.color2;
      if (!animating) shownAngle = targetAngle;
      int32_t remaining = int32_t(p.expiry - commitTick);
      uint32_t ttl = constrain(remaining, 0, 3000);
      arrowPendingTtl = ttl;
      arrowPendingRenewal = true;
      arrowDeadline = millis() + ttl;
      animating = dialFresh(arrowDeadline, millis());
      paintDial(animating);
    }
    if (!buffered) transferRegion(dialX, dialY, 81, 81, dial.getBuffer(), 81);
    else if (top <= dialY + 80 && top + 16 > dialY) {
      // Clip band slice of dial(81, 81) into band(320, 16)
      int y0 = max(top, dialY);
      int y1 = min(top + 16, dialY + 81);
      uint16_t *dst = band.getBuffer();
      const uint16_t *src = dial.getBuffer();
      for (int y = y0; y < y1; ++y) {
        memcpy(&dst[(y - top) * 320 + dialX], &src[(y - dialY) * 81], 81 * sizeof(uint16_t));
      }
    }
    return;
  }
  if (p.kind == 'w') {
    if (buffered) {
      int y0 = max((int)p.b, top);
      int y1 = min((int)(p.b + p.d), top + 16);
      uint16_t *dst = band.getBuffer();
      for (int y = y0; y < y1; ++y) {
        memcpy(&dst[(y - top) * 320 + p.a], &neonWallpaper[y * 320 + p.a], (size_t)p.c * sizeof(uint16_t));
      }
    } else {
      transferRegion(p.a, p.b, p.c, p.d, &neonWallpaper[p.b * 320 + p.a], 320);
    }
    return;
  }
  if (p.kind == 'r') {
    if (p.a <= dialX + 40 && p.a + p.c > dialX + 40 && p.b <= dialY + 40 && p.b + p.d > dialY + 40) {
      if (!activeIsDelta || strcmp(activeScreen, "NAVIGATION") != 0) animating = false;
    }
    uint8_t rad = (p.flags >> 1) & 0x0F;
    bool hasStroke = (p.flags & 1) != 0;
    if (rad > 0) {
      surface.fillRoundRect(p.a, p.b - top, p.c, p.d, rad, p.color);
      if (hasStroke) surface.drawRoundRect(p.a, p.b - top, p.c, p.d, rad, p.color2);
    } else {
      surface.fillRect(p.a, p.b - top, p.c, p.d, p.color);
      if (hasStroke) surface.drawRect(p.a, p.b - top, p.c, p.d, p.color2);
    }
    return;
  }
  if (p.kind == 'l') {
    surface.drawLine(p.a, p.b - top, p.c, p.d - top, p.color);
    return;
  }
  if (p.kind == 'p') {
    fillParsedPolygon(p.a, p.color, surface, top, buffered ? 16 : 240);
    return;
  }
  if (p.kind == 't') {
    surface.setCursor(p.a, p.b - top);
    surface.setTextSize(p.flags);
    surface.setTextColor(p.color);
    surface.print(textPool + p.c);
  }
}

// The band retains screen x coordinates, so GFX rasterization stays identical.
bool insideRect(const ParsedOp &op, const ParsedOp &rect) {
  if (op.minY < rect.b || op.maxY >= rect.b + rect.d) return false;
  int left = op.a, right = left;
  switch (op.kind) {
    case 'w':
    case 'r': right = left + op.c - 1; break;
    case 't': right = left + 6 * op.flags * op.d - 1; break;
    case 'l': left = min(op.a, op.c); right = max(op.a, op.c); break;
    case 'a': left = op.b; right = left + 80; break;
    case 'p':
      left = right = polyPool[op.a][0];
      for (int i = 2; i < 14; i += 2) {
        left = min(left, (int)polyPool[op.a][i]);
        right = max(right, (int)polyPool[op.a][i]);
      }
      break;
    default: return false;
  }
  return left >= rect.a && right < rect.a + rect.c;
}

void paintRegion(unsigned first, unsigned end, int x, int y, int width, int height, bool clearBand) {
  for (int top = y; top < y + height; top += 16) {
    int rows = min(16, y + height - top);
    if (clearBand) band.fillScreen(0);
    for (unsigned j = first; j < end; ++j) {
      if (parsedOps[j].maxY >= top && parsedOps[j].minY < top + rows)
        drawParsedOp(parsedOps[j], band, top, true);
    }
    transferRegion(x, top, width, rows, band.getBuffer()+x, 320);
    pollTouch();
    pollInputs();
    pollMagnetometer();
  }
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
    if (animating) {
      paintDial(false);
      transferRegion(dialX, dialY, 81, 81, dial.getBuffer(), 81);
      animating=false;
    }
    touchDown = false;
    hasTouchCal = false;
    touchEnabled = doc["body"]["touch"] | false;
    controlsEnabled = doc["body"]["controls"] | false;
    joystickEnabled = doc["body"]["joy_enabled"].is<bool>() ? doc["body"]["joy_enabled"].as<bool>() : controlsEnabled;
    encoderEnabled = doc["body"]["enc_enabled"].is<bool>() ? doc["body"]["enc_enabled"].as<bool>() : controlsEnabled;
    joyArmed = false;
    joyNeutralCount = 0;
    joyInstabilityStreak = 0;
    joyRangeStreak = 0;
    joyHealth = joystickEnabled ? PERIPH_WARMING : PERIPH_DISABLED;
    encHealth = encoderEnabled ? PERIPH_OK : PERIPH_DISABLED;
    if (doc["body"].containsKey("touch_cal")) {
      JsonArrayConst cal = doc["body"]["touch_cal"];
      if (cal.size() == 6) {
        calA0 = cal[0].as<float>();
        calA1 = cal[1].as<float>();
        calA2 = cal[2].as<float>();
        calB0 = cal[3].as<float>();
        calB1 = cal[4].as<float>();
        calB2 = cal[5].as<float>();
        hasTouchCal = true;
      }
    }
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
    parsedCount = textPoolLen = polyPoolCount = 0;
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

    if (fid != activeFrameId || idx != receivedChunks || !payload || idx >= expectedChunks || strlen(payload)>MaxPayload) {
      // Chunk out of order, missing, or frame ID mismatch -> mark corrupt
      frameState = FRAME_CORRUPT;
      return;
    }

    // Accumulate payload and delimiter into CRC-32
    runningCrc = crc32Update(runningCrc, payload, strlen(payload));
    runningCrc = crc32Update(runningCrc, "\n", 1);

    // Decode into the transaction pools. Only a valid frame_end may paint.
    JsonDocument ops;
    if (deserializeJson(ops, payload) || !parseOp(ops.as<JsonArrayConst>())) {
      frameState = FRAME_CORRUPT;
      return;
    }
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

    uint32_t start = millis();
    commitMillis=start; commitTick=doc["t_ms"] | 0U;

    if (!activeIsDelta || strcmp(activeScreen,"NAVIGATION")) animating=false;
    if (!activeIsDelta && band.getBuffer()) {
      // Preserve FULL semantics even for clipped or transparent first primitives.
      const ParsedOp &first = parsedOps[0];
      bool opaque = parsedCount && (first.kind == 'r' || first.kind == 'w') && first.a == 0 && first.b == 0 &&
                    first.c == 320 && first.d == 240;
      paintRegion(0, parsedCount, 0, 0, 320, 240, !opaque);
    } else {
      for (unsigned i = 0; i < parsedCount;) {
        const ParsedOp &base = parsedOps[i];
        if ((base.kind == 'r' || base.kind == 'w') && band.getBuffer()) {
          unsigned end = i + 1;
          while (end < parsedCount && insideRect(parsedOps[end], base)) ++end;
          paintRegion(i, end, base.a, base.b, base.c, base.d, false);
          i = end;
        } else {
          drawParsedOp(base, tft, 0, false);
          ++i;
          pollTouch();
          pollInputs();
          pollMagnetometer();
        }
      }
    }
    uint32_t renderDuration = millis() - start;
    maxRenderMs = max(maxRenderMs, renderDuration);
    commitMillis = millis(); // Re-anchor commitMillis after render completion so lease does not expire during render
    if (arrowPendingRenewal) {
      arrowDeadline = commitMillis + arrowPendingTtl;
      animating = dialFresh(arrowDeadline, millis());
      arrowPendingRenewal = false;
    }
    acknowledgedFrameId = activeFrameId;
    frameState = FRAME_IDLE;
    firstFrameDrawn = true;
    bootScreenActive = false;
    Bridge.notify("sx_event", "ack", String(activeSession), acknowledgedFrameId, "", ++eventSeq);
    return;
  }
}

// ---------------------------------------------------------------------------
// Joystick & Rotary Encoder Sampling Loop
// ---------------------------------------------------------------------------
// ---------------------------------------------------------------------------
// Joystick & Rotary Encoder Sampling Loop with Peripheral Fault Tolerance
// ---------------------------------------------------------------------------
static void readAdcMedianSpread(uint8_t pin, int *medianOut, int *spreadOut) {
  (void)analogRead(pin); // Dummy read to settle ADC S/H capacitor after channel switch
  int s0 = analogRead(pin);
  int s1 = analogRead(pin);
  int s2 = analogRead(pin);
  int lo = min(s0, min(s1, s2));
  int hi = max(s0, max(s1, s2));
  *medianOut = (s0 + s1 + s2) - lo - hi;
  *spreadOut = hi - lo;
}

static void notifyPeriphHealth(uint32_t now) {
  static PeriphHealth prevJoy = PERIPH_DISABLED;
  static PeriphHealth prevEnc = PERIPH_DISABLED;
  if (!guiActive) return;
  if (joyHealth != prevJoy || encHealth != prevEnc) {
    if (lastPeriphNotifyMs == 0 || (now - lastPeriphNotifyMs >= 2000)) {
      prevJoy = joyHealth;
      prevEnc = encHealth;
      lastPeriphNotifyMs = now;
      char msg[32];
      snprintf(msg, sizeof(msg), "J:%d,E:%d,F:%lu", (int)joyHealth, (int)encHealth,
               (unsigned long)(joyFaultCount + encFaultCount));
      Bridge.notify("sx_event", "periph", String(activeSession), acknowledgedFrameId, String(msg), ++eventSeq);
    }
  }
}

void pollInputs() {
  if (!joyDiagActive && (!guiActive || (!joystickEnabled && !encoderEnabled))) return;
  uint32_t now = millis();

  // 1. Rotary Encoder Quadrature Decoding with Noise-Burst Isolation
  if (encoderEnabled) {
    static uint32_t encBurstStart = 0;
    static uint8_t encBurstEdges = 0;
    uint8_t clk = digitalRead(ENC_CLK_PIN);

    if (encHealth == PERIPH_FAULT_NOISE) {
      if (clk == HIGH) {
        if (encStableHighSince == 0) encStableHighSince = now;
        if (now >= encCooldownUntil && (now - encStableHighSince >= 200)) {
          encHealth = PERIPH_OK;
          encBurstEdges = 0;
        }
      } else {
        encStableHighSince = 0;
      }
      lastClkState = clk;
    } else if (clk != lastClkState) {
      if (now - encBurstStart > 60) {
        encBurstStart = now;
        encBurstEdges = 1;
      } else {
        ++encBurstEdges;
      }
      if (encBurstEdges > 6) {
        encHealth = PERIPH_FAULT_NOISE;
        ++encFaultCount;
        ++encSuppressedCount;
        encCooldownUntil = now + 250;
        encStableHighSince = 0;
      } else if (clk == LOW && encHealth == PERIPH_OK) {
        uint8_t dt = digitalRead(ENC_DT_PIN);
        if (now - lastEncoderEvent >= 25) {
          if (guiActive) {
            if (dt != clk) {
              Bridge.notify("sx_event", "action", String(activeSession), acknowledgedFrameId, "DOWN", ++eventSeq);
            } else {
              Bridge.notify("sx_event", "action", String(activeSession), acknowledgedFrameId, "UP", ++eventSeq);
            }
          }
          lastEncoderEvent = now;
        }
      }
      lastClkState = clk;
    }
  }

  // 2. 50 Hz Joystick & Push Button Sampling with Multi-Sample Median & Fault Isolation
  if (now - lastJoySample < 20) return;
  lastJoySample = now;

  int rawX = 2048, spreadX = 0;
  int rawY = 2048, spreadY = 0;
  readAdcMedianSpread(JOY_X_PIN, &rawX, &spreadX);
  readAdcMedianSpread(JOY_Y_PIN, &rawY, &spreadY);
  int sel = digitalRead(JOY_SEL_PIN);
  int back = digitalRead(ENC_SW_PIN);

  static int prevRawX = 2048, prevRawY = 2048;
  static bool hasPrevRaw = false;
  static uint32_t selLowSince = 0, backLowSince = 0;
  static uint32_t backHighSince = 0;
  static bool selFired = false, backFired = false;
  static const char *pendingDir = nullptr;
  static uint8_t dirConfirmCount = 0;

  bool adcJump = hasPrevRaw && (abs(rawX - prevRawX) > 1600 || abs(rawY - prevRawY) > 1600);
  hasPrevRaw = true;
  prevRawX = rawX;
  prevRawY = rawY;

  joyLastX = rawX;
  joyLastY = rawY;
  joyLastSpreadX = spreadX;
  joyLastSpreadY = spreadY;
  if (rawX < joyMinX) joyMinX = rawX;
  if (rawX > joyMaxX) joyMaxX = rawX;
  if (rawY < joyMinY) joyMinY = rawY;
  if (rawY > joyMaxY) joyMaxY = rawY;
  ++joySamples;

  if (!guiActive || (!joystickEnabled && !encoderEnabled)) return;

  const char *action = nullptr;

  // Encoder Back Switch (D2, >= 30ms stable LOW, > 5000ms stuck guard)
  if (encoderEnabled) {
    if (encHealth == PERIPH_FAULT_STUCK) {
      if (back == HIGH) {
        if (backHighSince == 0) backHighSince = now;
        if (now - backHighSince >= 200) {
          encHealth = PERIPH_OK;
          backLowSince = 0;
          backFired = false;
        }
      } else {
        backHighSince = 0;
      }
    } else if (encHealth == PERIPH_OK) {
      if (back == LOW) {
        backHighSince = 0;
        if (backLowSince == 0) backLowSince = now;
        else if (!backFired && (now - backLowSince >= 30)) {
          action = "BACK";
          backFired = true;
        } else if (now - backLowSince >= 5000) {
          encHealth = PERIPH_FAULT_STUCK;
          ++encFaultCount;
        }
      } else {
        backLowSince = 0;
        backFired = false;
      }
    }
  }

  // Joystick Health Gate & Directional Decoding
  if (joystickEnabled) {
    int dx = joySwapAxes ? (rawY - joyCenterY) : (rawX - joyCenterX);
    int dy = joySwapAxes ? (rawX - joyCenterX) : (rawY - joyCenterY);
    if (joyInvertX) dx = -dx;
    if (joyInvertY) dy = -dy;

    bool inDeadzone = (abs(dx) <= joyDeadzone && abs(dy) <= joyDeadzone);
    bool rangeBad = (rawX < joyCalMinX - 250 || rawX > joyCalMaxX + 250 ||
                     rawY < joyCalMinY - 250 || rawY > joyCalMaxY + 250);
    bool unstable = (spreadX > 250 || spreadY > 250 || adcJump);

    if (rangeBad) {
      ++joyRangeStreak;
      ++joySuppressedCount;
      joyNeutralCount = 0;
      if (joyRangeStreak >= 3 && joyHealth != PERIPH_FAULT_RANGE) {
        joyHealth = PERIPH_FAULT_RANGE;
        ++joyFaultCount;
        joyArmed = false;
      }
    } else {
      joyRangeStreak = 0;
    }

    if (unstable) {
      ++joyInstabilityStreak;
      ++joySuppressedCount;
      joyNeutralCount = 0;
      pendingDir = nullptr;
      dirConfirmCount = 0;
      if (joyInstabilityStreak >= 3 && joyHealth != PERIPH_FAULT_UNSTABLE) {
        joyHealth = PERIPH_FAULT_UNSTABLE;
        ++joyFaultCount;
        joyArmed = false;
      }
    } else {
      joyInstabilityStreak = 0;
    }

    if (joyHealth == PERIPH_WARMING || joyHealth >= PERIPH_FAULT_UNSTABLE) {
      // Require 10 consecutive stable neutral samples (200ms) with button released to activate/recover
      if (!rangeBad && !unstable && inDeadzone && sel == HIGH) {
        if (joyNeutralCount < 10) ++joyNeutralCount;
        if (joyNeutralCount >= 10) {
          if (joyHealth >= PERIPH_FAULT_UNSTABLE) ++joyRecoveryCount;
          joyHealth = PERIPH_OK;
          joyArmed = true;
          joyHeldDir = nullptr;
          joyHoldRepeats = 0;
          selLowSince = 0;
          selFired = false;
        }
      } else {
        joyNeutralCount = 0;
      }
    } else if (joyHealth == PERIPH_OK && !rangeBad && !unstable) {
      // Debounced Joystick Select (D4, >= 30ms stable LOW, > 5000ms stuck guard)
      if (!action) {
        if (sel == LOW) {
          if (selLowSince == 0) selLowSince = now;
          else if (!selFired && (now - selLowSince >= 30)) {
            action = "SELECT";
            selFired = true;
          } else if (now - selLowSince >= 5000) {
            joyHealth = PERIPH_FAULT_STUCK;
            ++joyFaultCount;
            joyArmed = false;
            joyNeutralCount = 0;
          }
        } else {
          selLowSince = 0;
          selFired = false;
        }
      }

      if (!action && joyHealth == PERIPH_OK) {
        const char *dir = nullptr;
        if (abs(dx) >= abs(dy)) {
          if (dx < -joyTrigger) dir = "LEFT";
          else if (dx > joyTrigger) dir = "RIGHT";
        } else {
          if (dy < -joyTrigger) dir = "UP";
          else if (dy > joyTrigger) dir = "DOWN";
        }

        if (dir == nullptr) {
          dirConfirmCount = 0;
          pendingDir = nullptr;
          if (inDeadzone) {
            joyArmed = true;
            joyHeldDir = nullptr;
            joyHoldRepeats = 0;
          }
        } else {
          if (dir == pendingDir) {
            if (dirConfirmCount < 10) ++dirConfirmCount;
          } else {
            pendingDir = dir;
            dirConfirmCount = 1;
          }
          if (joyArmed && dirConfirmCount >= 2) {
            action = dir;
            joyArmed = false;
            joyHeldDir = dir;
            joyHoldStart = now;
            joyLastRepeat = now;
            joyHoldRepeats = 0;
          } else if (joyHeldDir == dir && (now - joyHoldStart >= 450) && (now - joyLastRepeat >= 220)) {
            if (joyHoldRepeats >= 12) {
              // Stuck off-center / floating rail guard
              joyHealth = PERIPH_FAULT_STUCK;
              ++joyFaultCount;
              ++joySuppressedCount;
              joyArmed = false;
              joyNeutralCount = 0;
            } else {
              action = dir;
              joyLastRepeat = now;
              ++joyHoldRepeats;
            }
          }
        }
      }
    }
  }

  lastSelState = sel;
  lastBackState = back;
  notifyPeriphHealth(now);

  if (action) {
    ++joyEventsEmitted;
    if (guiActive) {
      Bridge.notify("sx_event", "action", String(activeSession), acknowledgedFrameId, String(action), ++eventSeq);
    }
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
        maxMagGapMs = max(maxMagGapMs, now-lastValidVector);
        lastValidVector = now;
        ++validSampleCount;
        if (hostSession) {
          emitNow = true;
          strncpy(snapSession, activeSession, sizeof(snapSession) - 1);
          snapTick = hostTick;
        }
        k_mutex_unlock(&telemetryMutex);
      }
      qmcNext = now + 75; // Maintain steady ~13.3Hz rate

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

  char buf[352];
  snprintf(buf, sizeof(buf),
           "{\"id\":%u,\"phase\":%u,\"err\":%lu,\"drdy\":%lu,\"ovl\":%lu,\"valid\":%lu,\"emit\":%lu,\"rec\":%lu,\"age\":%lu,\"render_max_ms\":%lu,\"mag_gap_max_ms\":%lu,\"lease_exp\":%lu,\"dial_frames\":%lu,\"disappear\":%u,\"target_deg\":%.1f,\"shown_deg\":%.1f,\"anim\":%u,\"screen\":\"%s\"}",
           chipId, phase, (unsigned long)err, (unsigned long)drdy,
           (unsigned long)ovl, (unsigned long)valid, (unsigned long)emit,
           (unsigned long)rec, (unsigned long)age, (unsigned long)maxRenderMs, (unsigned long)maxMagGapMs,
           (unsigned long)leaseExpirationCount, (unsigned long)dialFramesRendered, (unsigned)lastArrowDisappearReason,
           (double)dialNorm360(targetAngle), (double)dialNorm360(shownAngle), animating ? 1U : 0U, activeScreen);
  return String(buf);
}

String onTouchDiag() {
  char buf[384];
  snprintf(buf,sizeof(buf),
    "{\"samples\":%lu,\"down\":%lu,\"up\":%lu,\"short\":%lu,\"z_min\":%d,\"z_max\":%d,\"x\":%d,\"y\":%d,\"z\":%d,"
    "\"gap_us\":%lu,\"start_us\":%lu,\"draw_us\":%lu,\"release_us\":%lu,\"down_seq\":%lu,\"up_seq\":%lu,\"now_us\":%lu}",
    touchTotalSamples,touchDownCount,touchUpCount,touchShortTapCount,touchZMin==4095?0:touchZMin,
    touchZMax,touchLastRaw[0],touchLastRaw[1],touchLastRaw[2],touchMaxGapUs,touchStartUs,
    touchDrawUs,touchReleaseUs,touchDownSeq,touchUpSeq,(uint32_t)micros());
  return String(buf);
}

String onNavLease(String sess, float target, uint32_t ttlMs) {
  uint32_t ttl = min(ttlMs, (uint32_t)3000);
  uint32_t deadline = millis() + ttl;
  float normTarget = dialNorm360(target);
  if (k_mutex_lock(&telemetryMutex, K_MSEC(20)) != 0) {
    return String("ERR:LOCK");
  }
  if (sess.length() > 0 && sess != activeSession) {
    k_mutex_unlock(&telemetryMutex);
    return String("ERR:SESSION");
  }
  pendingLeaseClear = (ttlMs == 0);
  pendingLeaseTarget = normTarget;
  pendingLeaseDeadline = deadline;
  pendingLeaseUpdate = true;
  k_mutex_unlock(&telemetryMutex);
  if (ttlMs == 0) {
    return String("OK,CLEARED");
  }
  return String("OK,") + String(deadline) + String(",") + String(normTarget, 1);
}

String onJoyDiag() {
  joyDiagActive = true;
  int sel = digitalRead(JOY_SEL_PIN);
  int back = digitalRead(ENC_SW_PIN);
  char buf[384];
  snprintf(buf, sizeof(buf),
           "{\"x\":%d,\"y\":%d,\"min_x\":%d,\"max_x\":%d,\"min_y\":%d,\"max_y\":%d,\"cx\":%d,\"cy\":%d,"
           "\"sel\":%d,\"back\":%d,\"samples\":%lu,\"events\":%lu,\"armed\":%d,\"res\":12,"
           "\"health\":\"%s\",\"enc_health\":\"%s\",\"spread_x\":%d,\"spread_y\":%d,"
           "\"suppressed\":%lu,\"faults\":%lu,\"recoveries\":%lu,\"enc_faults\":%lu}",
           joyLastX, joyLastY, joyMinX == 4095 ? joyLastX : joyMinX, joyMaxX,
           joyMinY == 4095 ? joyLastY : joyMinY, joyMaxY, joyCenterX, joyCenterY,
           sel == LOW ? 1 : 0, back == LOW ? 1 : 0,
           (unsigned long)joySamples, (unsigned long)joyEventsEmitted, joyArmed ? 1 : 0,
           periphHealthStr(joyHealth), periphHealthStr(encHealth),
           joyLastSpreadX, joyLastSpreadY,
           (unsigned long)joySuppressedCount, (unsigned long)joyFaultCount,
           (unsigned long)joyRecoveryCount, (unsigned long)encFaultCount);
  return String(buf);
}

String onJoyConfig(int cx, int cy, int dz, int trig, int invX, int invY, int swapAxes) {
  joyCenterX = constrain(cx, 200, 3895);
  joyCenterY = constrain(cy, 200, 3895);
  joyDeadzone = constrain(dz, 100, 1200);
  joyTrigger = constrain(trig, joyDeadzone + 100, 1900);
  joyInvertX = (invX != 0);
  joyInvertY = (invY != 0);
  joySwapAxes = (swapAxes != 0);
  return String("OK");
}

String onJoyBounds(int minX, int maxX, int minY, int maxY) {
  if (minX >= 0 && maxX <= 4095 && maxX - minX >= 600 &&
      minY >= 0 && maxY <= 4095 && maxY - minY >= 600) {
    joyCalMinX = minX;
    joyCalMaxX = maxX;
    joyCalMinY = minY;
    joyCalMaxY = maxY;
    return String("OK");
  }
  return String("ERR:BOUNDS");
}

String onControlsConfig(int joyEn, int encEn) {
  bool prevJoy = joystickEnabled;
  bool prevEnc = encoderEnabled;
  joystickEnabled = (joyEn != 0);
  encoderEnabled = (encEn != 0);
  controlsEnabled = joystickEnabled || encoderEnabled;
  if (!joystickEnabled) {
    joyHealth = PERIPH_DISABLED;
    joyArmed = false;
    joyNeutralCount = 0;
  } else if (!prevJoy) {
    joyHealth = PERIPH_WARMING;
    joyArmed = false;
    joyNeutralCount = 0;
  }
  if (!encoderEnabled) {
    encHealth = PERIPH_DISABLED;
  } else if (!prevEnc) {
    encHealth = PERIPH_OK;
  }
  return String("OK");
}

String onBootStatus(String stage, String detail, bool ready) {
  if (k_mutex_lock(&telemetryMutex, K_MSEC(20)) != 0) {
    return String("ERR:LOCK");
  }
  strncpy(bootHostStage, stage.c_str(), sizeof(bootHostStage) - 1);
  bootHostStage[sizeof(bootHostStage) - 1] = '\0';
  strncpy(bootHostDetail, detail.c_str(), sizeof(bootHostDetail) - 1);
  bootHostDetail[sizeof(bootHostDetail) - 1] = '\0';
  bootHostReady = ready;
  bootDirty = true;
  k_mutex_unlock(&telemetryMutex);
  return String("OK");
}

// ---------------------------------------------------------------------------
// Setup & Main Loop
// ---------------------------------------------------------------------------
char dispatchBuffer[MaxRecord + 1];

// Only the main loop accesses SPI. RPC readers share one packed atomic snapshot.
atomic_t touchProbe, touchSnapshot;
String rawTouch() {
  atomic_set(&touchProbe, 25);
  uint32_t sample=atomic_get(&touchSnapshot);
  if (!sample) return String("-");
  return String((sample>>12)&4095)+","+String(sample&4095);
}

#if TOUCH_USE_SOFT_SPI
static inline void touchBitDelay() {
  delayMicroseconds(1);
}

static uint16_t touchSoftAxis(uint8_t command) {
  digitalWrite(TOUCH_CLK_PIN, LOW);
  digitalWrite(TOUCH_MOSI_PIN, LOW);
  touchBitDelay();

  // 1. Transmit 8-bit command (MSB first, SPI Mode 0)
  for (int i = 7; i >= 0; --i) {
    digitalWrite(TOUCH_MOSI_PIN, (command >> i) & 1);
    touchBitDelay();
    digitalWrite(TOUCH_CLK_PIN, HIGH);
    touchBitDelay();
    digitalWrite(TOUCH_CLK_PIN, LOW);
  }

  digitalWrite(TOUCH_MOSI_PIN, LOW);

  // 2. Read 16-bit response (MSB first, clocks 9..24; bit 15=BUSY, bits 14..3=D11..D0)
  uint16_t raw = 0;
  for (int i = 0; i < 16; ++i) {
    digitalWrite(TOUCH_CLK_PIN, HIGH);
    touchBitDelay();
    raw = (raw << 1) | (digitalRead(TOUCH_MISO_PIN) & 1);
    digitalWrite(TOUCH_CLK_PIN, LOW);
    touchBitDelay();
  }

  return (raw >> 3) & 4095;
}
#endif

uint16_t touchAxis(uint8_t command) {
#if TOUCH_USE_SOFT_SPI
  return touchSoftAxis(command);
#else
  SPI.transfer(command);
  return SPI.transfer16(0)>>3 & 4095;
#endif
}

// Keep the median only when at least two of three conversions agree.
int stableAxis(uint8_t command) {
  int a=touchAxis(command), b=touchAxis(command), c=touchAxis(command);
  int middle=a+b+c-min(a,min(b,c))-max(a,max(b,c));
  if (min(middle-min(a,min(b,c)),max(a,max(b,c))-middle)>48) return -1;
  return middle;
}

void pollTouch() {
  static uint32_t last=0, recent=0, lastMove=0, gestureFrame=0;
  static int oldX=0, oldY=0, lastX=0, lastY=0, releases=0;
  uint32_t now=micros();
  bool probe=atomic_get(&touchProbe)>0;
  if (!probe && !touchEnabled) { last=0; touchDown=false; return; }
  uint32_t interval=(touchDown || now-recent<250000) ? 5000 : 6500;
  if (last && now-last<interval) return;
  if (last) touchMaxGapUs=max(touchMaxGapUs,now-last);
  last=now;
  if (probe) atomic_dec(&touchProbe);
#if !TOUCH_USE_SOFT_SPI
  SPI.beginTransaction(SPISettings(1000000,MSBFIRST,SPI_MODE0));
#endif
  digitalWrite(TOUCH_CS_PIN,LOW);
  int threshold=touchDown ? 45 : 70;
  int z=touchAxis(0xb0), x=-1, y=-1;
  bool contact=z>=threshold && z<4095;
  if (contact) {
    x=stableAxis(0xd1);
    y=stableAxis(0x91);
    int confirm=touchAxis(0xb0);
    contact=confirm>=threshold && confirm<4095;
  }
  digitalWrite(TOUCH_CS_PIN,HIGH);
#if !TOUCH_USE_SOFT_SPI
  SPI.endTransaction();
#endif
  ++touchTotalSamples;
  bool valid=contact && x>0 && x<4095 && y>0 && y<4095;
  atomic_set(&touchSnapshot,valid ? (1<<24)|(x<<12)|y : 0);
  const char *phase=nullptr;
  if (valid) {
    recent=now; releases=0; lastX=x; lastY=y;
    touchLastRaw[0]=x; touchLastRaw[1]=y; touchLastRaw[2]=z;
    touchZMin=min(touchZMin,z); touchZMax=max(touchZMax,z);
    if (!touchDown) {
      touchDown=true; gestureFrame=acknowledgedFrameId; ++touchDownCount;
      touchStartUs=now; touchDrawUs=0; phase="down";
      if (touchEnabled && guiActive && gestureFrame && hasTouchCal) {
        int sx=constrain(lround(calA0*x+calA1*y+calA2),0,319);
        int sy=constrain(lround(calB0*x+calB1*y+calB2),0,239);
        tft.drawCircle(sx,sy,3,0x373F);
        touchDrawUs=micros();
      }
    } else if (now-lastMove>=15000 && (abs(x-oldX)>18 || abs(y-oldY)>18)) phase="move";
  } else if (touchDown && !contact && ++releases>=2) {
    touchDown=false; touchReleaseUs=now; ++touchUpCount;
    if (now-touchStartUs<30000) ++touchShortTapCount;
    phase="up"; x=lastX; y=lastY;
  }
  if (phase) {
    oldX=x; oldY=y; lastMove=now;
    if (touchEnabled && guiActive && gestureFrame) {
      uint32_t seq=++eventSeq;
      if (phase[0]=='d') touchDownSeq=seq;
      if (phase[0]=='u') touchUpSeq=seq;
      Bridge.notify("sx_event","touchraw",String(activeSession),gestureFrame,
                    String(phase)+","+String(x)+","+String(y),seq);
    }
  }
}

// ---------------------------------------------------------------------------
// SURVIVE-X Neon Horizon MCU Boot Screen (Stage 6.6.4)
// ---------------------------------------------------------------------------
constexpr uint16_t SX_BG      = 0x1043; // #10091F midnight purple card
constexpr uint16_t SX_TRACK   = 0x2087; // #20123C subtle loading track
constexpr uint16_t SX_PURPLE  = 0x7137; // #7024B8 electric purple border
constexpr uint16_t SX_LIME    = 0xC7E0; // #C6FF00 neon lime primary accent
constexpr uint16_t SX_CYAN    = 0x373F; // #30E4FF neon cyan accent
constexpr uint16_t SX_PINK    = 0xF459; // #F38ACD sunset pink accent
constexpr uint16_t SX_WHITE   = 0xF79F; // #F5F3FF soft white wordmark
constexpr uint16_t SX_TAG     = 0x373F; // #30E4FF tagline cyan
constexpr uint16_t SX_STATUS  = 0xBD7A; // #BAACD6 soft lilac status
constexpr uint16_t SX_FOOTER  = 0x8394; // #8070A2 muted lilac footer
constexpr uint16_t SX_AMBER   = 0xFE28; // #FFC440 genuine delay/error highlight

void drawThickLine(int x0, int y0, int x1, int y1, uint16_t color) {
  tft.drawLine(x0, y0, x1, y1, color);
  tft.drawLine(x0, y0 + 1, x1, y1 + 1, color);
}

void drawBootMountain() {
  // Compact stylized two-peak mountain emblem in starry sky (x=122..198, y=18..50)
  drawThickLine(122, 50, 146, 20, SX_LIME);
  drawThickLine(146, 20, 162, 42, SX_LIME);
  drawThickLine(162, 42, 178, 26, SX_CYAN);
  drawThickLine(178, 26, 198, 50, SX_CYAN);
  drawThickLine(120, 50, 200, 50, SX_PURPLE);
  tft.drawLine(146, 20, 143, 35, SX_WHITE);
  tft.drawLine(178, 26, 175, 39, SX_PINK);
}

void drawBootStatusLine(const char *msg, uint16_t color) {
  tft.fillRect(44, 192, 232, 14, SX_BG);
  int len = strlen(msg);
  int x = max(44, (320 - len * 6) / 2);
  tft.setCursor(x, 195);
  tft.setTextSize(1);
  tft.setTextColor(color);
  tft.print(msg);
}

void drawBootScreen() {
  // Draw Neon Horizon sunset & mountain wallpaper directly from Flash
  transferRegion(0, 0, 320, 240, neonWallpaper, 320);
  drawBootMountain();

  // Floating Midnight rounded panel preserving scenic mountains/sun above
  tft.fillRoundRect(36, 126, 248, 86, 10, SX_BG);
  tft.drawRoundRect(36, 126, 248, 86, 10, SX_PURPLE);

  // Prominent soft-white SURVIVE-X wordmark with "-X" in Neon Lime (size 3: 9*18 = 162px)
  tft.setTextSize(3);
  tft.setCursor(79, 136);
  tft.setTextColor(SX_WHITE);
  tft.print("SURVIVE");
  tft.setCursor(205, 136);
  tft.setTextColor(SX_LIME);
  tft.print("-X");

  // Tagline: "INTELLIGENCE. ANYWHERE." (23*6 = 138px -> x=91)
  tft.setTextSize(1);
  tft.setCursor(91, 165);
  tft.setTextColor(SX_TAG);
  tft.print("INTELLIGENCE. ANYWHERE.");

  // Thin indeterminate neon-lime loading track (x=68..252, y=181, w=184, h=4)
  tft.fillRoundRect(68, 181, 184, 4, 2, SX_TRACK);

  // Soft lilac initialization status
  drawBootStatusLine("INITIALIZING SYSTEM...", SX_STATUS);

  // Subtle footer: "DEVELOPED BY SYMBIOTE" (21*6 = 126px -> x=97)
  tft.setCursor(97, 222);
  tft.setTextSize(1);
  tft.setTextColor(SX_FOOTER);
  tft.print("DEVELOPED BY SYMBIOTE");
}

void animateBootScreen() {
  if (!bootScreenActive || firstFrameDrawn) return;
  uint32_t now = millis();

  if ((uint8_t)qmcPhase != lastBootQmcPhase) {
    lastBootQmcPhase = (uint8_t)qmcPhase;
  }
  if (hostSession != lastBootHostSession) {
    lastBootHostSession = hostSession;
  }

  bool delayed = (!hostSession && (now - bootStartMs > 25000));
  if (delayed != lastBootDelayed) {
    lastBootDelayed = delayed;
    if (delayed) {
      drawBootStatusLine("HOST LINK DELAYED - RETRYING", SX_AMBER);
    } else {
      drawBootStatusLine("INITIALIZING SYSTEM...", SX_STATUS);
    }
  }

  if (bootDirty && k_mutex_lock(&telemetryMutex, K_MSEC(5)) == 0) {
    char stg[24], dtl[36];
    bool rdy = bootHostReady;
    strncpy(stg, bootHostStage, sizeof(stg));
    strncpy(dtl, bootHostDetail, sizeof(dtl));
    bootDirty = false;
    k_mutex_unlock(&telemetryMutex);
    // Only display an error message if initialization genuinely fails
    if (!rdy && (strcmp(stg, "ERROR") == 0 || strstr(dtl, "ERR") != nullptr)) {
      drawBootStatusLine(dtl, SX_AMBER);
    }
  }

  if (now - lastBootAnimMs >= 45) {
    lastBootAnimMs = now;
    constexpr int trackX = 68;
    constexpr int trackY = 181;
    constexpr int trackW = 184;
    constexpr int barW = 48;
    tft.fillRoundRect(trackX, trackY, trackW, 4, 2, SX_TRACK);
    tft.fillRoundRect(trackX + bootAnimPos, trackY, barW, 4, 2, SX_LIME);
    bootAnimPos += bootAnimDir * 6;
    if (bootAnimPos >= trackW - barW) {
      bootAnimPos = trackW - barW;
      bootAnimDir = -1;
    } else if (bootAnimPos <= 0) {
      bootAnimPos = 0;
      bootAnimDir = 1;
    }
  }
}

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

  // Initialize Touch Controller Pins (Stage 6.1.1)
  pinMode(TOUCH_CS_PIN, OUTPUT);
  digitalWrite(TOUCH_CS_PIN, HIGH);
#if TOUCH_USE_SOFT_SPI
  pinMode(TOUCH_CLK_PIN, OUTPUT);
  digitalWrite(TOUCH_CLK_PIN, LOW);
  pinMode(TOUCH_MOSI_PIN, OUTPUT);
  digitalWrite(TOUCH_MOSI_PIN, LOW);
  pinMode(TOUCH_MISO_PIN, INPUT);
#endif
  SPI.begin();
  tft.begin();
  tft.setRotation(1); // 320x240 landscape
  bootStartMs = millis();
  drawBootScreen();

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
  Bridge.provide_safe("sx_touch_raw", rawTouch);
  Bridge.provide_safe("sx_touch_diag", onTouchDiag);
  Bridge.provide_safe("sx_nav_lease", onNavLease);
  Bridge.provide_safe("sx_mag_telemetry", onMagTelemetry);
  Bridge.provide_safe("sx_joy_diag", onJoyDiag);
  Bridge.provide_safe("sx_joy_config", onJoyConfig);
  Bridge.provide_safe("sx_joy_bounds", onJoyBounds);
  Bridge.provide_safe("sx_controls_config", onControlsConfig);
  Bridge.provide_safe("sx_boot_status", onBootStatus);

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
  pollTouch();
  animateDial();
  animateBootScreen();
  pollMagnetometer();
}
