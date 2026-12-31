# Project gallery

[Back to Smart Irrigation](../README.md) · [Hardware guide](hardware.md) · [Evaluation results](../README.md#model-results)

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
