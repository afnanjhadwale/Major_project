// Module 2.3 - Offline pump controller + Wi-Fi link + speaker + OLED (ESP32 Dev Module)
// ======================= THE SETTINGS YOU MOST LIKELY CHANGE =======================
#define SPEAKER_VOLUME 40          // spoken-alert loudness, 0-100. Start around 30-40 and raise until clear.
#define PUMP_ML_PER_S  10.0f       // measure: run the pump 10 s into a jug, divide mL by 10. Used for water-use estimates and tank-plan pacing.
#define USE_OLED  1                // 1 = 128x64 OLED (needs "Adafruit SSD1306" + "Adafruit GFX" libraries). OLED_SDA/OLED_SCL/OLED_ADDR can be set here too.
// #define OLED_SDA 21
// #define OLED_SCL 22
// ===================================================================================
// Sensors -> on-device Edge Impulse model -> safety layer -> relay. No Wi-Fi/internet needed.
// Built from the sketch you verified (same pins, sensor code, tank math, model call, crop commands).
// Libraries: "DHT sensor library" (Adafruit) + "Adafruit Unified Sensor" + your Edge Impulse .ZIP library.
//
// Serial Monitor (115200, line ending = Newline). Commands:
//   status | log | auto | stop | on <sec> | clear | t | crops | crop <id> | name <id> <text> | f | help
//   auto  = model controls the pump (default)      stop = pump OFF now + HOLD (no auto-start)
//   on N  = manual run for N seconds (obeys tank cut-off + latched faults, ignores model/rain)
//   clear = clear a latched fault                  t    = 2 s bare-relay hardware test

#include <stdarg.h>
#include <DHT.h>
#include <Preferences.h>

#define USE_MODEL 1
#define MODEL_V2  0        // 0 = current model (inputs: crop_id, soil, temp, hum)
                           // 1 = retrained "margin" model (inputs: soil_margin, temp, hum) - see model_v2/README.md
#define USE_NET   1        // 1 = send data to / take commands from the server (needs secrets.h + net_link.h).
                           // 0 = fully standalone. Wi-Fi runs in its own task, so it can never block the pump logic.
#define USE_SPEAKER 1      // 1 = spoken alerts (needs speaker.h + voice_data.h). SPK_PIN is set in speaker.h (default GPIO25).
#include <esp_system.h>
#if USE_OLED
#include "oled.h"
#endif
#if USE_SPEAKER
#include "speaker.h"
#define SAY(p, cd) spkSay((p), (cd))
#else
#define SAY(p, cd)
#endif
#if USE_NET
#include "secrets.h"
#include "net_link.h"
#endif
#if USE_MODEL
#include <AbhiRS-project-1_inferencing.h>
#if MODEL_V2
static_assert(EI_CLASSIFIER_DSP_INPUT_FRAME_SIZE == 3, "MODEL_V2 needs 3 inputs: soil_margin, temperature, humidity");
#else
static_assert(EI_CLASSIFIER_DSP_INPUT_FRAME_SIZE == 4, "Model must have 4 inputs: crop_id, soil_moisture, temperature, humidity");
#endif
#endif

// ======================= PINS (unchanged, verified) =======================
#define PIN_SOIL   34
#define PIN_RAIN   35
#define PIN_DHT     4
#define PIN_TRIG   13
#define PIN_ECHO   27
#define PIN_FLOW   14
#define PIN_RELAY  26
// GPIO25 reserved for the speaker (later module)
#define RELAY_ACTIVE_HIGH 0
#define DHT_TYPE DHT11

// ======================= CROPS (ids verified against your training data) =======================
#define NUM_CROPS 5
#define DEFAULT_CROP_ID 0
const char* DEFAULT_CROP_NAMES[NUM_CROPS] = {"cotton", "maize", "rice", "soybean", "wheat"};
// Per-crop reference soil-moisture threshold (%), fitted from your training data at 24 C / 70 % humidity.
// Used by MODEL_V2 (margin = soil - threshold). Edit here when you add a crop such as jowar.
float CROP_THRESHOLD[NUM_CROPS] = {20.9, 24.9, 35.1, 25.5, 21.6};

// ======================= TANK (change when you change the tank) =======================
#define TANK_SHAPE 0                 // 0 = cylinder, 1 = rectangle
float TANK_DIAMETER_CM    = 7.7;
float TANK_LENGTH_CM      = 10.0;    // rectangle only
float TANK_WIDTH_CM       = 10.0;    // rectangle only
float DIST_FULL_CM        = 2.0;
float SENSOR_TO_BOTTOM_CM = 18.1;
float PUMP_CUTOFF_DIST_CM = 16.0;    // pump blocked at/above this reading (dry-run protection)

// ======================= CALIBRATION (replace soil values with YOUR dry/saturated soil readings) =======================
int   SOIL_RAW_DRY = 4095;
int   SOIL_RAW_WET = 1500;
#define SOIL_RAW_MIN_VALID 200       // raw below this = probe shorted / unpowered (water alone gave ~700-1500 in your tests) -> FAULT
int   RAIN_RAW_DRY = 4095;
int   RAIN_RAW_WET = 1300;
float FLOW_PULSES_PER_LITER = 450.0;
#define FLOW_MIN_GAP_US 3000

// ======================= CONTROL & SAFETY SETTINGS (defaults - tune to your demo) =======================
#define P_ON               0.60f     // model water-probability to count as "irrigate"
#define P_OFF              0.40f     // at/below this counts as "enough water" (gap = hysteresis)
#define ON_CONFIRM         3         // consecutive 2 s decisions needed to START
#define OFF_CONFIRM        2         // consecutive decisions needed to STOP
#define MAX_RUN_S          15UL      // hard limit for one automatic cycle
#define MIN_REST_S         60UL      // wait after every automatic cycle (lets soil readings catch up)
#define BOOT_HOLD_S        15UL      // no auto-start for this long after power-up
#define MAX_RUN_PER_DAY_S  600UL     // total automatic run limit per 24 h of uptime
#define MAX_MANUAL_S       60UL
#define RAIN_BLOCK_PCT     30.0f     // rain wetness at/above this blocks/stops automatic watering
#define LOW_TANK_ML        150.0f    // warn when usable water is below this
#define SENSOR_STALE_MS    30000UL
#define REQUIRE_TANK_SENSOR 1        // 1 = pump is blocked unless the tank sensor gives a valid reading (SAFE, keep it 1).
                                     // 0 = BENCH TESTING ONLY: lets the pump run even if the tank sensor is dead. The pump can run DRY!   // a sensor with no valid reading this long = fault
#define FLOW_CHECK         0         // 1 = latch a fault if no flow while pumping. Enable only after you
                                     //     confirm flow pulses appear while the pump runs.
#define FLOW_CHECK_DELAY_S 5
#define FLOW_MIN_PULSES    5

// ======================= INTERNALS =======================
DHT dht(PIN_DHT, DHT_TYPE);
Preferences prefs;
String cropNames[NUM_CROPS];
uint8_t cropId = DEFAULT_CROP_ID;

enum Mode { M_AUTO = 0, M_HOLD = 1 };
enum RunSrc { SRC_NONE, SRC_AUTO, SRC_MANUAL, SRC_SCHED, SRC_HWTEST };
#define MAX_SCHED_S 600UL          // longest scheduled run the device accepts (the tank cut-off still stops it earlier)
Mode mode = M_AUTO;
RunSrc src = SRC_NONE;

volatile uint32_t flowPulses = 0, lastPulseUs = 0;
void IRAM_ATTR onFlow() {
  uint32_t now = micros();
  if (now - lastPulseUs >= FLOW_MIN_GAP_US) { flowPulses++; lastPulseUs = now; }
}

bool relayOn = false;
uint32_t runStartMs = 0, runLimitMs = 0, runStartPulses = 0;
uint32_t restUntil = 0, dayStartMs = 0, dayRunMs = 0, totalRunMs = 0;
bool faultLatched = false; String faultText;
bool lowTankWarned = false;
float planHours = 0;                 // tank plan: the usable water should last this many hours (0 = no plan). Set from the dashboard or "plan <hours>".

float lastDist = -1, lastT = NAN, lastH = NAN;
float distFilt = -1, tankHist[5]; int tankHistN = 0, tankHistIdx = 0; uint32_t tankLastValidMs = 0;   // median-of-5 tank level for reporting
int gSoilRaw = 0; char gWhy[40] = "starting"; const char *bootReason = "?";
uint32_t lastDhtMs = 0;

#define SOIL_AVG_N 5
float soilBuf[SOIL_AVG_N]; int soilCnt = 0, soilIdx = 0; uint32_t soilLastValidMs = 0;

float gSoilAvg = NAN, gRain = 0, gPw = 0, gPn = 0;
bool gSoilOk = false, gDhtOk = false, gModelOk = false, gClamped = false;
int onCnt = 0, offCnt = 0, tankBadCnt = 0;

String events[8]; uint32_t evN = 0;
void ev(const char *fmt, ...) {
  char b[150];
  va_list a; va_start(a, fmt); vsnprintf(b, sizeof b, fmt, a); va_end(a);
  Serial.printf("[%lus] %s\n", (unsigned long)(millis() / 1000), b);
  events[evN % 8] = String(b); evN++;
}

void relaySet(bool on) {
  relayOn = on;
  digitalWrite(PIN_RELAY, on ? (RELAY_ACTIVE_HIGH ? HIGH : LOW) : (RELAY_ACTIVE_HIGH ? LOW : HIGH));
}

float tankAreaCm2() {
#if TANK_SHAPE == 0
  return PI * (TANK_DIAMETER_CM / 2.0) * (TANK_DIAMETER_CM / 2.0);
#else
  return TANK_LENGTH_CM * TANK_WIDTH_CM;
#endif
}
bool distValid(float d) { return d >= 1.5 && d <= SENSOR_TO_BOTTOM_CM + 5.0; }
bool tankAllowsPump() {
  if (!distValid(lastDist)) return !REQUIRE_TANK_SENSOR;     // no valid reading: blocked, unless bench mode
  return lastDist < PUMP_CUTOFF_DIST_CM;
}
float tankMl() { return distFilt > 0 ? max(0.0f, (SENSOR_TO_BOTTOM_CM - distFilt)) * tankAreaCm2() : -1; }   // filtered, for display/server
float tankCapMl() { return (SENSOR_TO_BOTTOM_CM - DIST_FULL_CM) * tankAreaCm2(); }
float medianOf(const float *a, int n) {
  float t[5]; for (int i = 0; i < n; i++) t[i] = a[i];
  for (int i = 0; i < n - 1; i++) for (int j = i + 1; j < n; j++) if (t[j] < t[i]) { float x = t[i]; t[i] = t[j]; t[j] = x; }
  return t[n / 2];
}
float tankUsableMl() {
  float ml = tankMl();
  return ml < 0 ? -1 : max(0.0f, ml - (SENSOR_TO_BOTTOM_CM - PUMP_CUTOFF_DIST_CM) * tankAreaCm2());
}

int readAvg(int pin) { long s = 0; for (int i = 0; i < 16; i++) s += analogRead(pin); return s / 16; }
float pct(int raw, int dry, int wet) { return constrain((float)(dry - raw) * 100.0 / (float)(dry - wet), 0.0, 100.0); }

float readDistanceCm() {
  float v[5];
  for (int i = 0; i < 5; i++) {
    digitalWrite(PIN_TRIG, LOW); delayMicroseconds(3);
    digitalWrite(PIN_TRIG, HIGH); delayMicroseconds(10);
    digitalWrite(PIN_TRIG, LOW);
    long us = pulseIn(PIN_ECHO, HIGH, 30000);
    v[i] = us ? us * 0.0343 / 2.0 : -1;
    delay(30);
  }
  for (int i = 0; i < 4; i++)
    for (int j = i + 1; j < 5; j++)
      if (v[j] < v[i]) { float t = v[i]; v[i] = v[j]; v[j] = t; }
  return v[2];
}

void soilPush(float v) {
  if (millis() - soilLastValidMs > SENSOR_STALE_MS) soilCnt = 0;   // old data is discarded
  soilBuf[soilIdx] = v; soilIdx = (soilIdx + 1) % SOIL_AVG_N;
  if (soilCnt < SOIL_AVG_N) soilCnt++;
  soilLastValidMs = millis();
}
float soilAvg() { float s = 0; for (int i = 0; i < soilCnt; i++) s += soilBuf[i]; return soilCnt ? s / soilCnt : NAN; }

#if USE_MODEL
static float modelFeatures[4];

static int modelGetData(size_t offset, size_t length, float *out) {
  memcpy(out, modelFeatures + offset, length * sizeof(float));
  return 0;
}
// Input order MUST match training: crop_id, soil_moisture, temperature, humidity
bool runModel(float crop, float soil, float temp, float hum, float &pWater, float &pNoWater) {
#if MODEL_V2
  modelFeatures[0] = soil - CROP_THRESHOLD[(int)crop]; modelFeatures[1] = temp; modelFeatures[2] = hum;   // soil_margin, temperature, humidity
#else
  modelFeatures[0] = crop; modelFeatures[1] = soil; modelFeatures[2] = temp; modelFeatures[3] = hum;       // crop_id, soil_moisture, temperature, humidity
#endif
  signal_t sig;
  sig.total_length = EI_CLASSIFIER_DSP_INPUT_FRAME_SIZE;
  sig.get_data = &modelGetData;
  ei_impulse_result_t res = {0};
  if (run_classifier(&sig, &res, false) != EI_IMPULSE_OK) return false;
  bool gotW = false, gotN = false;
  for (size_t i = 0; i < EI_CLASSIFIER_LABEL_COUNT; i++) {
    if (strcmp(res.classification[i].label, "water") == 0)    { pWater = res.classification[i].value; gotW = true; }
    if (strcmp(res.classification[i].label, "no_water") == 0) { pNoWater = res.classification[i].value; gotN = true; }
  }
  return gotW && gotN;
}
#endif

// ---------- pump control ----------
const char *srcName(RunSrc s) { return s == SRC_AUTO ? "auto" : s == SRC_MANUAL ? "manual" : s == SRC_SCHED ? "schedule" : s == SRC_HWTEST ? "hw-test" : "none"; }

bool restPending();
void pumpStart(RunSrc s, uint32_t limitMs, const char *why) {
  runStartPulses = flowPulses; runStartMs = millis(); runLimitMs = limitMs; src = s;
  relaySet(true);
  ev("PUMP ON  (%s): %s", srcName(s), why);
  SAY(s == SRC_AUTO ? PH_IRRIG_START : PH_PUMP_ON, 0);
}
void pumpStop(const char *why, bool applyRest = true) {
  if (!relayOn) return;
  uint32_t ran = millis() - runStartMs;
  relaySet(false);
  dayRunMs += ran; totalRunMs += ran;
  float litres = (flowPulses - runStartPulses) / FLOW_PULSES_PER_LITER;
  ev("PUMP OFF (%s): %s | ran %lu s, flow counter %.2f L", srcName(src), why, (unsigned long)(ran / 1000), litres);
  SAY(src == SRC_AUTO ? PH_IRRIG_STOP : PH_PUMP_OFF, 0);
  if (applyRest && src == SRC_AUTO) restUntil = millis() + MIN_REST_S * 1000UL;
  if (planHours > 0 && (src == SRC_AUTO || src == SRC_SCHED)) {       // pacing: spread the water over the planned hours
    float usable = tankUsableMl(), ranMl = ran / 1000.0f * PUMP_ML_PER_S, perHour = usable > 0 ? usable / planHours : 0;
    if (perHour > 1.0f) {
      uint32_t waitS = (uint32_t)constrain(3600.0f * ranMl / perHour, (float)MIN_REST_S, 21600.0f);
      if (waitS * 1000UL > (restPending() ? restUntil - millis() : 0)) { restUntil = millis() + waitS * 1000UL; ev("PACING: next automatic start in %lu min (tank plan %.1f h)", (unsigned long)(waitS / 60), planHours); }
    }
  }
  src = SRC_NONE;
}
void latchFault(const char *why) { faultLatched = true; faultText = why; SAY(PH_PUMP_FAULT, 60000UL); ev("FAULT LATCHED: %s (pump locked off until 'clear')", why); }

bool restPending() { return (int32_t)(restUntil - millis()) > 0; }
bool dayCapReached() { return dayRunMs + (relayOn ? millis() - runStartMs : 0) >= MAX_RUN_PER_DAY_S * 1000UL; }

const char *idleReason(bool rainBlock) {
  if (mode == M_HOLD) return "HOLD mode";
  if (faultLatched) return "fault latched";
  if (restPending()) return "boot/rest wait";
  if (dayCapReached()) return "daily run limit";
  if (!gSoilOk) return "soil sensor invalid";
  if (!gDhtOk) return "DHT invalid";
  if (!gModelOk) return "model unavailable";
  if (REQUIRE_TANK_SENSOR && !distValid(lastDist)) return "tank sensor invalid";
  if (!tankAllowsPump() || tankBadCnt) return "tank low (below cut-off)";
  if (rainBlock) return "rain";
  if (onCnt < ON_CONFIRM) return gPw >= P_ON ? "confirming WATER" : "soil OK (no water needed)";
  return "ready";
}

void controlStep() {
  bool rainBlock = gRain >= RAIN_BLOCK_PCT;
  if (!tankAllowsPump()) { if (tankBadCnt < 250) tankBadCnt++; } else tankBadCnt = 0;

  if (gModelOk) {
    if (gPw >= P_ON)       { onCnt++; offCnt = 0; }
    else if (gPw <= P_OFF) { offCnt++; onCnt = 0; }
    else                   { onCnt = 0; offCnt = 0; }
  } else { onCnt = 0; offCnt = 0; }

  float us = tankUsableMl();
  if (us >= 0 && us < LOW_TANK_ML && !lowTankWarned) { lowTankWarned = true; ev("WARNING: low tank, %.0f mL usable", us); SAY(PH_TANK_LOW, 600000UL); }
  if (us >= LOW_TANK_ML + 50) lowTankWarned = false;

  if (relayOn) {                                   // ----- stop rules -----
    if (src != SRC_HWTEST && tankBadCnt >= 2) pumpStop("tank low or invalid reading");
    else if (src == SRC_AUTO) {
      if (!gModelOk)               pumpStop("sensor data invalid/stale");
      else if (rainBlock)        { pumpStop("rain detected"); SAY(PH_RAIN, 60000UL); }
      else if (offCnt >= OFF_CONFIRM) pumpStop("model says NO_WATER");
    }
#if FLOW_CHECK
    if (relayOn && src != SRC_HWTEST && millis() - runStartMs > FLOW_CHECK_DELAY_S * 1000UL &&
        (flowPulses - runStartPulses) < FLOW_MIN_PULSES) {
      pumpStop("no flow detected", false);
      latchFault("no flow while pump ON (blocked pump / empty line / flow sensor)");
    }
#endif
    return;
  }
  // ----- start rules (all must hold) -----
  if (mode != M_AUTO || faultLatched || restPending() || dayCapReached()) return;
  if (!gModelOk || !tankAllowsPump() || tankBadCnt || rainBlock) return;
  if (onCnt >= ON_CONFIRM) {
    char why[110];
    snprintf(why, sizeof why, "model WATER p=%.2f x%d | %s soil %.1f%% T%.1f H%.0f", gPw, onCnt,
             cropNames[cropId].c_str(), gSoilAvg, lastT, lastH);
    pumpStart(SRC_AUTO, MAX_RUN_S * 1000UL, why);
    onCnt = 0; offCnt = 0;
  }
}

// ---------- serial commands ----------
bool isNumber(const String &s) {
  if (!s.length()) return false;
  for (unsigned i = 0; i < s.length(); i++) if (!isDigit(s[i])) return false;
  return true;
}
void listCrops() {
  for (int i = 0; i < NUM_CROPS; i++)
    Serial.printf("  %d = %s%s\n", i, cropNames[i].c_str(), i == cropId ? "   <-- ACTIVE" : "");
}
void printStatus() {
  Serial.println("======== STATUS ========");
  Serial.printf("Mode: %s | Pump: %s | Fault: %s\n", mode == M_AUTO ? "AUTO" : "HOLD",
                relayOn ? srcName(src) : "OFF", faultLatched ? faultText.c_str() : "none");
  Serial.printf("Crop: %d (%s)\n", cropId, cropNames[cropId].c_str());
  Serial.printf("Run today: %lu s of %lu s | total run: %lu s | flow counter: %.2f L\n",
                (unsigned long)(dayRunMs / 1000), (unsigned long)MAX_RUN_PER_DAY_S,
                (unsigned long)(totalRunMs / 1000), flowPulses / FLOW_PULSES_PER_LITER);
  Serial.printf("Limits: max run %lu s, rest %lu s, start needs %d x p>=%.2f, stop needs %d x p<=%.2f\n",
                (unsigned long)MAX_RUN_S, (unsigned long)MIN_REST_S, ON_CONFIRM, P_ON, OFF_CONFIRM, P_OFF);
  Serial.printf("Tank: %.0f mL (usable %.0f) | cut-off at %.1f cm | flow check %s\n", tankMl(), tankUsableMl(),
                PUMP_CUTOFF_DIST_CM, FLOW_CHECK ? "ON" : "off");
  Serial.println("========================");
}
void printLog() {
  Serial.println("---- last events ----");
  uint32_t n = evN < 8 ? evN : 8;
  for (uint32_t i = 0; i < n; i++) Serial.println(events[(evN - n + i) % 8]);
}
void handleLine(String s) {
  s.trim();
  if (!s.length()) return;
  if (s == "status") printStatus();
  else if (s == "log") printLog();
  else if (s == "auto") {
    mode = M_AUTO; prefs.putUChar("mode", mode); onCnt = offCnt = 0; ev("MODE -> AUTO");
  } else if (s == "stop") {
    pumpStop("manual stop", false); mode = M_HOLD; prefs.putUChar("mode", mode); ev("MODE -> HOLD (type 'auto' to resume)");
  } else if (s == "clear") {
    if (faultLatched) { faultLatched = false; ev("fault cleared: %s", faultText.c_str()); } else ev("No fault is latched - nothing to clear");
  } else if (s.startsWith("on ")) {
    String a = s.substring(3); a.trim();
    if (!isNumber(a) || a.toInt() < 1 || a.toInt() > (int)MAX_MANUAL_S) { Serial.printf(">> usage: on <1..%lu seconds>\n", (unsigned long)MAX_MANUAL_S); return; }
    if (faultLatched) { ev("REFUSED manual run: fault latched (%s). Fix it, then clear.", faultText.c_str()); return; }
    if (relayOn)      { ev("REFUSED manual run: pump already running"); return; }
    if (REQUIRE_TANK_SENSOR && !distValid(lastDist)) { ev("REFUSED manual run: tank sensor invalid (reading %.1f cm, no valid echo)", lastDist); SAY(PH_CHECK_TANK, 30000UL); return; }
    if (!tankAllowsPump())    { ev("REFUSED manual run: tank too low (%.1f cm, cut-off %.1f cm)", lastDist, PUMP_CUTOFF_DIST_CM); SAY(PH_CHECK_TANK, 30000UL); return; }
    char why[40]; snprintf(why, sizeof why, "manual command, %d s", (int)a.toInt());
    pumpStart(SRC_MANUAL, a.toInt() * 1000UL, why);
  } else if (s.startsWith("run ")) {                                   // scheduled run, longer than a manual run
    String a = s.substring(4); a.trim();
    if (!isNumber(a) || a.toInt() < 1 || a.toInt() > (int)MAX_SCHED_S) { Serial.printf(">> usage: run <1..%lu seconds>\n", (unsigned long)MAX_SCHED_S); return; }
    if (faultLatched) { ev("REFUSED scheduled run: fault latched (%s)", faultText.c_str()); return; }
    if (relayOn) { ev("REFUSED scheduled run: pump already running"); return; }
    if (REQUIRE_TANK_SENSOR && !distValid(lastDist)) { ev("REFUSED scheduled run: tank sensor invalid"); SAY(PH_CHECK_TANK, 30000UL); return; }
    if (!tankAllowsPump()) { ev("REFUSED scheduled run: tank too low (%.1f cm)", lastDist); SAY(PH_CHECK_TANK, 30000UL); return; }
    char why[40]; snprintf(why, sizeof why, "schedule, %d s", (int)a.toInt());
    pumpStart(SRC_SCHED, a.toInt() * 1000UL, why);
  } else if (s.startsWith("plan ")) {
    float h = s.substring(5).toFloat();
    if (h < 0 || h > 168) { Serial.println(">> usage: plan <hours 0..168>  (0 = off)"); return; }
    planHours = h; prefs.putFloat("plan", h); ev(h > 0 ? "PLAN: usable water should last %.1f h (pacing on)" : "PLAN: off", h);
  } else if (s == "t") {
    if (relayOn) { Serial.println(">> REFUSED: pump already running"); return; }
    pumpStart(SRC_HWTEST, 2000, "bare relay hardware test (tank check bypassed)");
  } else if (s == "diag") {          // 5 raw ultrasonic pings, to debug the tank sensor
    for (int i = 0; i < 5; i++) {
      digitalWrite(PIN_TRIG, LOW); delayMicroseconds(3); digitalWrite(PIN_TRIG, HIGH); delayMicroseconds(10); digitalWrite(PIN_TRIG, LOW);
      long us = pulseIn(PIN_ECHO, HIGH, 30000);
      Serial.printf(">> ping %d: echo %ld us -> %.1f cm %s\n", i + 1, us, us * 0.0343 / 2.0, us ? "" : "(NO ECHO)");
      delay(60);
    }
#if USE_SPEAKER
  } else if (s == "mute" || s == "unmute") {
    spkMute(s == "mute"); prefs.putUChar("mute", s == "mute" ? 1 : 0); ev("SPEAKER %s", s == "mute" ? "muted" : "on");
  } else if (s.startsWith("vol ")) {
    String a = s.substring(4); a.trim();
    if (!isNumber(a) || a.toInt() > 100) { Serial.println(">> usage: vol <0-100>"); return; }
    spkSetVolume(a.toInt()); ev("SPEAKER volume %d (until reboot; set SPEAKER_VOLUME to keep it)", (int)a.toInt()); SAY(PH_READY, 0);
  } else if (s.startsWith("say ")) {            // test: say 0..9
    String a = s.substring(4); a.trim();
    if (!isNumber(a) || a.toInt() >= PH_COUNT) { Serial.printf(">> usage: say <0..%d>\n", PH_COUNT - 1); return; }
    spkSay(a.toInt(), 0);
#endif
#if USE_NET
  } else if (s.startsWith("server ")) {
    String u = s.substring(7); u.trim();
    if (u.endsWith("/")) u = u.substring(0, u.length() - 1);
    if (!u.startsWith("http://") || u.length() > 80) { Serial.println(">> usage: server http://192.168.1.23:8080"); return; }
    netSetServer(u.c_str()); prefs.putString("srv", u); ev("SERVER address set to %s", u.c_str());
  } else if (s.startsWith("wifi ")) {
    String r = s.substring(5); int sc = r.indexOf(';');
    if (sc < 1) { Serial.println(">> usage: wifi MyNetworkName;MyPassword"); return; }
    String ss = r.substring(0, sc), pp = r.substring(sc + 1);
    netSetWifi(ss.c_str(), pp.c_str()); prefs.putString("ssid", ss); prefs.putString("wpass", pp); ev("WIFI set to '%s', reconnecting", ss.c_str());
  } else if (s == "net") {
    Serial.printf(">> wifi '%s' %s | board IP %s | server %s | last HTTP code %d\n", netSsid, WiFi.status() == WL_CONNECTED ? "CONNECTED" : "not connected",
                  WiFi.localIP().toString().c_str(), netUrl, (int)netLastCode);
#endif
  } else if (s == "cal show") {
    Serial.printf(">> soil calibration: DRY raw=%d  WET raw=%d  (now reading %d)\n", SOIL_RAW_DRY, SOIL_RAW_WET, readAvg(PIN_SOIL));
  } else if (s == "cal dry" || s == "cal wet") {   // put the probe in DRY soil / SATURATED soil, wait ~10 s, then type this
    int raw = readAvg(PIN_SOIL); bool dry = (s == "cal dry");
    if (raw < SOIL_RAW_MIN_VALID || raw >= 4090) { ev("CAL refused: soil raw %d is not a valid reading (probe unplugged/shorted/in air?)", raw); return; }
    if (dry && raw < SOIL_RAW_WET + 300) { ev("CAL refused: dry raw %d must be at least 300 above wet raw %d", raw, SOIL_RAW_WET); return; }
    if (!dry && raw > SOIL_RAW_DRY - 300) { ev("CAL refused: wet raw %d must be at least 300 below dry raw %d", raw, SOIL_RAW_DRY); return; }
    if (dry) { SOIL_RAW_DRY = raw; prefs.putInt("sdry", raw); } else { SOIL_RAW_WET = raw; prefs.putInt("swet", raw); }
    ev("CAL saved: soil %s raw = %d", dry ? "DRY" : "WET", raw);
  } else if (s == "f") {
    flowPulses = 0; runStartPulses = 0; Serial.println(">> flow counter reset");
  } else if (s == "crops") listCrops();
  else if (s.startsWith("crop ")) {
    String a = s.substring(5); a.trim();
    if (!isNumber(a) || a.toInt() >= NUM_CROPS) { Serial.printf(">> crop id must be 0..%d\n", NUM_CROPS - 1); return; }
    cropId = a.toInt(); prefs.putUChar("crop", cropId); onCnt = offCnt = 0;
    ev("CROP -> %d (%s), saved", cropId, cropNames[cropId].c_str());
  } else if (s.startsWith("name ")) {
    String rest = s.substring(5); rest.trim();
    int sp = rest.indexOf(' ');
    if (sp < 1) { Serial.println(">> usage: name <id> <text>"); return; }
    String a = rest.substring(0, sp), nm = rest.substring(sp + 1); nm.trim();
    if (!isNumber(a) || a.toInt() >= NUM_CROPS || !nm.length()) { Serial.println(">> usage: name <id 0..4> <text>"); return; }
    if (nm.length() > 15) nm = nm.substring(0, 15);
    cropNames[a.toInt()] = nm; prefs.putString(("n" + a).c_str(), nm);
    Serial.printf(">> crop %d named '%s', saved\n", (int)a.toInt(), nm.c_str());
  } else Serial.println("commands: status | log | auto | stop | on <sec> | clear | t | crops | crop <id> | name <id> <text> | diag | mute | unmute | vol <n> | say <n> | server <url> | wifi <ssid>;<pass> | net | cal dry | cal wet | cal show | run <sec> | plan <hours> | f");
}
void handleSerial() {
  static String buf; static uint32_t lastCh = 0;
  while (Serial.available()) {
    char c = Serial.read(); lastCh = millis();
    if (c == '\n' || c == '\r') { handleLine(buf); buf = ""; }
    else if (buf.length() < 110) buf += c;
  }
  if (buf.length() && millis() - lastCh > 200) { handleLine(buf); buf = ""; }
}

const char *resetName() {
  switch (esp_reset_reason()) {
    case ESP_RST_POWERON: return "POWERON"; case ESP_RST_EXT: return "EXTERNAL"; case ESP_RST_SW: return "SOFTWARE";
    case ESP_RST_PANIC: return "PANIC/CRASH"; case ESP_RST_INT_WDT: return "INT_WDT"; case ESP_RST_TASK_WDT: return "TASK_WDT";
    case ESP_RST_WDT: return "WDT"; case ESP_RST_BROWNOUT: return "BROWNOUT"; default: return "OTHER";
  }
}

#if USE_NET
// ---------- telemetry JSON (built in the control loop, sent by the Wi-Fi task) ----------
static void jraw(char *b, size_t n, const char *fmt, ...) {
  size_t l = strlen(b); if (l >= n - 1) return;
  va_list a; va_start(a, fmt); vsnprintf(b + l, n - l, fmt, a); va_end(a);
}
static void jsan(char *out, size_t n, const char *in) {      // keep JSON valid: ASCII only, no quotes/backslashes
  size_t j = 0;
  for (size_t i = 0; in[i] && j < n - 1; i++) { char c = in[i]; if (c == '"' || c == '\\' || (uint8_t)c < 32 || (uint8_t)c > 126) c = '_'; out[j++] = c; }
  out[j] = 0;
}
static void jnum(char *b, size_t n, const char *k, float v, int dec) {
  if (isfinite(v)) jraw(b, n, "\"%s\":%.*f,", k, dec, v); else jraw(b, n, "\"%s\":null,", k);
}
static void jstr(char *b, size_t n, const char *k, const char *v) { char s[130]; jsan(s, sizeof s, v); jraw(b, n, "\"%s\":\"%s\",", k, s); }

static char telemBuf[1900];
void buildTelemetry() {
  char *b = telemBuf; size_t n = sizeof telemBuf; b[0] = 0;
  jraw(b, n, "{\"fw\":\"2.2\",");
  jstr(b, n, "boot_reason", bootReason);
  jraw(b, n, "\"up\":%lu,", (unsigned long)(millis() / 1000));
  jstr(b, n, "mode", mode == M_AUTO ? "AUTO" : "HOLD");
  jraw(b, n, "\"pump\":%d,", relayOn ? 1 : 0);
  jstr(b, n, "src", relayOn ? srcName(src) : "none");
  jraw(b, n, "\"crop\":%d,", cropId);
  jstr(b, n, "cropname", cropNames[cropId].c_str());
  jnum(b, n, "soil", gSoilOk ? gSoilAvg : NAN, 1);
  jraw(b, n, "\"soil_raw\":%d,\"soil_ok\":%d,", gSoilRaw, gSoilOk ? 1 : 0);
  jnum(b, n, "rain", gRain, 0);
  jnum(b, n, "temp", gDhtOk ? lastT : NAN, 1);
  jnum(b, n, "hum", gDhtOk ? lastH : NAN, 0);
  jraw(b, n, "\"dht_ok\":%d,", gDhtOk ? 1 : 0);
  jnum(b, n, "dist", distFilt > 0 ? distFilt : NAN, 1);
  jnum(b, n, "tank_ml", tankMl() >= 0 ? tankMl() : NAN, 0);
  jnum(b, n, "usable_ml", tankUsableMl() >= 0 ? tankUsableMl() : NAN, 0);
  jnum(b, n, "tank_cap_ml", tankCapMl(), 0);
  jnum(b, n, "dist_raw", lastDist > 0 ? lastDist : NAN, 1);
  jraw(b, n, "\"tank_ok\":%d,", tankAllowsPump() ? 1 : 0);
#if USE_SPEAKER
  jraw(b, n, "\"spk\":%d,\"vol\":%d,", spkIsMuted() ? 0 : 1, spkVol);
#endif
  jnum(b, n, "plan_h", planHours, 1);
  jnum(b, n, "pump_ml_s", PUMP_ML_PER_S, 1);
  jraw(b, n, "\"cal_dry\":%d,\"cal_wet\":%d,", SOIL_RAW_DRY, SOIL_RAW_WET);
  jstr(b, n, "ip", WiFi.status() == WL_CONNECTED ? WiFi.localIP().toString().c_str() : "");
  jnum(b, n, "p_water", gModelOk ? gPw : NAN, 2);
  jraw(b, n, "\"model_ok\":%d,", gModelOk ? 1 : 0);
  jstr(b, n, "why", gWhy);
  jstr(b, n, "fault", faultLatched ? faultText.c_str() : "");
  jraw(b, n, "\"run_today_s\":%lu,\"run_total_s\":%lu,", (unsigned long)(dayRunMs / 1000), (unsigned long)(totalRunMs / 1000));
  jraw(b, n, "\"rssi\":%d,\"ack\":%lu,\"ev_n\":%lu,\"ev\":[", WiFi.status() == WL_CONNECTED ? WiFi.RSSI() : 0,
       (unsigned long)netAckId, (unsigned long)evN);
  uint32_t from = evN > 5 ? evN - 5 : 0;
  for (uint32_t i = from; i < evN; i++) {
    char t[150]; jsan(t, sizeof t, events[i % 8].c_str());
    jraw(b, n, "%s[%lu,\"%s\"]", i > from ? "," : "", (unsigned long)(i + 1), t);
  }
  jraw(b, n, "]}");
}
#endif

#if USE_OLED
static void oledRefresh() {
  OledData d;
  d.mode = mode == M_AUTO ? "AUTO" : "HOLD"; d.pump = relayOn; d.src = srcName(src); d.crop = cropNames[cropId].c_str();
  d.soil = gSoilOk ? gSoilAvg : NAN; d.temp = gDhtOk ? lastT : NAN; d.hum = gDhtOk ? lastH : NAN;
  d.tankMl = tankMl() >= 0 ? tankMl() : NAN; d.usableMl = tankUsableMl() >= 0 ? tankUsableMl() : NAN;
  d.rain = gRain; d.pw = gModelOk ? gPw : NAN; d.why = gWhy;
#if USE_NET
  static char ipb[20];
  d.wifi = WiFi.status() == WL_CONNECTED; d.rssi = d.wifi ? WiFi.RSSI() : 0;
  strlcpy(ipb, d.wifi ? WiFi.localIP().toString().c_str() : "-", sizeof ipb); d.ip = ipb; d.httpCode = netLastCode;
#else
  d.wifi = false; d.rssi = 0; d.ip = "-"; d.httpCode = 0;
#endif
#if USE_SPEAKER
  d.spk = !spkIsMuted();
#else
  d.spk = false;
#endif
  long left = relayOn ? (long)runLimitMs - (long)(millis() - runStartMs) : 0;
  d.runLeftS = left > 0 ? (int)(left / 1000) : 0;
  d.fault = faultLatched ? faultText.c_str() : "";
  d.lastEv = evN ? events[(evN - 1) % 8].c_str() : "";
  oledDraw(d);
}
#endif

void setup() {
  digitalWrite(PIN_RELAY, RELAY_ACTIVE_HIGH ? LOW : HIGH);   // pump OFF first
  pinMode(PIN_RELAY, OUTPUT);
  relaySet(false);
  Serial.begin(115200);
#if USE_OLED
  oledBegin();
#endif
  pinMode(PIN_TRIG, OUTPUT);
  pinMode(PIN_ECHO, INPUT);
  pinMode(PIN_FLOW, INPUT_PULLUP);
  attachInterrupt(digitalPinToInterrupt(PIN_FLOW), onFlow, FALLING);
  analogReadResolution(12);
  dht.begin();

  bootReason = resetName();
  ev("BOOT: reset reason = %s", bootReason);
  if (esp_reset_reason() == ESP_RST_BROWNOUT) ev("WARNING: BROWNOUT reset - check pump/ESP32 power supply");
  prefs.begin("irrig", false);
  cropId = prefs.getUChar("crop", DEFAULT_CROP_ID);
  if (cropId >= NUM_CROPS) cropId = DEFAULT_CROP_ID;
  mode = prefs.getUChar("mode", M_AUTO) == M_HOLD ? M_HOLD : M_AUTO;
  planHours = prefs.getFloat("plan", 0);
  SOIL_RAW_DRY = prefs.getInt("sdry", SOIL_RAW_DRY); SOIL_RAW_WET = prefs.getInt("swet", SOIL_RAW_WET);   // saved by "cal dry" / "cal wet"
  if (!REQUIRE_TANK_SENSOR) ev("WARNING: tank sensor check DISABLED (bench mode) - pump can run dry");
  for (int i = 0; i < NUM_CROPS; i++) cropNames[i] = prefs.getString(("n" + String(i)).c_str(), DEFAULT_CROP_NAMES[i]);

  restUntil = millis() + BOOT_HOLD_S * 1000UL;
#if USE_SPEAKER
  spkBegin(prefs.getUChar("mute", 0) == 1, SPEAKER_VOLUME);
  SAY(PH_READY, 0);
#endif
#if USE_NET
  { String u = prefs.getString("srv", ""); if (u.length()) netSetServer(u.c_str());     // server / Wi-Fi saved from the Serial Monitor
    String ss = prefs.getString("ssid", ""); if (ss.length()) netSetWifi(ss.c_str(), prefs.getString("wpass", "").c_str()); }
  netBegin();
#endif
  dayStartMs = millis();
  Serial.println("\n== Pump controller (offline) ==  type 'status' or 'help'");
  Serial.printf("Boot: pump OFF, mode %s, auto-start blocked for %lu s\n", mode == M_AUTO ? "AUTO" : "HOLD", (unsigned long)BOOT_HOLD_S);
  listCrops();
}

void loop() {
  static uint32_t last = 0;
  handleSerial();
#if USE_SPEAKER
  spkTick();
#endif
#if USE_OLED
  { static uint32_t lastOled = 0; if (millis() - lastOled >= 500) { lastOled = millis(); oledRefresh(); } }
#endif
#if USE_NET
  netDrainLog();
  { char c[48]; uint32_t id;                       // commands from the server go through the same safe handler
    if (netTakeCommand(c, sizeof c, &id)) {
      ev("REMOTE CMD #%lu: %s", (unsigned long)id, c); handleLine(String(c)); netAckId = id;
      buildTelemetry(); netPublish(telemBuf); netKickNow();                 // report the result at once, not at the next tick
    } }
  { static uint32_t lastPub = 0;                                            // keep the published data fresh (twice a second)
    if (millis() - lastPub >= 500) { lastPub = millis(); buildTelemetry(); netPublish(telemBuf); } }
#endif
  if (relayOn && millis() - runStartMs >= runLimitMs) {
    pumpStop(src == SRC_MANUAL ? "manual timer finished" : src == SRC_SCHED ? "scheduled run finished" : src == SRC_HWTEST ? "hardware test finished" : "max run time reached");
  }
  if (millis() - dayStartMs >= 86400000UL) { dayStartMs = millis(); dayRunMs = 0; }

  if (millis() - last < 2000) return;
  last = millis();

  // ---- read sensors ----
  int soilRaw = readAvg(PIN_SOIL), rainRaw = readAvg(PIN_RAIN);
  if (soilRaw >= SOIL_RAW_MIN_VALID && soilRaw < 4090) soilPush(pct(soilRaw, SOIL_RAW_DRY, SOIL_RAW_WET));
  gSoilOk = soilCnt >= 3 && (millis() - soilLastValidMs < SENSOR_STALE_MS);
  gSoilAvg = gSoilOk ? soilAvg() : NAN;
  gRain = pct(rainRaw, RAIN_RAW_DRY, RAIN_RAW_WET);

  float t = dht.readTemperature(), h = dht.readHumidity();
  if (!isnan(t) && !isnan(h) && t >= -10 && t <= 60 && h >= 0 && h <= 100) { lastT = t; lastH = h; lastDhtMs = millis(); }
  gDhtOk = lastDhtMs && (millis() - lastDhtMs < SENSOR_STALE_MS);

  lastDist = readDistanceCm();
  if (distValid(lastDist)) { tankHist[tankHistIdx] = lastDist; tankHistIdx = (tankHistIdx + 1) % 5; if (tankHistN < 5) tankHistN++; tankLastValidMs = millis(); }
  if (millis() - tankLastValidMs > SENSOR_STALE_MS) tankHistN = 0;
  distFilt = tankHistN ? medianOf(tankHist, tankHistN) : -1;
  gSoilRaw = soilRaw;
  { static uint32_t badSince = 0;                       // announce a sensor that stays invalid for 20 s (repeat at most every 5 min)
    bool bad = !gSoilOk || !gDhtOk || !distValid(lastDist);
    if (!bad) badSince = 0; else if (!badSince) badSince = millis(); else if (millis() - badSince > 20000UL) SAY(PH_SENSOR_FAULT, 300000UL); }

  // ---- model (inputs clamped to the range the model was trained on) ----
  gModelOk = false; gClamped = false;
#if USE_MODEL
  if (gSoilOk && gDhtOk) {
    float fs = constrain(gSoilAvg, 10.0f, 45.0f), ft = constrain(lastT, 15.0f, 35.0f), fh = constrain(lastH, 40.0f, 90.0f);
    gClamped = (fs != gSoilAvg) || (ft != lastT) || (fh != lastH);
    gModelOk = runModel(cropId, fs, ft, fh, gPw, gPn);
    gPw = constrain(gPw, 0.0f, 1.0f); gPn = constrain(gPn, 0.0f, 1.0f);
  }
#endif

  controlStep();

  // ---- one status line per tick ----
  char m[48];
  if (gModelOk) snprintf(m, sizeof m, "W=%.2f on#%d off#%d%s", gPw, onCnt, offCnt, gClamped ? " (clamped)" : "");
  else snprintf(m, sizeof m, "model n/a");
  bool rainBlock = gRain >= RAIN_BLOCK_PCT;
  Serial.printf("[%s] pump %s | %s soil %s%.1f%%(raw %d) T%.1f H%.0f | tank %.0fmL d=%.1fcm%s | rain %.0f%% | %s | %s",
                mode == M_AUTO ? "AUTO" : "HOLD", relayOn ? srcName(src) : "OFF", cropNames[cropId].c_str(),
                gSoilOk ? "" : "INVALID ", isnan(gSoilAvg) ? 0.0f : gSoilAvg, soilRaw, lastT, lastH, tankMl(), lastDist,
                tankAllowsPump() ? "" : " (BLOCKED)", gRain, m, relayOn ? "running" : idleReason(rainBlock));
  if (!relayOn && restPending()) Serial.printf(" %lus", (unsigned long)((restUntil - millis()) / 1000));
  Serial.println();
  strlcpy(gWhy, relayOn ? "running" : idleReason(rainBlock), sizeof gWhy);
#if USE_NET
  buildTelemetry(); netPublish(telemBuf);
#endif
}
