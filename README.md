<p align="center">
  <img src="docs/images/smart-irrigation.svg" alt="Smart Irrigation — ESP32 field controller" width="100%">
</p>

<p align="center">
  <a href="https://github.com/afnanjhadwale/Major_project/actions/workflows/tests.yml"><img alt="Automated tests" src="https://github.com/afnanjhadwale/Major_project/actions/workflows/tests.yml/badge.svg?branch=main"></a>
  <a href="https://github.com/afnanjhadwale/Major_project/releases/latest"><img alt="Latest release" src="https://img.shields.io/github/v/release/afnanjhadwale/Major_project?style=flat-square&amp;color=087f64"></a>
  <img alt="ESP32 and Edge Impulse" src="https://img.shields.io/badge/ESP32-Edge%20Impulse-087f64?style=flat-square&amp;logo=espressif">
  <img alt="Flask and SQLite" src="https://img.shields.io/badge/Flask-SQLite-167694?style=flat-square&amp;logo=flask">
  <img alt="PyTorch and timm" src="https://img.shields.io/badge/PyTorch-timm-087f64?style=flat-square&amp;logo=pytorch">
</p>

<p align="center">
  <a href="https://afnanjhadwale.github.io/#lab-pump"><strong>Browser lab</strong></a> &nbsp; · &nbsp;
  <a href="#try-the-dashboard">Run locally</a> &nbsp; · &nbsp;
  <a href="docs/hardware.md">Build the controller</a> &nbsp; · &nbsp;
  <a href="#how-it-works">Architecture</a> &nbsp; · &nbsp;
  <a href="#model-results">Model results</a> &nbsp; · &nbsp;
  <a href="#walkthroughs">Walkthroughs</a> &nbsp; · &nbsp;
  <a href="docs/gallery.md">Gallery</a>
</p>

**Smart Irrigation** uses an ESP32 to decide when to water cotton, maize, rice, soybean or wheat. The controller keeps working when Wi-Fi drops. A local Flask dashboard shows why the pump started or stopped, how much water remains and how long the tank could last.

<p align="center">
  <a href="docs/images/smart-irrigation-prototype-enhanced.png">
    <img src="docs/images/smart-irrigation-prototype-enhanced.png" width="100%" alt="Overhead view of the ESP32 irrigation prototype with two plants, soil and rain sensors, a flow meter, tubing and a water reservoir">
  </a>
  <br>
  <em>Smart irrigation prototype · AI-enhanced photo</em> &nbsp; · &nbsp; <a href="docs/hardware.md#pin-reference">Wiring and pin map</a>
</p>

## How it works

[Try the browser experiment](https://afnanjhadwale.github.io/#lab-pump) with three dry readings, then raise the rain input to 30%. The experiment uses a simplified score and tank cutoff. [Read the decision logic](pump_controller/pump_controller.ino#L287-L328) or [compare the recorded leaf scans](https://afnanjhadwale.github.io/#lab-leaf).

[![Field sensors feed the ESP32, which controls the relay and pump. A local Flask server connects the dashboard to the controller over Wi-Fi.](docs/images/system-architecture.svg)](docs/images/system-architecture.svg)

| Where it runs | What it does |
| --- | --- |
| **ESP32** · Arduino + Edge Impulse | Calculates a watering score from soil moisture relative to the crop, temperature and humidity. Automatic starts depend on tank level, rain, faults and timing. A rain sensor reading of 30% wetness or more blocks or stops automatic watering. A timed manual run bypasses the model and rain checks while retaining tank and fault protection. |
| **Local server** · Flask + SQLite | Logs sensor history, queues commands, checks schedules and estimates water use. Set a target in **Tank Planning** to space out automatic watering. |
| **Optional services** · PyTorch + Telegram | Classifies leaf photos on the server. Telegram can show readings, send alerts and request pump actions. Leaf predictions never switch the pump. |

<details>
<summary><strong>Original project diagrams and wiring</strong></summary>

![System architecture showing the field sensors, ESP32, pump, dashboard, Telegram and plant classifier](docs/images/smart-irrigation-architecture.png)

[Control flow](docs/images/irrigation-and-leaf-analysis-flowchart.png) · [Circuit drawing](docs/images/esp32-irrigation-circuit.png) · [Pin map and calibration](docs/hardware.md#pin-reference)

</details>

## Try the dashboard

[![Animated tour of the dashboard, watering model, water tank, tank planning and sensor history](docs/images/dashboard-tour.gif)](docs/gallery.md)

<p align="center"><em>Dashboard walkthrough · 16 seconds · Simulated readings</em> &nbsp; · &nbsp; <a href="docs/images/dashboard-overview.png">Still image</a></p>

Use the included simulator to explore the dashboard without a board, pump or leaf model. Use **PowerShell** with Git and Python installed. If you already have a checkout, open its root and skip the first two commands. The demo uses a separate database and temporary credentials.

```powershell
git clone https://github.com/afnanjhadwale/Major_project.git
cd Major_project
python -m venv .venv
$python = ".\.venv\Scripts\python.exe"
& $python -m pip install -r requirements.txt

$env:DEVICE_KEY = & $python -c "import secrets; print(secrets.token_urlsafe(32))"
$env:DASH_PASSWORD = & $python -c "import secrets; print(secrets.token_urlsafe(12))"
$env:IRRIG_DB = "$PWD\demo.db"
$env:PORT = "8080"
$env:DISABLE_BG = "1"
Write-Host "Dashboard password: $env:DASH_PASSWORD"
$server = Start-Process -FilePath $python -ArgumentList "app.py" -PassThru -NoNewWindow
```

Open [localhost:8080](http://127.0.0.1:8080), sign in with the printed password, then run this in the **same terminal**.

```powershell
& $python sim_device.py http://127.0.0.1:8080 120
```

**What to look for** · The status changes to **Online** and the pump card reads **SIMULATED**. Open **Soil Moisture** to watch readings change. The simulator sends 120 updates and acknowledges commands, but only mimics timed manual runs. It does not execute the ESP32 model.

When the simulator finishes, run `Stop-Process -Id $server.Id` and close the demo terminal. Use a fresh terminal for the live system.

<details>
<summary><strong>Linux or macOS demo</strong></summary>

```bash
git clone https://github.com/afnanjhadwale/Major_project.git
cd Major_project
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
export DEVICE_KEY="$(python -c 'import secrets; print(secrets.token_urlsafe(32))')"
export DASH_PASSWORD="$(python -c 'import secrets; print(secrets.token_urlsafe(12))')"
export PORT=8080 IRRIG_DB="$PWD/demo.db" DISABLE_BG=1
echo "Dashboard password: $DASH_PASSWORD"
python app.py &
server=$!
```

Once the dashboard opens, run the simulator in the same shell. Stop the server after the demo.

```bash
python sim_device.py http://127.0.0.1:8080 120
kill "$server"
```

</details>

## Connect a real controller

> [!IMPORTANT]
> Set **`MODEL_V2 1`** in [pump_controller.ino](pump_controller/pump_controller.ino) for the bundled Edge Impulse library. Its three inputs are soil moisture margin, temperature and humidity. The sketch defaults to a four-input model.

Follow the [hardware guide](docs/hardware.md) for the Arduino libraries, pin map, network credentials and calibration. With the server offline, the ESP32 still runs automatic irrigation. Dashboard control, Telegram and new scheduled runs require the server.

For live operation, create the virtual environment as above. In a fresh PowerShell terminal, set `DEVICE_KEY` to the same random key as the board (at least 16 characters) and set a separate `DASH_PASSWORD`. Then run the server.

```powershell
$env:PORT = "8080"
.\.venv\Scripts\python.exe app.py
```

Use the LAN address printed at startup. Keep this HTTP service on a trusted private network. The server stores local history in `irrigation.db` by default. Credentials, databases and uploaded scans are excluded by [`.gitignore`](.gitignore).

## Walkthroughs

### Agrosmart on Telegram

A field check starts with `/status`. In this recorded exchange, the soil reading is missing. The operator checks the water supply with `/tank` and uses `/alerts` to find the probe warning.

[![Six-step Telegram walkthrough showing field readings, tank estimate, soil alert, a confirmed pump timer and a crop mismatch warning](docs/images/telegram-walkthrough.gif)](docs/gallery.md#agrosmart-on-telegram)

<p align="center"><a href="docs/gallery.md#agrosmart-on-telegram">Read the screenshots</a> &nbsp; · &nbsp; <a href="https://web.telegram.org/k/#@Agrosmart2_bot">Open @Agrosmart2_bot</a></p>

The bot responds only to authorized chat IDs while its server is running. The recording shows a completed ten-second timer with a flow reading of 0.00 L. The timer confirms the command ran, but the reading cannot establish how much water moved.

### Plant Health

Select **Choose image**, upload a close-up of one leaf, then check the predicted class, confidence and alternatives. Select the entry under **Recent Scans** to reopen it.

[![Plant Health walkthrough showing a maize leaf upload, model prediction, confidence score and saved scan](docs/images/plant-health-walkthrough.gif)](docs/gallery.md#plant-health)

<p align="center"><a href="docs/images/plant-health-result.png">Open the full dashboard screenshot</a> &nbsp; · &nbsp; <a href="docs/gallery.md#plant-health">Compare the two scans</a></p>

The dashboard ran the bundled model on a saved maize leaf image with simulated device readings. Its **94%** score is the model’s confidence for this photo. Treat the prediction as a screening aid.

<details>
<summary><strong>Set up Plant Health, Telegram and weather</strong></summary>

### Leaf model setup

Install the optional packages and point the loader directly at the checkpoint archive before starting the live server. This avoids an extra nested folder after extraction.

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-disease.txt
$env:DISEASE_MODEL = "$PWD\models\best_domain_adapted_model.pth.zip"
```

Start or restart the server in that terminal. Open **Plant Health** and choose a leaf photo. The EfficientNetV2-B0 model covers 38 healthy and disease classes across 14 plants. Of the five irrigation profiles, maize has three diseases and a healthy class, soybean has only a healthy class, and cotton, rice and wheat have no matching classes.

The model uses 224-pixel inputs and a confidence threshold of 0.60 by default. Adjust `DISEASE_IMG_SIZE` and `DISEASE_CONF_MIN` only if appropriate for your checkpoint. Treat predictions as a screening aid.

### Telegram and weather

Set `TELEGRAM_TOKEN` and `TELEGRAM_CHAT_IDS` (comma-separated authorized chat IDs) before startup. Use `/status`, `/tank`, `/alerts` or `/week` for updates. A request such as `/on 10` requires `/confirm` within 30 seconds. The bot also accepts leaf photos when the model is available.

Set `LAT` and `LON` to change the Open-Meteo location from Yelahanka. Forecasts are for display. The physical rain sensor informs automatic pump control.

</details>

## Model results

**[Explore the interactive charts →](https://afnanjhadwale.github.io/Major_project/)**

Filter the watering decisions by actual need, or switch between leaf datasets to compare the two models. For offline use, open [docs/index.html](docs/index.html) in a browser after cloning.

The project team reported these test results in Chapter 8 of its 2026–27 report and its Phase II presentation. The figures below come from that evaluation. This repository contains inference code and model exports, without the training datasets.

| Test | Original | Domain-adapted |
| --- | ---: | ---: |
| PlantVillage · leaf classification | 99.75% | 99.63% |
| PlantDoc · external leaf photos | 14.18% | **60.45%** |

The adapted model gained **46.27 percentage points** on PlantDoc. Its lower score on external photos is a reason to verify field predictions.

The **INT8 irrigation classifier** got **97 of 100** decisions right. It identified all 52 cases where watering was unnecessary and 45 of the 48 cases that needed water.

| Irrigation decisions | Leaf classification |
| :---: | :---: |
| [![INT8 test confusion matrix showing three missed watering cases](docs/images/irrigation-int8-confusion-matrix.png)](docs/images/irrigation-int8-confusion-matrix.png) | [![PlantVillage and PlantDoc accuracy before and after domain adaptation](docs/images/plantvillage-vs-plantdoc-accuracy.png)](docs/images/plantvillage-vs-plantdoc-accuracy.png) |

[See training curves, model comparisons and dashboard screens →](docs/gallery.md)

## Project files

| Area | Entry points |
| --- | --- |
| Firmware and peripherals | [ESP32 sketch](pump_controller/pump_controller.ino) · [Network](pump_controller/net_link.h) · [Display](pump_controller/oled.h) · [Audio](pump_controller/speaker.h) |
| Dashboard and API | [Flask server](app.py) · [Web interface](templates/index.html) · [Device simulator](sim_device.py) |
| Integrations | [Leaf classification](disease.py) · [Telegram bot](telegram_bot.py) |

### Run the tests

With the base dependencies installed, run `python -m unittest discover -s tests -v` using the virtual environment. The suite uses temporary databases, simulated readings and the bundled model archives. It needs no board, Telegram credentials or PyTorch installation.

[GitHub Actions](https://github.com/afnanjhadwale/Major_project/actions/workflows/tests.yml) runs the tests on Python 3.12 and 3.14 for pull requests and pushes to `main`.

To contribute, describe the change and how you tested it. For controller changes, include the board and model version and identify any tests that used simulated data. Keep private configuration and sensor history out of pull requests.

## Project team

**[Afnan Jhadwale](https://github.com/afnanjhadwale)** · **Sangamesh SN** · **Abhishek Shivanand Rajapure** · **Manjunath Bhimappa Muraman**<br>
Guided by **Dr. Sheetal Belaldavar**<br>
Department of Electronics and Communication Engineering, Sir M. Visvesvaraya Institute of Technology, Bengaluru<br>
*IoT and AI Powered Smart Irrigation System* · BEC786 · Visvesvaraya Technological University · 2026–27

---

<p align="center"><a href="#try-the-dashboard">Run the demo</a> · <a href="docs/hardware.md">Hardware guide</a> · <a href="docs/gallery.md">Project gallery</a></p>
