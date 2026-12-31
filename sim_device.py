"""FAKE DEVICE for testing the server only. It posts SIMULATED numbers, not real sensor readings.
Usage: set DEVICE_KEY like the server, then: python sim_device.py http://127.0.0.1:5000 [count]"""
import json, math, os, sys, time, urllib.request
base = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:5000"
n = int(sys.argv[2]) if len(sys.argv) > 2 else 30
key = os.environ["DEVICE_KEY"]
ack, run, pump_until, up = 0, 0, 0, 0
for i in range(n):
    soil = 22 + 8 * math.sin(i / 6) + (6 if time.time() < pump_until else 0)
    pump = 1 if time.time() < pump_until else 0
    run += 5 if pump else 0
    body = {"fw": "SIM", "up": up, "mode": "AUTO", "pump": pump, "src": "manual" if pump else "none", "crop": 0, "cropname": "cotton",
            "soil": round(soil, 1), "soil_raw": 3300, "soil_ok": 1, "rain": 0, "temp": 24.5, "hum": 70, "dht_ok": 1, "dist": 4.0,
            "tank_ml": 650 - i, "usable_ml": 550 - i, "tank_cap_ml": 750, "p_water": 0.9 if soil < 25 else 0.05, "model_ok": 1,
            "why": "SIMULATED", "fault": "", "run_today_s": run, "run_total_s": run, "rssi": -60, "ack": ack, "ev_n": 1,
            "ev": [[1, "BOOT: reset reason = POWERON"]]}
    req = urllib.request.Request(base + "/api/telemetry", json.dumps(body).encode(), {"Content-Type": "application/json", "X-Device-Key": key})
    reply = urllib.request.urlopen(req, timeout=5).read().decode().split("\n")
    if len(reply) > 1 and "|" in reply[1]:
        cid, cmd = reply[1].split("|", 1); ack = int(cid); print("device got command:", cid, cmd)
        if cmd.startswith("on "): pump_until = time.time() + int(cmd[3:])
    up += 5; time.sleep(1)
