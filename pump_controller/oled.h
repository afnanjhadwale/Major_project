// oled.h - 128x64 I2C OLED (SSD1306) status display. Never blocks: if the display is missing, it is simply skipped.
// Libraries (Library Manager): "Adafruit SSD1306" and "Adafruit GFX Library".
// Default wiring: SDA = GPIO21, SCL = GPIO22, VCC = 3.3 V, GND. Change OLED_SDA / OLED_SCL / OLED_ADDR in the sketch if needed.
#pragma once
#include <Wire.h>
#include <Adafruit_GFX.h>
#include <Adafruit_SSD1306.h>

#ifndef OLED_SDA
#define OLED_SDA 21
#endif
#ifndef OLED_SCL
#define OLED_SCL 22
#endif
#ifndef OLED_ADDR
#define OLED_ADDR 0x3C
#endif

static Adafruit_SSD1306 oled(128, 64, &Wire, -1);
static bool oledOk = false;

struct OledData {
  const char *mode, *src, *crop, *why, *ip, *fault, *lastEv;
  bool pump, wifi, spk;
  float soil, temp, hum, tankMl, usableMl, rain, pw;
  int rssi, httpCode, runLeftS;
};

static void oledNum(char *b, size_t n, float v, int dec, const char *unit) {
  if (isnan(v)) snprintf(b, n, "--%s", unit); else snprintf(b, n, "%.*f%s", dec, v, unit);
}
static void oledLine(int y, const char *t) {       // one 21-character row, truncated
  char b[22]; strlcpy(b, t, sizeof b);
  oled.setCursor(0, y); oled.print(b);
}
static void oledWrap(int y, const char *t, int maxLines) {
  char b[22];
  for (int l = 0; l < maxLines && *t; l++) {
    strlcpy(b, t, sizeof b); oled.setCursor(0, y + l * 10); oled.print(b);
    size_t len = strlen(t); t += len < 21 ? len : 21;
  }
}

void oledBegin() {
  Wire.begin(OLED_SDA, OLED_SCL);
  Wire.setClock(400000);
  oledOk = oled.begin(SSD1306_SWITCHCAPVCC, OLED_ADDR);
  if (!oledOk) { Serial.printf("[OLED] not found at 0x%02X (SDA %d, SCL %d). Display disabled; everything else works.\n", OLED_ADDR, OLED_SDA, OLED_SCL); return; }
  oled.clearDisplay(); oled.setTextColor(SSD1306_WHITE); oled.setTextSize(1);
  oled.setCursor(0, 8); oled.print("Smart Irrigation"); oled.setCursor(0, 24); oled.print("starting...");
  oled.display();
}

void oledDraw(const OledData &d) {
  if (!oledOk) return;
  char a[32], b[32], c[32];
  oled.clearDisplay(); oled.setTextColor(SSD1306_WHITE); oled.setTextSize(1);

  if (d.fault && d.fault[0] && (millis() / 2000) % 2 == 0) {            // fault screen, alternating with the normal one
    oled.fillRect(0, 0, 128, 12, SSD1306_WHITE); oled.setTextColor(SSD1306_BLACK);
    oled.setCursor(2, 2); oled.print("FAULT - PUMP LOCKED"); oled.setTextColor(SSD1306_WHITE);
    oledWrap(16, d.fault, 4); oled.display(); return;
  }
  if (d.pump) {                                                          // pump running: big screen
    oled.setTextSize(2); oled.setCursor(0, 0); oled.print("PUMP ON");
    oled.setTextSize(1);
    snprintf(a, sizeof a, "%s run, %d s left", d.src, d.runLeftS < 0 ? 0 : d.runLeftS); oledLine(22, a);
    oledNum(b, sizeof b, d.soil, 1, "%"); snprintf(a, sizeof a, "Soil %s", b); oledLine(34, a);
    oledNum(b, sizeof b, d.tankMl, 0, " mL"); snprintf(a, sizeof a, "Tank %s", b); oledLine(46, a);
    oled.display(); return;
  }
  int page = (millis() / 3000) % 3;
  if (page == 0) {
    oled.setCursor(0, 0); oled.print(d.mode);
    const char *p = "PUMP OFF"; oled.setCursor(128 - 6 * (int)strlen(p), 0); oled.print(p);
    snprintf(a, sizeof a, "Crop: %s", d.crop); oledLine(10, a);
    oledNum(b, sizeof b, d.soil, 1, "%"); oledNum(c, sizeof c, d.temp, 1, "C"); snprintf(a, sizeof a, "Soil %s  T %s", b, c); oledLine(20, a);
    oledNum(b, sizeof b, d.hum, 0, "%"); oledNum(c, sizeof c, d.rain, 0, "%"); snprintf(a, sizeof a, "Hum %s  Rain %s", b, c); oledLine(30, a);
    oledNum(b, sizeof b, d.tankMl, 0, "mL"); oledNum(c, sizeof c, d.usableMl, 0, ""); snprintf(a, sizeof a, "Tank %s (use %s)", b, c); oledLine(40, a);
    oledLine(52, d.why);
  } else if (page == 1) {
    oledLine(0, "MODEL / NETWORK");
    oledNum(b, sizeof b, d.pw, 2, ""); snprintf(a, sizeof a, "P(water) = %s", b); oledLine(12, a);
    oledLine(22, isnan(d.pw) ? "model: waiting" : (d.pw >= 0.6f ? "-> IRRIGATE" : (d.pw <= 0.4f ? "-> no water needed" : "-> undecided")));
    if (d.wifi) snprintf(a, sizeof a, "WiFi OK %d dBm", d.rssi); else snprintf(a, sizeof a, "WiFi: not connected");
    oledLine(34, a);
    oledLine(44, d.wifi ? d.ip : "-");
    snprintf(a, sizeof a, "Server %s  Spk %s", d.httpCode == 200 ? "OK" : "ERR", d.spk ? "on" : "off"); oledLine(54, a);
  } else {
    oledLine(0, "LAST EVENT");
    oledWrap(12, d.lastEv, 5);
  }
  oled.display();
}
