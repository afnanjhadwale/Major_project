// speaker.h - spoken alerts through MAX98357A I2S Class-D amplifier (Boosted & Smoothed).
// Wiring: MAX98357A VIN -> 5V, GND -> GND, DIN -> I2S_DIN, BCLK -> I2S_BCLK, LRC -> I2S_LRC, GAIN -> GND.
#pragma once
#include <ESP_I2S.h>
#include "voice_data.h"

#ifndef I2S_BCLK
#define I2S_BCLK 32
#endif
#ifndef I2S_LRC
#define I2S_LRC  33
#endif
#ifndef I2S_DIN
#define I2S_DIN  23
#endif

#ifndef SPEAKER_VOLUME
#define SPEAKER_VOLUME 100        // Default raised to 100% for maximum loudness
#endif

enum Phrase { PH_READY, PH_PUMP_ON, PH_PUMP_OFF, PH_IRRIG_START, PH_IRRIG_STOP, PH_TANK_LOW, PH_SENSOR_FAULT, PH_RAIN, PH_PUMP_FAULT, PH_CHECK_TANK, PH_COUNT };
static const int8_t PHRASES[PH_COUNT][4] = {
  {VID_SYSTEM, VID_READY, -1, -1}, {VID_PUMP, VID_ON, -1, -1}, {VID_PUMP, VID_OFF, -1, -1},
  {VID_IRRIGATION, VID_STARTED, -1, -1}, {VID_IRRIGATION, VID_STOPPED, -1, -1}, {VID_WARNING, VID_TANK, VID_LOW, -1},
  {VID_WARNING, VID_SENSOR, VID_FAULT, -1}, {VID_RAIN, VID_DETECTED, -1, -1}, {VID_WARNING, VID_PUMP, VID_FAULT, -1},
  {VID_CHECK, VID_TANK, -1, -1}};
static const char *PHRASE_TEXT[PH_COUNT] = {"system ready", "pump on", "pump off", "irrigation started", "irrigation stopped",
                                            "warning, tank low", "warning, sensor fault", "rain detected", "warning, pump fault", "check tank"};

static I2SClass i2sSpk;
static int16_t muTab[256];
static uint8_t vRam[VOICE_MAX_LEN];          // current clip lives in RAM
static uint32_t vLen = 0, vPos = 0, vRamp = 0;
static uint8_t  vStage = 3;                  // 0 fade-in, 1 playing, 2 fade-out, 3 idle
static uint16_t vClipGainQ8 = 256;
static int32_t  vVolScale = SPEAKER_VOLUME;
static int32_t  prevSample = 0;
#define V_RAMP 160                           // smooth fade in/out to prevent pops

static bool spkMuted = false;
static int  spkVol = SPEAKER_VOLUME;
static uint8_t spkQ[4]; static int spkHead = 0, spkCount = 0;
static uint32_t spkLast[PH_COUNT];
static int curPh = -1, curWord = 0;

static bool voiceBusy() { return vStage != 3; }
void spkSetVolume(int v) { spkVol = constrain(v, 0, 100); vVolScale = spkVol; }

void spkBegin(bool muted, int vol = SPEAKER_VOLUME) {
  spkMuted = muted; spkSetVolume(vol);
  for (int i = 0; i < 256; i++) {            // mu-law -> 16 bit table
    float y = (i / 255.0f) * 2.0f - 1.0f, a = fabsf(y);
    float x = (powf(256.0f, a) - 1.0f) / 255.0f;
    muTab[i] = (int16_t)(copysignf(x, y) * 32767.0f);
  }

  i2sSpk.setPins(I2S_BCLK, I2S_LRC, I2S_DIN);
  i2sSpk.begin(I2S_MODE_STD, VOICE_RATE, I2S_DATA_BIT_WIDTH_16BIT, I2S_SLOT_MODE_MONO, I2S_STD_SLOT_LEFT);
}

static void voicePlayWord(int id) {
  if (id < 0 || id >= VOICE_COUNT) return;
  vStage = 3;
  const VoiceClip &c = VOICES[id];
  memcpy_P(vRam, c.data, c.len);
  vLen = c.len; vPos = 0; vRamp = 0;
  vClipGainQ8 = c.eqGainQ8;
  prevSample = 0;
  vStage = 0;
}

static void voiceFeedI2S() {
  int16_t outBuf[256];
  while (vStage != 3) {
    int count = 0;
    while (count < 256 && vStage != 3) {
      switch (vStage) {
        case 0:
          outBuf[count++] = 0;
          if (++vRamp >= V_RAMP) { vStage = 1; vRamp = 0; }
          break;
        case 1: {
          if (vPos >= vLen) { vStage = 2; vRamp = 0; break; }
          int32_t raw = muTab[vRam[vPos++]];

          // 2-tap low-pass smoothing filter to reduce 11kHz mu-law hiss/noise
          int32_t s = (raw * 3 + prevSample) >> 2;
          prevSample = raw;

          // Apply clip EQ gain + extra 2.2x loudness boost + user volume
          s = (s * vClipGainQ8) >> 8;
          s = (s * 220) / 100;
          s = (s * vVolScale) / 100;

          // Hard clamp at 16-bit full scale
          if (s > 32767) s = 32767;
          if (s < -32768) s = -32768;
          outBuf[count++] = (int16_t)s;
          break;
        }
        case 2:
          outBuf[count++] = 0;
          if (++vRamp >= V_RAMP) { vStage = 3; }
          break;
        default:
          break;
      }
    }
    if (count > 0) {
      size_t bytesToWrite = count * sizeof(int16_t);
      size_t written = i2sSpk.write((uint8_t *)outBuf, bytesToWrite);
      if (written < bytesToWrite) {
        size_t samplesWritten = written / sizeof(int16_t);
        size_t unconsumed = count - samplesWritten;
        if (vStage == 1 && vPos >= unconsumed) vPos -= unconsumed;
        break;
      }
    }
  }
}

// Queue a phrase. cooldownMs > 0 = do not repeat the same phrase within that time (avoids chatter).
void spkSay(int ph, uint32_t cooldownMs = 0) {
  if (spkMuted || ph < 0 || ph >= PH_COUNT) return;
  if (cooldownMs && spkLast[ph] && millis() - spkLast[ph] < cooldownMs) return;
  if (spkCount >= 4) return;                 // queue full: drop (never block the pump logic)
  spkLast[ph] = millis() ? millis() : 1;
  spkQ[(spkHead + spkCount) % 4] = ph; spkCount++;
}
void spkMute(bool m) { spkMuted = m; if (m) { spkCount = 0; vStage = 3; } }
bool spkIsMuted() { return spkMuted; }

// Call every loop(): plays queued phrases word by word without ever blocking.
void spkTick() {
  static bool wasBusy = false; static uint32_t gapUntil = 0;
  if (voiceBusy()) {
    voiceFeedI2S();
    wasBusy = true;
    return;
  }
  if (wasBusy) {
    wasBusy = false; curWord++;
    bool more = curPh >= 0 && curWord < 4 && PHRASES[curPh][curWord] >= 0;
    if (!more) curPh = -1;
    gapUntil = millis() + (more ? 80 : 500);
    return;
  }
  if ((int32_t)(millis() - gapUntil) < 0) return;
  if (curPh >= 0) { voicePlayWord(PHRASES[curPh][curWord]); return; }
  if (spkCount) {
    curPh = spkQ[spkHead]; spkHead = (spkHead + 1) % 4; spkCount--; curWord = 0;
    Serial.printf("[VOICE] %s\n", PHRASE_TEXT[curPh]);
    voicePlayWord(PHRASES[curPh][0]);
  }
}