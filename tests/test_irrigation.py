"""Exercise the dashboard against disposable data, without network or hardware."""
import os
import secrets
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]


class ServerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # app.py initializes SQLite at import time. Never point it at a live device.
        temp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        cls.folder = Path(temp.name)
        env = patch.dict(os.environ, DEVICE_KEY=secrets.token_urlsafe(32),
                         DASH_PASSWORD=secrets.token_urlsafe(16), DISABLE_BG="1",
                         IRRIG_DB=str(cls.folder / "bootstrap.db"))
        env.start()
        cls.addClassCleanup(env.stop)
        import app
        cls.server = app
        cls.server.app.testing = True

    def setUp(self):
        server = self.server
        server.DB_PATH = str(self.folder / (self._testMethodName + ".db"))
        server.init_db()
        server._last_reading.update(ts=0, pump=None)
        server._state_cache["t"] = server._stats_cache["t"] = 0
        server._cond_since.clear()
        self.client = server.app.test_client()
        login = self.client.post("/api/login", json={"password": os.environ["DASH_PASSWORD"]})
        self.assertEqual(login.status_code, 200)

    def telemetry(self, **changes):
        sample = dict(crop=0, cropname="cotton", tank_ml=600, usable_ml=500,
                      rain=0, soil=18.5, temp=24, hum=70, pump=0, ack=0)
        sample.update(changes)
        response = self.client.post("/api/telemetry", json=sample,
                                    headers={"X-Device-Key": os.environ["DEVICE_KEY"]})
        self.assertEqual(response.status_code, 200)
        return response.get_data(as_text=True)

    def test_access_controls(self):
        guest = self.server.app.test_client()
        self.assertEqual(guest.get("/api/state").status_code, 401)
        self.assertEqual(guest.post("/api/command", json={"cmd": "stop"}).status_code, 401)
        self.assertEqual(guest.post("/api/telemetry", json={}).status_code, 403)
        self.assertEqual(self.client.get("/").status_code, 200)

    def test_delivery_and_acknowledgement(self):
        command = self.client.post("/api/command", json={"cmd": "stop"}).get_json()
        cid = command["id"]
        self.assertIn(f"{cid}|stop", self.telemetry())
        self.assertEqual(self.telemetry(ack=cid).strip(), "OK")
        status = self.client.get(f"/api/command/{cid}").get_json()
        self.assertEqual(status["status"], "done")
        self.assertTrue(self.client.get("/api/state").get_json()["online"])

    def test_command_limits(self):
        for cmd in [{"cmd": "on", "sec": 61}, {"cmd": "on", "sec": 0},
                    {"cmd": "crop", "id": 5}, {"cmd": "plan", "hours": 169}]:
            with self.subTest(command=cmd):
                self.assertEqual(self.client.post("/api/command", json=cmd).status_code, 400)
        self.assertEqual(self.client.get("/api/commands").get_json(), [])

    def test_low_tank_alert_resolves(self):
        def active():
            return {a["key"] for a in self.client.get("/api/alerts").get_json()["active"]}
        self.telemetry(usable_ml=149)
        self.assertIn("low_tank", active())
        self.telemetry(usable_ml=500)
        self.assertNotIn("low_tank", active())

    def slot(self):
        now = datetime.now().replace(hour=8, minute=0)
        response = self.client.post("/api/schedule", json={
            "start": "08:00", "minutes": 2, "crop": 0, "days": [now.weekday()]})
        self.assertEqual(response.status_code, 200)
        return now

    def test_schedule_fires_once(self):
        now = self.slot()
        self.telemetry()
        self.server.run_schedules(now)
        self.server.run_schedules(now)
        self.assertEqual(len(self.client.get("/api/commands").get_json()), 1)
        self.assertIn("|run 120", self.telemetry())

    def test_schedule_skips_rain(self):
        now = self.slot()
        self.telemetry(rain=30)
        self.server.run_schedules(now)
        self.assertEqual(self.client.get("/api/commands").get_json(), [])

    def test_schedule_skips_different_crop(self):
        now = self.slot()
        self.telemetry(crop=1, cropname="maize")
        self.server.run_schedules(now)
        self.assertEqual(self.client.get("/api/commands").get_json(), [])


class ModelArchiveTests(unittest.TestCase):
    def test_edge_impulse_inputs(self):
        archive, = (ROOT / "pump_controller/data").glob("ei-*.zip")
        with ZipFile(archive) as z:
            meta, = [n for n in z.namelist() if n.endswith("/model-parameters/model_metadata.h")]
            self.assertIn(b"soil_margin + temperature + humidity", z.read(meta))

    def test_leaf_checkpoint_layout(self):
        with ZipFile(ROOT / "models/best_domain_adapted_model.pth.zip") as z:
            self.assertIsNone(z.testzip())
            self.assertIn("best_domain_adapted_model/data.pkl", z.namelist())
            self.assertIn("best_domain_adapted_model/data/0", z.namelist())
