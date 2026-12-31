// net_link.h - Wi-Fi link in its OWN FreeRTOS task (core 0).
// The control loop (core 1) only hands over a ready-made JSON string and picks up at most one command.
// If Wi-Fi or the server is down, nothing in the control loop waits for it.
// All messages from this task go through a small queue and are printed by the control loop (netDrainLog),
// so two cores never write to the Serial port at the same time (that garbled your log lines).
#pragma once
#include <stdarg.h>
#include <WiFi.h>
#include <HTTPClient.h>

#define NET_MIN_GAP_MS 250UL          // shortest gap between posts; the server holds each reply up to 1 s waiting for a command (long-poll)
static volatile bool netKick = false;

static char netSsid[40] = WIFI_SSID;       // can be changed at run time (Serial: wifi / server) and is then saved by the sketch
static char netPass[64] = WIFI_PASS;
static char netUrl[90]  = SERVER_URL;
static volatile bool netReconnect = false;
volatile int netLastCode = 0;
void netKickNow() { netKick = true; }          // post immediately (used right after a command ran)
void netSetServer(const char *u) { strlcpy(netUrl, u, sizeof netUrl); }
void netSetWifi(const char *s, const char *p) { strlcpy(netSsid, s, sizeof netSsid); strlcpy(netPass, p, sizeof netPass); netReconnect = true; }

static char netJson[1900];
static portMUX_TYPE netMux = portMUX_INITIALIZER_UNLOCKED;
static volatile bool netJsonReady = false;
static char netCmd[48];
static volatile uint32_t netCmdId = 0;
static volatile bool netCmdPending = false;
volatile uint32_t netAckId = 0;            // id of the last server command this device executed

static char netLogQ[6][110];
static int netLogN = 0;
static void netLog(const char *fmt, ...) {
  char b[110];
  va_list a; va_start(a, fmt); vsnprintf(b, sizeof b, fmt, a); va_end(a);
  portENTER_CRITICAL(&netMux);
  if (netLogN < 6) strlcpy(netLogQ[netLogN++], b, sizeof netLogQ[0]);
  portEXIT_CRITICAL(&netMux);
}
void netDrainLog() {                        // call from loop()
  for (;;) {
    char b[110]; bool have = false;
    portENTER_CRITICAL(&netMux);
    if (netLogN > 0) {
      strlcpy(b, netLogQ[0], sizeof b);
      for (int i = 1; i < netLogN; i++) strlcpy(netLogQ[i - 1], netLogQ[i], sizeof netLogQ[0]);
      netLogN--; have = true;
    }
    portEXIT_CRITICAL(&netMux);
    if (!have) break;
    Serial.println(b);
  }
}

void netPublish(const char *json) {
  portENTER_CRITICAL(&netMux);
  strlcpy(netJson, json, sizeof netJson);
  netJsonReady = true;
  portEXIT_CRITICAL(&netMux);
}

bool netTakeCommand(char *out, size_t n, uint32_t *id) {
  if (!netCmdPending) return false;
  strlcpy(out, netCmd, n); *id = netCmdId;
  netCmdPending = false;
  return true;
}

static int netPost(const char *body, String &reply) {
  HTTPClient http;
  http.setConnectTimeout(2500);
  http.setTimeout(4000);
  String url = String(netUrl) + "/api/telemetry?wait=1.0";
  if (!http.begin(url)) return -100;
  http.addHeader("Content-Type", "application/json");
  http.addHeader("X-Device-Key", DEVICE_KEY);
  int code = http.POST((uint8_t *)body, strlen(body));
  if (code == 200) reply = http.getString();
  http.end();
  return code;
}

static void netTask(void *) {
  static char local[1900];
  uint32_t lastSend = 0, lastBegin = 0, lastMsg = 0;
  int lastCode = -999; bool wasConnected = false;
  netLog("[net] server = %s  wifi = %s", netUrl, netSsid);
  for (;;) {
    if (netReconnect) { netReconnect = false; WiFi.disconnect(); lastBegin = 0; wasConnected = false; netLog("[net] switching to Wi-Fi '%s', server %s", netSsid, netUrl); }
    if (WiFi.status() != WL_CONNECTED) {
      if (wasConnected) { netLog("[net] Wi-Fi LOST"); wasConnected = false; }
      if (millis() - lastBegin > 15000 || lastBegin == 0) {
        netLog("[net] connecting to Wi-Fi '%s' (status %d)...", netSsid, (int)WiFi.status());
        WiFi.begin(netSsid, netPass); lastBegin = millis();
      }
      vTaskDelay(500 / portTICK_PERIOD_MS);
      continue;
    }
    if (!wasConnected) {
      wasConnected = true;
      netLog("[net] Wi-Fi connected, board IP %s, signal %d dBm", WiFi.localIP().toString().c_str(), WiFi.RSSI());
    }
    if (netJsonReady && (netKick || millis() - lastSend >= NET_MIN_GAP_MS)) {
      netKick = false;
      portENTER_CRITICAL(&netMux);
      strlcpy(local, netJson, sizeof local);
      portEXIT_CRITICAL(&netMux);
      String r;
      int code = netPost(local, r);
      if (code < 0) { vTaskDelay(300 / portTICK_PERIOD_MS); code = netPost(local, r); }   // one quick retry
      netLastCode = code;
      if (code != lastCode || millis() - lastMsg > 60000) {
        lastCode = code; lastMsg = millis();
        if (code == 200) netLog("[net] server reply 200 OK - data is reaching the dashboard");
        else if (code == 403) netLog("[net] server says 403: DEVICE_KEY does not match the server's DEVICE_KEY");
        else if (code < 0) netLog("[net] cannot reach server (%s). Check server address (type: server http://ip:port), firewall, same Wi-Fi.", HTTPClient::errorToString(code).c_str());
        else netLog("[net] server replied HTTP %d", code);
      }
      if (code == 200) {                                 // reply: "OK\n<id>|<command>\n"
        int nl = r.indexOf('\n');
        if (nl >= 0 && !netCmdPending) {
          String line = r.substring(nl + 1);
          int bar = line.indexOf('|');
          if (bar > 0) {
            uint32_t id = (uint32_t)line.substring(0, bar).toInt();
            String cmd = line.substring(bar + 1); cmd.trim();
            if (id > netAckId && cmd.length() > 0 && cmd.length() < sizeof netCmd) {
              strlcpy(netCmd, cmd.c_str(), sizeof netCmd); netCmdId = id; netCmdPending = true;
            }
          }
        }
      }
      lastSend = millis();
    }
    vTaskDelay(200 / portTICK_PERIOD_MS);
  }
}

void netBegin() {
  WiFi.mode(WIFI_STA);
  WiFi.setSleep(false);                       // modem sleep makes short HTTP posts flaky on some routers/hotspots
  WiFi.setAutoReconnect(true);
  xTaskCreatePinnedToCore(netTask, "net", 8192, NULL, 1, NULL, 0);
}
