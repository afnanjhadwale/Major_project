# ESP32 setup

[Project overview](../README.md) · [Controller sketch](../pump_controller/pump_controller.ino) · [Circuit drawing](images/esp32-irrigation-circuit.png) · [Decision flow](images/irrigation-and-leaf-analysis-flowchart.png)

## Build the controller

1. Open [pump_controller.ino](../pump_controller/pump_controller.ino) in the Arduino IDE. Select **ESP32 Dev Module** with an Arduino ESP32 core that provides `ESP_I2S.h` for the speaker.
2. Install **DHT sensor library** by Adafruit, **Adafruit Unified Sensor**, **Adafruit SSD1306** and **Adafruit GFX Library**. Set `USE_OLED` or `USE_SPEAKER` to `0` if omitting that peripheral.
3. Choose **Sketch → Include Library → Add .ZIP Library** and select the Edge Impulse ZIP in [pump_controller/data](../pump_controller/data/). It supplies `AbhiRS-project-1_inferencing.h`.
4. Set **`#define MODEL_V2 1`** in the sketch for the bundled ZIP. Keep `USE_MODEL 1`. The archive declares three inputs. The default `MODEL_V2 0` expects a different four-input library and fails the sketch’s compile-time input check with this ZIP.
5. For standalone operation set `USE_NET 0`. To connect to the dashboard, follow the network setup below before compiling.
6. Compile and upload. Open Serial Monitor at **115200 baud** with **Newline** selected. Use `status` and `log` to check readings and events.

## Connect to the dashboard

Start the [server](../README.md#try-the-dashboard) on a trusted local network. Use the same device key on both ends. For a real installation, keep a persistent key and a separate dashboard password. Leave `DISABLE_BG` unset so scheduling and optional services can run. Keep the simulator off the live server.

Copy [secrets.example.h](../pump_controller/secrets.example.h) to `pump_controller/secrets.h`. Fill in the Wi-Fi name, password, server URL and device key locally. Use the LAN address printed by the server. The ESP32 cannot reach your PC at `127.0.0.1`.

Keep `USE_NET 1` and upload. If the server moves later, paste the new `server http://<LAN-IP>:8080` command into Serial Monitor. Use `net` to check the link. The dashboard uses plain HTTP, so keep it on the private network.

## Pin reference

These are the defaults in the [sketch](../pump_controller/pump_controller.ino), [OLED driver](../pump_controller/oled.h) and [I²S driver](../pump_controller/speaker.h). The presentation drawing is a prototype reference. The report lists a PAM8403 amplifier, while the current speaker driver uses a MAX98357A with I²S. Use the driver’s pin definitions for this version.

| Component | ESP32 GPIO | Firmware setting |
| --- | --- | --- |
| Soil moisture probe | 34 | `PIN_SOIL` |
| Rain sensor | 35 | `PIN_RAIN` |
| DHT11 | 4 | `PIN_DHT` |
| Ultrasonic tank sensor | 13 trigger, 27 echo | `PIN_TRIG`, `PIN_ECHO` |
| Flow pulses | 14 | `PIN_FLOW` |
| Pump relay | 26 | Active low by default |
| SSD1306 display | 21 SDA, 22 SCL | `USE_OLED` |
| MAX98357A audio | 32 BCLK, 33 LRC, 23 DIN | `USE_SPEAKER` |

## Calibrate for your setup

- **Soil.** Use **Soil Moisture → Calibrate** to capture dry and saturated soil readings, or send `cal dry`, `cal wet` and `cal show` in Serial Monitor.
- **Tank.** Adjust `TANK_SHAPE`, the dimensions, full and bottom distances, and `PUMP_CUTOFF_DIST_CM` for your tank. The sketch expects a valid tank reading.
- **Water estimates.** Set `PUMP_ML_PER_S` to the measured delivery rate. The default is 10 mL/s. Water use and endurance are estimates based on pump runtime. The no-flow fault check is disabled by default (`FLOW_CHECK 0`).
- **Crop.** Send `crops` to list profiles and `crop 1` to select maize. The three-input model uses measured soil moisture minus the selected crop’s reference value, plus temperature and humidity.

| ID | Crop | Soil reference at 24 °C and 70% relative humidity |
| ---: | --- | ---: |
| 0 | Cotton | 20.9% |
| 1 | Maize | 24.9% |
| 2 | Rice | 35.1% |
| 3 | Soybean | 25.5% |
| 4 | Wheat | 21.6% |

These values come from the project’s training data. The firmware uses them to calculate a model input. They have not been validated as universal watering targets.

## What triggers the pump?

In automatic mode the controller checks the model about every two seconds. Three consecutive scores of at least 0.60 can start a cycle. Two consecutive scores at or below 0.40 stop one. Rain wetness of 30% or more blocks automatic watering. A cycle lasts up to 15 seconds, followed by at least 60 seconds of rest. A tank plan can extend that wait.

The 600-second runtime budget gates automatic starts over each 24-hour uptime window. Manual runs can last 1–60 seconds. Scheduled slots last 1–10 minutes. Both have separate start rules and still check tank level and latched faults.

`stop` switches off the pump and holds automatic starts. Timed commands have separate rules, so disable scheduled slots too if you want them to stay inactive. Use `auto` to resume automatic control.
