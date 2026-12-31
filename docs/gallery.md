# Project gallery

[Back to Smart Irrigation](../README.md) · [Hardware guide](hardware.md) · [Evaluation results](../README.md#model-results)

[Telegram](#agrosmart-on-telegram) · [Plant Health](#plant-health) · [Dashboard](#explore-the-dashboard) · [Sensors](#controller-and-sensors)

## Agrosmart on Telegram

[Watch the Telegram walkthrough](images/telegram-walkthrough.gif) · [Open the bot](https://web.telegram.org/k/#@Agrosmart2_bot)

These screenshots come from the project’s December 22, 2026 chat history. They show past readings and commands.

### Status, tank and alerts

The tank held **647 mL**, with **549 mL** above the cutoff. The bot estimated 3.7 days of water at the recent rate of use. The missing soil value led to a probe warning.

![Agrosmart replies to status, tank and alerts, then requests confirmation for a ten-second run](images/telegram-status.jpg)

![Telegram shortcut keyboard for field status, pump controls, weather and history](images/telegram-keyboard.jpg)

### Command confirmation and timer

The operator requested a ten-second run. The bot asked for confirmation within 30 seconds and reported the device’s acknowledgement. The timer ended with **0.00 L** on the flow counter. This log records pump state and duration, with no measured flow.

| Request and acknowledgement | Timer completion |
| :---: | :---: |
| [![Manual run request and confirmation](images/telegram-confirmation.jpg)](images/telegram-confirmation.jpg) | [![Device acknowledgement and ten-second timer stop](images/telegram-timer.jpg)](images/telegram-timer.jpg) |

## Plant Health

[Watch the Plant Health walkthrough](images/plant-health-walkthrough.gif) · [Read the setup guide](../README.md#walkthroughs)

### Telegram photo

The bot predicted maize common rust at **93%** confidence. Rice was the active irrigation crop. The leaf model does not cover rice, so the bot warned that the result was unreliable for the selected crop.

![Telegram leaf photo and prediction with the unsupported rice crop warning](images/telegram-leaf.jpg)

### Dashboard scan

For a separate run, the dashboard used the saved leaf image and a simulated maize profile. The local EfficientNetV2-B0 checkpoint predicted maize common rust at **94%** confidence. The score applies to this upload. No ground-truth label was available to verify it.

![Plant Health showing the selected maize leaf, top prediction, alternatives and Recent Scans](images/plant-health-result.png)

## A low tank in the prototype

The project report’s dashboard screenshot shows maize selected and the pump off. The tank still holds 31% of its capacity, but only **137 mL** is usable above the cutoff. That is below the controller’s 150 mL warning threshold.

![Prototype dashboard showing a low-tank alert with 137 mL usable](images/dashboard-maize-low-tank.jpg)

## Explore the dashboard

These screens use simulated readings from an isolated test database. Select any screenshot to inspect it at full size.

| Monitor soil over time | Check the water reserve |
| :---: | :---: |
| [![Soil moisture history and pump activity](images/dashboard-history.png)](images/dashboard-history.png) | [![Water tank fill level and usable volume](images/dashboard-tank.png)](images/dashboard-tank.png) |
| **Compare crop profiles** | **Set a tank duration** |
| [![Five crop profiles and their moisture references](images/dashboard-crop.png)](images/dashboard-crop.png) | [![Tank planning with a 24-hour target](images/dashboard-plan.png)](images/dashboard-plan.png) |

![On-device model page showing cotton, moisture, temperature and humidity](images/dashboard-model.png)

## Controller and sensors

The project report illustrates the following components. Check the [firmware pin map](hardware.md#pin-reference) for the current configuration.

| ESP32 | Soil probe | Rain sensor | DHT11 |
| :---: | :---: | :---: | :---: |
| ![ESP32](images/esp32-development-board.jpg) | ![Soil moisture probe](images/soil-moisture-probe.jpg) | ![YL-83 rain sensor](images/yl-83-rain-sensor.jpg) | ![DHT11](images/dht11-temperature-humidity-sensor.jpg) |
| **Ultrasonic level** | **Flow sensor** | **OLED** | **Relay** |
| ![HC-SR04](images/hc-sr04-ultrasonic-sensor.jpg) | ![YF-S201](images/yf-s201-flow-sensor.jpg) | ![OLED status display](images/oled-irrigation-display.jpg) | ![Single-channel relay](images/single-channel-relay.jpg) |

## Irrigation classifier

The Phase II presentation compares the quantized INT8 model with the floating-point model. Both reached approximately 97% on the test set.

| Accuracy | Loss |
| :---: | :---: |
| ![INT8 and float32 validation and test accuracy](images/irrigation-int8-vs-float32-accuracy.png) | ![INT8 and float32 validation and test loss](images/irrigation-int8-vs-float32-loss.png) |

[INT8 confusion matrix](images/irrigation-int8-confusion-matrix.png) · [Edge Impulse feature explorer](images/edge-impulse-feature-explorer.png)

## Leaf classifier

| Training and validation accuracy | Training and validation loss |
| :---: | :---: |
| ![Leaf classifier accuracy by epoch](images/plant-health-training-accuracy.png) | ![Leaf classifier loss by epoch](images/plant-health-training-loss.png) |

[38-class confusion matrix](images/plant-health-confusion-matrix.png) · [PlantVillage and PlantDoc comparison](images/plantvillage-vs-plantdoc-accuracy.png)
