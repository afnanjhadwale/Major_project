"""Telegram bot for the irrigation system. Long-polling (no public IP/port needed).
Environment: TELEGRAM_TOKEN (from @BotFather) and TELEGRAM_CHAT_IDS (comma-separated numeric ids allowed to use the bot).
Messages from any other chat are ignored. Pump commands go through the same queue and device safety checks as the dashboard.
After every command the bot reports what the device actually did (done / refused / not delivered)."""
import threading, time

HELP = ("Smart Irrigation bot\n"
        "/status - live readings and pump state\n"
        "/tank - water left and days remaining\n"
        "/weather - weather and rain forecast\n"
        "/week - irrigation this week + rain outlook\n"
        "/log - recent events\n"
        "/alerts - active alerts\n"
        "/auto - let the model control the pump\n"
        "/stop - pump off now and hold (no auto start)\n"
        "/on 20 - run pump 20 s (asks you to /confirm)\n"
        "/crop rice - change crop (cotton, maize, rice, soybean, wheat)\n"
        "/clear - clear a latched fault\n"
        "/mute and /unmute - speaker alerts at the field\n"
        "Send a PHOTO of a leaf to check it for disease.")

KEYBOARD = {"keyboard": [[{"text": "/status"}, {"text": "/tank"}, {"text": "/alerts"}],
                         [{"text": "/on 10"}, {"text": "/stop"}, {"text": "/auto"}],
                         [{"text": "/weather"}, {"text": "/week"}, {"text": "/clear"}]], "resize_keyboard": True}


def f(v, d=1, u=""):
    return "n/a" if v is None else f"{float(v):.{d}f}{u}"


class TelegramBot:
    def __init__(self, core, token, chat_ids, http, notify_pump=True):
        self.core, self.token, self.http = core, token, http
        self.chat_ids = {int(c) for c in chat_ids}
        self.notify_pump = notify_pump
        self.pending = {}        # chat_id -> (sec, expires)
        self.last_on = {}        # chat_id -> time of last /on
        self.follow = []         # (chat_id, command id, event id before) - reports to send after the device answers
        self._chat = None
        self.offset = 0
        self.stop = False

    # ---------------------------------------------------------------- text commands (pure, testable)
    def handle_text(self, chat_id, text):
        if chat_id not in self.chat_ids:
            return None                                   # silently ignore strangers
        self._chat = chat_id
        parts = (text or "").strip().split()
        if not parts:
            return None
        cmd = parts[0].split("@")[0].lower()
        arg = parts[1:]
        c = self.core
        if cmd in ("/start", "/help"):
            return HELP
        if cmd == "/status":
            return self.status_text()
        if cmd == "/tank":
            s = c.state()
            if not s["state"]: return "No data from the device yet."
            st, d = s["state"], s.get("days_left")
            left = f"{d['days']} days ({d['basis']})" if d and d.get("days") is not None else (d["basis"] if d else "needs history")
            return (f"Tank: {f(st.get('tank_ml'), 0, ' mL')} of {f(st.get('tank_cap_ml'), 0, ' mL')} (usable {f(st.get('usable_ml'), 0, ' mL')})\n"
                    f"Days remaining: {left}")
        if cmd == "/weather":
            return self.weather_text()
        if cmd == "/week":
            return self.week_text()
        if cmd == "/log":
            ev = c.events(10)
            return "\n".join(f"{time.strftime('%d %b %H:%M', time.localtime(e['ts']))}  {e['text']}" for e in ev) or "No events yet."
        if cmd == "/alerts":
            al = c.alerts()
            return "\n".join(f"[{x['level']}] {x['text']}" for x in al) or "All clear - no active alerts."
        if cmd == "/auto":
            return self.send_cmd({"cmd": "mode", "value": "auto"}, "Auto mode requested")
        if cmd == "/stop":
            return self.send_cmd({"cmd": "stop"}, "Stop requested (pump off and held; /auto resumes)")
        if cmd in ("/mute", "/unmute"):
            return self.send_cmd({"cmd": "speaker", "value": "off" if cmd == "/mute" else "on"}, "Speaker " + ("mute" if cmd == "/mute" else "on") + " requested")
        if cmd == "/clear":
            return self.send_cmd({"cmd": "clear"}, "Clear-fault requested")
        if cmd == "/crop":
            if not arg: return "Usage: /crop rice  (or a number 0-4)"
            return self.send_cmd({"cmd": "crop", "id": self.crop_id(arg[0])}, f"Crop change to {arg[0]} requested")
        if cmd == "/on":
            try:
                sec = int(arg[0]) if arg else 10
            except ValueError:
                return "Usage: /on 20  (seconds, 1-60)"
            if not 1 <= sec <= 60: return "Seconds must be between 1 and 60."
            if not c.state().get("online"): return "Device is offline - pump command not sent."
            self.pending[chat_id] = (sec, time.time() + 30)
            return f"Run the pump for {sec} s? Send /confirm within 30 s to proceed."
        if cmd == "/confirm":
            p = self.pending.pop(chat_id, None)
            if not p or time.time() > p[1]: return "Nothing to confirm (it may have expired). Send /on N again."
            if time.time() - self.last_on.get(chat_id, 0) < 5: return "Please wait a few seconds between pump commands."
            self.last_on[chat_id] = time.time()
            return self.send_cmd({"cmd": "on", "sec": p[0]}, f"Pump run of {p[0]} s requested")
        return "Unknown command. Send /help."

    def crop_id(self, a):
        crops = self.core.state().get("crops", {})
        if a.isdigit(): return int(a)
        for k, v in crops.items():
            if v["name"] == a.lower(): return int(k)
        return -1

    def send_cmd(self, body, ok_text):
        try:
            cid, ev0 = self.core.queue(body, "telegram")
        except (ValueError, TypeError) as e:
            return f"Not sent: {e}"
        self.follow.append((self._chat, cid, ev0))
        return ok_text + ". Waiting for the device..."

    def report(self, cid, ev0):
        """Text to send after the device answered (or did not)."""
        status, msgs = self.core.command_result(cid, ev0, 20)
        if status == "expired" or status != "done":
            return "Not delivered: the device did not answer within 20 s. Is it online?"
        refused = [m for m in msgs if "REFUSED" in m.upper()]
        if refused:
            return "The device refused: " + refused[0]
        return "Done - the device confirmed." + ("\n" + "\n".join(msgs) if msgs else "")

    def status_text(self):
        s = self.core.state()
        st = s["state"]
        if not st: return "No data from the device yet."
        line = [("ONLINE" if s["online"] else f"OFFLINE ({s['age_s']} s since last data)") + f" | mode {st.get('mode')} | pump {'ON' if st.get('pump') else 'OFF'}"]
        line.append(f"Crop: {st.get('cropname')} | soil {f(st.get('soil'), 1, ' %')} | {f(st.get('temp'), 1, ' C')} | humidity {f(st.get('hum'), 0, ' %')} | rain sensor {f(st.get('rain'), 0, ' %')}")
        line.append(f"Tank: {f(st.get('tank_ml'), 0, ' mL')} (usable {f(st.get('usable_ml'), 0, ' mL')})")
        if st.get("p_water") is not None: line.append(f"Model: water probability {f(st['p_water'], 2)}")
        line.append(f"State: {st.get('why')}")
        if st.get("fault"): line.append(f"FAULT: {st['fault']}")
        return "\n".join(line)

    def weather_text(self):
        w = self.core.weather()
        d = w.get("data")
        if not d: return "Weather not available right now" + (f" ({w['error']})" if w.get("error") else "") + ". Watering does not depend on it."
        c, dd = d["current"], d["daily"]
        out = [f"Now: {c['temperature_2m']} C, {c['relative_humidity_2m']} % humidity, rain {c['rain']} mm, wind {c['wind_speed_10m']} km/h",
               f"Rain chance next hour: {d['hourly']['precipitation_probability'][0]} %"]
        for i in range(7, 10):
            out.append(f"{dd['time'][i]}: rain chance {dd['precipitation_probability_max'][i]} %, {dd['precipitation_sum'][i]} mm, max {dd['temperature_2m_max'][i]} C")
        return "\n".join(out)

    def week_text(self):
        wk = self.core.weekly()
        lines = [f"{r['date'][5:]}: {r['cycles']} cycle(s), {r['run_s']} s, ~{r['est_ml']} mL" for r in wk]
        return "Irrigation, last 7 days:\n" + "\n".join(lines) + f"\nTotal ~{sum(r['est_ml'] for r in wk)} mL\n\n" + self.weather_text()

    # ---------------------------------------------------------------- leaf photos
    def handle_photo(self, chat_id, img_bytes):
        if chat_id not in self.chat_ids:
            return None
        try:
            r = self.core.disease(img_bytes)
        except RuntimeError as e:
            return str(e)[:400]
        except Exception as e:
            return "Could not read that image (" + type(e).__name__ + "). Send it as a normal photo."
        return self.scan_text(r)

    @staticmethod
    def scan_text(r):
        b = r["best"]
        head = {"healthy": "Looks healthy", "disease": "Disease detected", "not_confident": "Not confident"}[r["status"]]
        out = [f"{head}: {b['crop']} - {b['disease']} ({b['conf'] * 100:.0f} %)"]
        if len(r["top"]) > 1:
            out.append("Other candidates: " + "; ".join(f"{t['crop']} - {t['disease']} {t['conf'] * 100:.0f} %" for t in r["top"][1:]))
        out += ["Warning: " + w for w in r["warnings"]]
        out.append(r["about"])
        out += [f"{i}. {a}" for i, a in enumerate(r["actions"], 1)]
        out.append(r["footer"])
        return "\n".join(out)

    # ---------------------------------------------------------------- alerts
    def alert_batch(self):
        """Returns text for new alert/pump events (and marks them as sent)."""
        rows = self.core.unnotified()
        lines = []
        for r in rows:
            t = r["text"]
            if r["level"] == "alert":
                lines.append("ALERT: " + t)
            elif self.notify_pump and (t.startswith("PUMP ON") or t.startswith("PUMP OFF")):
                lines.append(t)
        return "\n".join(lines)

    # ---------------------------------------------------------------- network loops
    def call(self, method, **params):
        r = self.http.post(f"https://api.telegram.org/bot{self.token}/{method}", json=params, timeout=35)
        return r.json()

    def send(self, chat_id, text):
        try:
            self.call("sendMessage", chat_id=chat_id, text=text[:3900], reply_markup=KEYBOARD)
        except Exception as e:
            print("telegram send failed:", e)

    def download(self, file_id):
        r = self.call("getFile", file_id=file_id)
        path = r["result"]["file_path"]
        return self.http.get(f"https://api.telegram.org/file/bot{self.token}/{path}", timeout=30).content

    def _follow_up(self, chat_id, cid, ev0):
        try:
            self.send(chat_id, self.report(cid, ev0))
        except Exception as e:
            print("telegram follow-up error:", str(e)[:100])

    def handle_update(self, u):
        m = u.get("message") or {}
        cid = m.get("chat", {}).get("id")
        if cid not in self.chat_ids:
            return
        file_id = None
        if m.get("photo"): file_id = m["photo"][-1]["file_id"]
        elif (m.get("document") or {}).get("mime_type", "").startswith("image/"): file_id = m["document"]["file_id"]
        if file_id:
            self.send(cid, "Photo received - analysing...")
            try:
                reply = self.handle_photo(cid, self.download(file_id))
            except Exception as e:
                reply = "Could not download the photo: " + str(e)[:100]
            if reply: self.send(cid, reply)
            return
        self.follow.clear()
        reply = self.handle_text(cid, m.get("text", ""))
        if reply: self.send(cid, reply)
        for item in list(self.follow):
            threading.Thread(target=self._follow_up, args=item, daemon=True).start()
        self.follow.clear()

    def poll_loop(self):
        while not self.stop:
            try:
                r = self.call("getUpdates", offset=self.offset, timeout=25, allowed_updates=["message"])
                for u in r.get("result", []):
                    self.offset = u["update_id"] + 1
                    self.handle_update(u)
            except Exception as e:
                print("telegram poll error:", str(e)[:100]); time.sleep(3)

    def alert_loop(self):
        self.core.skip_existing()                       # do not replay old history on start-up
        while not self.stop:
            try:
                text = self.alert_batch()
                if text:
                    for cid in self.chat_ids: self.send(cid, text)
            except Exception as e:
                print("telegram alert error:", str(e)[:100])
            time.sleep(2)

    def start(self):
        threading.Thread(target=self.poll_loop, daemon=True).start()
        threading.Thread(target=self.alert_loop, daemon=True).start()
