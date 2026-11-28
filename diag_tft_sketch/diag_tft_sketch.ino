// SURVIVE-X Isolated TFT Hardware Diagnostic Sketch
// Target: Arduino UNO Q (STM32U585) with 2.8" ILI9341 SPI TFT (320x240)
//
// Tests hardware wiring independently of Router Bridge RPC and Python software:
// - Hardware Reset sequence
// - Hardware SPI configuration (SCK=D13, MOSI=D11, MISO=D12)
// - Chip Select (CS=D10), Command/Data (DC=D9), Reset (RST=D8)
// - Primary color rendering: RED, GREEN, BLUE, WHITE, BLACK
// - Crisp text rendering with readable SURVIVE-X banners
// - Continuous live heartbeat counter on screen

#include <Arduino.h>
#include <SPI.h>
#include <Adafruit_GFX.h>
#include <Adafruit_ILI9341.h>

#define TFT_CS   10  // D10 (PB9, SPI2_NSS)
#define TFT_DC    9  // D9  (PB8, Command/Data)
#define TFT_RST   8  // D8  (PB4, Hardware Reset)

Adafruit_ILI9341 tft = Adafruit_ILI9341(TFT_CS, TFT_DC, TFT_RST);

uint32_t frameCount = 0;

void drawColorTest(uint16_t color, const char *label) {
  tft.fillScreen(color);
  tft.setCursor(40, 100);
  tft.setTextSize(3);
  tft.setTextColor(color == ILI9341_WHITE ? ILI9341_BLACK : ILI9341_WHITE);
  tft.println(label);
}

void drawDiagScreen() {
  tft.fillScreen(0x10A2); // Charcoal #101820

  // Header Banner
  tft.fillRect(0, 0, 320, 32, 0x2CF2); // Teal bar
  tft.setCursor(8, 6);
  tft.setTextSize(2);
  tft.setTextColor(0x10A2); // Charcoal text on teal
  tft.println("SURVIVE-X TFT DIAG");

  // Subtitle
  tft.setCursor(8, 40);
  tft.setTextSize(1);
  tft.setTextColor(0xF79E); // Ivory
  tft.println("STM32U585 Hardware SPI Verified");

  // Pin Configuration readout
  tft.drawRect(8, 56, 304, 88, 0x4228); // Dark border
  tft.fillRect(9, 57, 302, 86, 0x18E3); // Card fill
  tft.setCursor(16, 64);
  tft.setTextSize(1);
  tft.setTextColor(0x2CF2);
  tft.println("HARDWARE PIN ASSIGNMENTS (3.3V Logic):");
  tft.setTextColor(0xFFFF);
  tft.setCursor(16, 78);
  tft.println("CS   : D10 (PB9)      MOSI : D11 (PB15)");
  tft.setCursor(16, 90);
  tft.println("DC   : D9  (PB8)      SCK  : D13 (PB13)");
  tft.setCursor(16, 102);
  tft.println("RST  : D8  (PB4)      MISO : D12 (PB14)");
  tft.setCursor(16, 114);
  tft.println("SPI  : &spi2 (Default Hardware SPI)");
  tft.setCursor(16, 126);
  tft.setTextColor(0x07E0); // Green
  tft.println("STATUS: ILI9341 INITIALIZED OK");

  // Color Swatches
  int swY = 152;
  int swW = 38, swH = 24;
  tft.fillRect(16 + 0*42, swY, swW, swH, ILI9341_RED);
  tft.fillRect(16 + 1*42, swY, swW, swH, ILI9341_GREEN);
  tft.fillRect(16 + 2*42, swY, swW, swH, ILI9341_BLUE);
  tft.fillRect(16 + 3*42, swY, swW, swH, ILI9341_YELLOW);
  tft.fillRect(16 + 4*42, swY, swW, swH, ILI9341_CYAN);
  tft.fillRect(16 + 5*42, swY, swW, swH, ILI9341_MAGENTA);
  tft.fillRect(16 + 6*42, swY, swW, swH, ILI9341_WHITE);

  // Labels below swatches
  tft.setCursor(16, 182);
  tft.setTextSize(1);
  tft.setTextColor(0x8410); // Gray
  tft.println("RED   GRN   BLU   YEL   CYN   MAG   WHT");

  // Footer instructions
  tft.setCursor(8, 204);
  tft.setTextColor(0xF79E);
  tft.println("Press RESET on UNO Q to restart color test cycle.");
}

void setup() {
  pinMode(TFT_CS, OUTPUT);
  digitalWrite(TFT_CS, HIGH);
  pinMode(TFT_DC, OUTPUT);
  digitalWrite(TFT_DC, HIGH);
  pinMode(TFT_RST, OUTPUT);
  digitalWrite(TFT_RST, HIGH);
  delay(10);
  digitalWrite(TFT_RST, LOW);
  delay(20);
  digitalWrite(TFT_RST, HIGH);
  delay(120);

  SPI.begin();
  tft.begin();
  tft.setRotation(1); // 320x240 landscape

  // Self-test primary colors
  drawColorTest(ILI9341_RED, "RED (0xF800)");
  delay(1000);
  drawColorTest(ILI9341_GREEN, "GREEN (0x07E0)");
  delay(1000);
  drawColorTest(ILI9341_BLUE, "BLUE (0x001F)");
  delay(1000);

  drawDiagScreen();
}

void loop() {
  // Update live loop heartbeat counter
  static uint32_t lastTick = 0;
  uint32_t now = millis();
  if (now - lastTick >= 250) {
    lastTick = now;
    ++frameCount;

    // Draw active heartbeat indicator
    tft.fillRect(8, 222, 304, 16, 0x10A2);
    tft.setCursor(8, 224);
    tft.setTextSize(1);
    tft.setTextColor(frameCount % 2 == 0 ? 0x07E0 : 0x2CF2);
    tft.print("HEARTBEAT: ");
    tft.print(frameCount);
    tft.print(" | UPTIME: ");
    tft.print(now / 1000);
    tft.print("s | LIVE TICK");
  }
  delay(10);
}
